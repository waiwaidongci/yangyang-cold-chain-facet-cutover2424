"""Run online candidate generation under active source and control versions."""
from collections import Counter
from dataclasses import dataclass
import math

from ..codec import payload_hash
from . import tenders as collection, carrier_capacity as constraints, facets as policy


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
    limit = constraints.integer(data.get("limit", 25), "limit", 1, 200)
    evaluation = evaluate(db, data)
    return {"channel": evaluation.active["channel"], "policy_version": evaluation.active["version"],
            "results": evaluation.hits[:limit], "total": len(evaluation.hits),
            "considered": evaluation.considered,
            "excluded_totals": dict(Counter(item["reason"] for item in evaluation.excluded))}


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
