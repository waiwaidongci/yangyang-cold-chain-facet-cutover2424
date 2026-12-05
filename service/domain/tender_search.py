"""Run online candidate generation under active source and control versions.

A first search captures the candidate set and its ranking in a snapshot. Later
page requests read from that snapshot only, so newly admitted sources wait for
the next first search. Page rows are written once: the first committed
generation of a page wins, and a retry returns the same goods in the same order
while marking any candidate that has since become ineligible.
"""
from collections import Counter
from dataclasses import dataclass
import json
import math
import re
import secrets

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import tenders as collection, carrier_capacity as constraints, facets as policy


MAX_LIMIT = 200
MAX_PAGES = 1_000_000
SEARCH_ID = re.compile(r"[0-9a-f]{32}\Z")
CURSOR = re.compile(r"[0-9a-f]{32}\.[0-9]+\Z")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS search_snapshot(
            channel TEXT NOT NULL,
            search TEXT NOT NULL,
            day TEXT NOT NULL,
            query TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            policy_digest TEXT NOT NULL,
            activation INTEGER NOT NULL,
            settings TEXT NOT NULL,
            candidates TEXT NOT NULL,
            size INTEGER NOT NULL,
            page_size INTEGER NOT NULL,
            considered INTEGER NOT NULL,
            excluded TEXT NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(channel,search)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS search_page(
            channel TEXT NOT NULL,
            search TEXT NOT NULL,
            number INTEGER NOT NULL,
            entries TEXT NOT NULL,
            next_offset INTEGER NOT NULL,
            created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
            PRIMARY KEY(channel,search,number)
        )
    """)


@dataclass
class Evaluation:
    query: dict
    active: dict
    hits: list
    excluded: list
    considered: int


def criteria(data, active):
    fields = data["criteria"]
    if not isinstance(fields, dict):
        raise ValueError("criteria must be an object")
    cleaned = prepare(fields, active["settings"])
    return cleaned | {"day": policy.day_of(data["day"])}


def ticket(active, record, control, query, proof):
    return payload_hash({
        "policy": active["digest"], "activation": active["activation"],
        "source": record["checksum"], "revision": record["revision"],
        "key": record["key"], "channel": active["channel"],
        "control": control["control_digest"], "generation": control["control_version"],
        "query": query, "proof": proof,
    })


def evaluate(db, data, only=None):
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    active = policy.current(db, channel, day)
    query = criteria(data, active)
    if only is None:
        records = collection.candidates(db, channel, active, query)
    else:
        row = collection.get_head(db, channel, only)
        records = [collection.hydrate(row)] if row is not None and row["active"] else []
    hits = []
    excluded = []
    for record in records:
        evidence = match(record["data"], query, active["settings"])
        if evidence is None:
            excluded.append({"key": record["key"], "reason": "not_recalled"})
            continue
        score, proof = evidence
        if not math.isfinite(score):
            raise ValueError("Candidate score must be finite")
        control = constraints.eligibility(db, channel, record, query)
        if not control["eligible"]:
            excluded.append({"key": record["key"], "reason": control["reason"]})
            continue
        hits.append({
            "key": record["key"], "revision": record["revision"],
            "policy_version": active["version"], "activation": active["activation"],
            "control_version": control["control_version"], "score": round(score, 12),
            "proof": proof, "token": ticket(active, record, control, query, proof),
        })
    hits.sort(key=lambda row: (-row["score"], row["key"]))
    return Evaluation(query, active, hits, excluded, len(records))


def search(db, data):
    """Start a ranked search, or continue the current search by page."""
    channel = policy.channel_of(data)
    if data.get("cursor") is not None or "search" in data:
        return fetch_page(db, data, channel)
    if "page" in data:
        return resume_search(db, data, channel)
    limit = constraints.integer(data.get("limit", 25), "limit", 1, MAX_LIMIT)
    evaluation = evaluate(db, data)
    identifier = secrets.token_hex(16)
    candidates = [{"key": row["key"], "revision": row["revision"],
                   "score": row["score"], "proof": row["proof"]}
                  for row in evaluation.hits]
    db.execute(
        "INSERT INTO search_snapshot(channel,search,day,query,policy_version,policy_digest,"
        "activation,settings,candidates,size,page_size,considered,excluded) "
        "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (channel, identifier, evaluation.query["day"], encode(evaluation.query),
         evaluation.active["version"], evaluation.active["digest"],
         evaluation.active["activation"], encode(evaluation.active["settings"]),
         encode(candidates), len(candidates), limit, evaluation.considered,
         encode(dict(Counter(item["reason"] for item in evaluation.excluded)))))
    keys = [candidate["key"] for candidate in candidates[:limit]]
    db.execute(
        "INSERT INTO search_page(channel,search,number,entries,next_offset) VALUES(?,?,?,?,?)",
        (channel, identifier, 1, encode(keys), len(keys)),
    )
    return page_response(db, channel, load_snapshot(db, channel, identifier),
                         load_page(db, channel, identifier, 1))


def fetch_page(db, data, channel):
    if "limit" in data:
        raise ValueError("limit belongs to the first search only")
    reference = page_reference(data, required=False)
    if reference is None:
        raise ValueError("Provide either cursor or search and page")
    identifier, number = reference
    snapshot, page = resolve_page(db, channel, identifier, number)
    if data.get("criteria") is not None and not page_query_matches(
            db, channel, identifier, data["criteria"]):
        raise ServiceError(409, "page_mismatch", "Page belongs to a different search criteria")
    return page_response(db, channel, snapshot, page)


def resume_search(db, data, channel):
    """Continue the latest first search for the same criteria and day.

    A fresh search without a cursor starts a new snapshot; a bare ``page``
    attaches to the most recent snapshot with identical criteria, so the
    caller can keep paging without remembering the opaque identifier.
    """
    if "criteria" not in data or "day" not in data:
        raise ValueError("Provide criteria and day with page, or a cursor")
    number = constraints.integer(data["page"], "page", 1, MAX_PAGES)
    match = page_query_match(db, channel, data["criteria"], data["day"])
    if match is None:
        raise ServiceError(404, "search_unknown", "No first search matches these criteria")
    snapshot, page = resolve_page(db, channel, match, number)
    return page_response(db, channel, snapshot, page)


def page_query_match(db, channel, criteria_fields, day):
    """Find the freshest stored search whose criteria and day still match."""
    for row in db.execute(
            "SELECT * FROM search_snapshot WHERE channel=? ORDER BY rowid DESC LIMIT 100",
            (channel,)):
        if page_query_matches(db, channel, row["search"], criteria_fields, day):
            return row["search"]
    return None


def page_query_matches(db, channel, identifier, criteria_fields, day=None):
    """Check that a request names the same goods filter as the stored search."""
    snapshot = load_snapshot(db, channel, identifier)
    if snapshot is None:
        raise ServiceError(404, "search_unknown", "No search matches this cursor in the channel")
    try:
        cleaned = prepare(criteria_fields, json.loads(snapshot["settings"]))
    except (ValueError, KeyError):
        return False
    stored = json.loads(snapshot["query"])
    if any(stored[key] != cleaned[key] for key in cleaned):
        return False
    return day is None or policy.day_of(day) == stored["day"]


def page_reference(data, required=True):
    """Read a search/page reference from a request, tolerating common aliases."""
    cursor = next((data[name] for name in ("cursor", "page_cursor", "next_cursor")
                   if data.get(name) is not None), None)
    number = data.get("page", data.get("page_number"))
    raw_search = data.get("search", data.get("search_id", data.get("snapshot")))
    if cursor is not None:
        if raw_search is not None:
            raise ValueError("Provide either cursor or search and page")
        identifier, parsed = split_cursor(cursor)
        if number is not None and constraints.integer(number, "page", 1, MAX_PAGES) != parsed:
            raise ValueError("page does not match the cursor")
        return identifier, parsed
    if raw_search is not None or number is not None:
        if raw_search is None or number is None:
            raise ValueError("Provide either cursor or search and page")
        return search_id(raw_search), constraints.integer(number, "page", 1, MAX_PAGES)
    if required:
        raise ValueError("Provide either cursor or search and page")
    return None


def resolve_page(db, channel, identifier, number):
    snapshot = load_snapshot(db, channel, identifier)
    if snapshot is None:
        raise ServiceError(404, "search_unknown", "No search matches this cursor in the channel")
    page = load_page(db, channel, identifier, number)
    if page is None:
        if number == 1:
            raise ServiceError(409, "page_unavailable", "Search has no stored first page")
        previous = load_page(db, channel, identifier, number - 1)
        if previous is None:
            raise ServiceError(409, "page_out_of_order", "Fetch preceding pages first")
        if previous["next_offset"] >= snapshot["size"]:
            raise ServiceError(409, "page_exhausted", "Search has no further pages")
        page = generate_page(db, channel, snapshot, number, previous["next_offset"])
    return snapshot, page


def page_basis(db, channel, identifier, number, key, day=None):
    """Re-read one entry from the original page for downstream evidence.

    Page membership and order stay frozen, but the goods are judged against
    the policy and controls in force on ``day`` (the page's search day when
    omitted). A revised source that remains eligible yields a fresh token; a
    withdrawn, no-longer-matching or ineligible source is marked invalid.
    """
    snapshot, page = resolve_page(db, channel, identifier, number)
    keys = json.loads(page["entries"])
    if key not in keys:
        return None
    metadata = {c["key"]: c for c in json.loads(snapshot["candidates"])}
    state = live_query(db, channel, snapshot, day)
    return render_one(db, channel, state, metadata[key])


def page_query_matches(db, channel, identifier, criteria_fields, day=None):
    """Check that a request names the same goods filter as the stored search."""
    snapshot = load_snapshot(db, channel, identifier)
    if snapshot is None:
        raise ServiceError(404, "search_unknown", "No search matches this cursor in the channel")
    try:
        cleaned = prepare(criteria_fields, json.loads(snapshot["settings"]))
    except (ValueError, KeyError):
        return False
    stored = json.loads(snapshot["query"])
    if any(stored[key] != cleaned[key] for key in cleaned):
        return False
    return day is None or policy.day_of(day) == stored["day"]


def generate_page(db, channel, snapshot, number, offset):
    """Scan the original ranking, skipping goods that are no longer eligible."""
    state = live_query(db, channel, snapshot)
    candidates = json.loads(snapshot["candidates"])
    chosen = []
    while offset < len(candidates) and len(chosen) < snapshot["page_size"]:
        metadata = candidates[offset]
        offset += 1
        if render_one(db, channel, state, metadata)["status"] == "valid":
            chosen.append(metadata["key"])
    db.execute(
        "INSERT INTO search_page(channel,search,number,entries,next_offset) VALUES(?,?,?,?,?)",
        (channel, snapshot["search"], number, encode(chosen), offset),
    )
    return load_page(db, channel, snapshot["search"], number)


def page_response(db, channel, snapshot, page):
    keys = json.loads(page["entries"])
    metadata = {c["key"]: c for c in json.loads(snapshot["candidates"])}
    state = live_query(db, channel, snapshot)
    rows = [render_one(db, channel, state, metadata.get(key, {"key": key}))
            for key in keys]
    end = page["next_offset"] >= snapshot["size"]
    return {
        "channel": channel, "search": snapshot["search"], "page": page["number"],
        "cursor": f"{snapshot['search']}.{page['number']}",
        "next_cursor": None if end else f"{snapshot['search']}.{page['number'] + 1}",
        "policy_version": snapshot["policy_version"],
        "results": rows, "total": snapshot["size"],
        "considered": snapshot["considered"],
        "excluded_totals": json.loads(snapshot["excluded"]),
        "invalid_on_page": sum(row["status"] != "valid" for row in rows),
    }


def live_query(db, channel, snapshot, day=None):
    """Resolve the policy and controls that govern the original query today."""
    query = json.loads(snapshot["query"])
    if day is not None:
        query = query | {"day": day}
    try:
        active = policy.current(db, channel, day or snapshot["day"])
    except ServiceError as error:
        if error.code != "policy_inactive":
            raise
        active = None
    return {"query": query, "active": active}


def render_one(db, channel, state, metadata):
    """Return a page entry, marking it invalid once its goods stop qualifying."""
    key = metadata["key"]
    invalid = {"key": key, "status": "invalid"}
    active = state["active"]
    if active is None:
        return invalid | {"reason": "policy_inactive"}
    row = collection.get_head(db, channel, key)
    if row is None or not row["active"]:
        return invalid | {"reason": "source_inactive"}
    record = collection.hydrate(row)
    query = state["query"]
    try:
        evidence = match(record["data"], query, active["settings"])
    except KeyError:
        evidence = None
    if evidence is None:
        return invalid | {"reason": "not_recalled", "revision": record["revision"]}
    _, proof = evidence
    control = constraints.eligibility(db, channel, record, query)
    if not control["eligible"]:
        return invalid | {"reason": control["reason"], "revision": record["revision"]}
    return {
        "key": key, "status": "valid", "revision": record["revision"],
        "policy_version": active["version"], "activation": active["activation"],
        "control_version": control["control_version"],
        "score": metadata.get("score"), "proof": proof,
        "token": ticket(active, record, control, query, proof),
    }


def load_snapshot(db, channel, identifier):
    return db.execute("SELECT * FROM search_snapshot WHERE channel=? AND search=?",
                      (channel, identifier)).fetchone()


def load_page(db, channel, identifier, number):
    return db.execute(
        "SELECT * FROM search_page WHERE channel=? AND search=? AND number=?",
        (channel, identifier, number)).fetchone()


def search_id(value):
    if not isinstance(value, str) or not SEARCH_ID.fullmatch(value):
        raise ValueError("search must be a 32-character hexadecimal identifier")
    return value


def split_cursor(value):
    if not isinstance(value, str) or not CURSOR.fullmatch(value):
        raise ValueError("cursor must be a search identifier and a page number")
    identifier, number = value.split(".")
    return identifier, int(number)


def explain(db, data):
    key = collection.key_of(data["key"])
    report = evaluate(db, data, key)
    result = report.hits[0] if report.hits else None
    reason = None
    if not result:
        reason = report.excluded[0]["reason"] if report.excluded else "source_inactive"
    return {"key": key, "result": result, "reason": reason,
            "policy_version": report.active["version"]}


def compare(db, data):
    channel = policy.channel_of(data)
    earlier = policy.day_of(data["earlier"])
    later = policy.day_of(data["day"])
    if earlier >= later:
        raise ValueError("earlier must precede day")
    past = evaluate(db, data | {"day": earlier})
    current = evaluate(db, data)
    left = {value["key"]: value for value in past.hits}
    right = {value["key"]: value for value in current.hits}
    retained = sorted(left.keys() & right.keys())
    version_keys = ("revision", "policy_version", "activation", "control_version")
    return {
        "channel": channel,
        "earlier_version": past.active["version"], "current_version": current.active["version"],
        "added": sorted(right.keys() - left.keys()), "removed": sorted(left.keys() - right.keys()),
        "changed_proofs": [key for key in retained if left[key]["proof"] != right[key]["proof"]],
        "changed_versions": [key for key in retained
                             if any(left[key][field] != right[key][field] for field in version_keys)],
    }


def text(value, name, maximum=120):
    if not isinstance(value, str) or not value.strip() or len(value) > maximum:
        raise ValueError(f"{name} must contain 1–{maximum} characters")
    return value.strip()





def prepare(fields, settings):
    band = text(fields["band"], "band").casefold()
    band = settings["aliases"].get(band, band)
    constraints.choice(band, "band", settings["bands"])
    market = constraints.choice(fields["market"], "market", settings["markets"])
    return {"band": band, "market": market,
            "pallets": constraints.integer(fields["pallets"], "pallets", 1, 1000)}


def match(source, query, settings):
    if source["market"] != query["market"] or query["day"] > source["closes"]:
        return None
    low, high = settings["bands"][query["band"]]
    if not low <= source["degrees_low"] <= source["degrees_high"] <= high:
        return None
    if query["pallets"] > source["pallets"]:
        return None
    unfilled = source["pallets"] - query["pallets"]
    return (1 / (1 + unfilled), {"band": query["band"], "market": source["market"],
                                "spare_pallets": unfilled, "commodity": source["commodity"]})


def facet_counts(db, data):
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    active = policy.current(db, channel, day)
    market = constraints.choice(data["market"], "market", active["settings"]["markets"])
    pallets = constraints.integer(data["pallets"], "pallets", 1, 1000)
    totals = {}
    for band in active["settings"]["bands"]:
        search_args = {"day": day, "channel": channel,
                       "criteria": {"market": market, "band": band, "pallets": pallets}}
        totals[band] = len(evaluate(db, search_args).hits)
    return {"market": market, "policy_version": active["version"], "facet_counts": totals}
