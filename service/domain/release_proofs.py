"""Issue, revoke and reconcile online search results within a transaction."""
import json
import secrets

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import tenders as collection, facets as policy, tender_search as recall


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS issuance(
            receipt TEXT PRIMARY KEY,
            channel TEXT NOT NULL,
            key TEXT NOT NULL,
            client TEXT NOT NULL,
            client_ref TEXT NOT NULL,
            day TEXT NOT NULL,
            query TEXT NOT NULL,
            input_digest TEXT NOT NULL,
            result TEXT NOT NULL,
            token TEXT NOT NULL,
            search TEXT,
            page INTEGER,
            cancelled INTEGER NOT NULL DEFAULT 0 CHECK(cancelled IN (0,1)),
            UNIQUE(channel,client,client_ref)
        )
    """)
    db.execute(
        "CREATE INDEX IF NOT EXISTS issuance_by_source ON issuance(channel,key,cancelled)"
    )
    columns = {row["name"] for row in db.execute("PRAGMA table_info(issuance)")}
    for name, kind in (("search", "TEXT"), ("page", "INTEGER")):
        if name not in columns:
            db.execute(f"ALTER TABLE issuance ADD COLUMN {name} {kind}")


def lookup(db, channel, receipt):
    row = db.execute("SELECT * FROM issuance WHERE receipt=? AND channel=?",
                     (receipt, channel)).fetchone()
    if row is None:
        raise ServiceError(404, "receipt_unknown", "No receipt for this channel")
    return row


def render(row, status=None):
    return {"receipt": row["receipt"], "key": row["key"], "client": row["client"],
            "client_ref": row["client_ref"], "issued_on": row["day"],
            "status": status or ("cancelled" if row["cancelled"] else "issued"),
            "result": json.loads(row["result"])}


def recheck(db, row, day):
    if row["cancelled"]:
        return "cancelled"
    if day < row["day"]:
        raise ValueError("day cannot precede issue date")
    if row["search"] is not None:
        basis = recall.page_basis(db, row["channel"], row["search"], row["page"],
                                  row["key"], day)
        if basis is None or basis["status"] != "valid":
            return "stale"
        previous = json.loads(row["result"])["versions"]
        if any(basis[field] != previous[field] for field in previous):
            return "stale"
        return "issued" if downstream_current(row, day) else "expired"
    query = json.loads(row["query"]) | {"day": day}
    try:
        current = recall.explain(db, query)["result"]
    except ServiceError as error:
        if error.code != "policy_inactive":
            raise
        current = None
    except ValueError:
        # A retired facet or synonym can make a previously valid query inadmissible.
        current = None
    previous = json.loads(row["result"])["versions"]
    if current is None or any(current[key] != previous[key] for key in previous):
        return "stale"
    return "issued" if downstream_current(row, day) else "expired"


def issue(db, data):
    channel = policy.channel_of(data)
    key = collection.key_of(data["key"])
    client = policy.version_of(data["client"])
    client_ref = policy.version_of(data["client_ref"])
    query = {"channel": channel, "day": policy.day_of(data["day"]), "key": key,
             "criteria": data["criteria"]}
    token = data.get("token")
    if token is not None and (not isinstance(token, str) or len(token) != 64):
        raise ValueError("token must be the search evidence digest")
    reference = recall.page_reference(data, required=False)
    options = issue_options(data)
    digest = payload_hash({"query": query, "token": token, "options": options,
                           "page": None if reference is None else list(reference)})
    row = db.execute("SELECT * FROM issuance WHERE channel=? AND client=? AND client_ref=?",
                     (channel, client, client_ref)).fetchone()
    if row is not None:
        if row["input_digest"] != digest:
            raise ServiceError(409, "reference_conflict", "Client reference already describes another request")
        status = recheck(db, row, query["day"])
        if status != "issued":
            raise ServiceError(409, "receipt_" + status, "Start a new downstream request")
        return render(row, status)
    if reference is None:
        candidate = recall.explain(db, query)["result"]
        if candidate is None or (token is not None and candidate["token"] != token):
            raise ServiceError(409, "candidate_stale",
                               "Candidate no longer matches active versions and controls")
    else:
        search, page = reference
        if not recall.page_query_matches(db, channel, search, data["criteria"]):
            raise ServiceError(409, "page_mismatch",
                               "Page belongs to a different search criteria")
        candidate = recall.page_basis(db, channel, search, page, key)
        if candidate is None or candidate["status"] != "valid":
            raise ServiceError(409, "basis_stale",
                               "Page entry no longer qualifies; read the page again")
        if token is not None and candidate["token"] != token:
            raise ServiceError(409, "basis_stale",
                               "Evidence was superseded by a newer source revision")
    result = deliver(db, query, candidate, options)
    version_keys = ("revision", "policy_version", "activation", "control_version")
    result["versions"] = {key: candidate[key] for key in version_keys}
    receipt = secrets.token_hex(16)
    db.execute(
        "INSERT INTO issuance(receipt,channel,key,client,client_ref,day,query,input_digest,result,"
        "token,search,page) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
        (receipt, channel, key, client, client_ref, query["day"], encode(query),
         digest, encode(result), candidate["token"],
         None if reference is None else reference[0],
         None if reference is None else reference[1],
    ))
    return render(lookup(db, channel, receipt))


def status(db, data):
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    row = lookup(db, channel, policy.version_of(data["receipt"]))
    return render(row, recheck(db, row, day))


def cancel(db, data):
    channel = policy.channel_of(data)
    receipt = policy.version_of(data["receipt"])
    row = lookup(db, channel, receipt)
    if not row["cancelled"]:
        db.execute("UPDATE issuance SET cancelled=1 WHERE receipt=?", (receipt,))
    return render(lookup(db, channel, receipt))


def history(db, data):
    channel = policy.channel_of(data)
    client = policy.version_of(data["client"])
    day = policy.day_of(data["day"])
    rows = db.execute(
        "SELECT * FROM issuance WHERE channel=? AND client=? AND day<=? ORDER BY rowid DESC LIMIT 100",
        (channel, client, day),
    ).fetchall()
    receipts = [render(row, recheck(db, row, day)) for row in rows]
    return {"channel": channel, "client": client, "receipts": receipts}





def issue_options(data):
    return {}


def deliver(db, query, candidate, options):
    revision = candidate["revision"]
    proof = candidate["proof"]
    return {"release_proof": {"facet": proof["band"], "market": proof["market"],
                              "source_revision": revision, "digest": candidate["token"]}}


def downstream_current(row, day):
    return True
