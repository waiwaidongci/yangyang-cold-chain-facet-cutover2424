"""Persist source revisions and quarantine malformed upstream inputs."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import facets as policy


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_revision(
            channel TEXT NOT NULL,
            key TEXT NOT NULL,
            revision INTEGER NOT NULL,
            data TEXT NOT NULL,
            checksum TEXT NOT NULL,
            active INTEGER NOT NULL CHECK(active IN (0,1)),
            PRIMARY KEY(channel,key,revision)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS source_head(
            channel TEXT NOT NULL,
            key TEXT NOT NULL,
            revision INTEGER NOT NULL,
            PRIMARY KEY(channel,key),
            FOREIGN KEY(channel,key,revision) REFERENCES source_revision(channel,key,revision)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS quarantine(
            channel TEXT NOT NULL,
            key TEXT NOT NULL,
            revision INTEGER NOT NULL,
            checksum TEXT NOT NULL,
            reason TEXT NOT NULL,
            hits INTEGER NOT NULL DEFAULT 1,
            PRIMARY KEY(channel,key,revision,checksum)
        )
    """)


def key_of(value):
    return policy.version_of(value)


def revision_of(value):
    if type(value) is not int or not 1 <= value <= 2_147_483_647:
        raise ValueError("revision must be a positive integer")
    return value


def get_head(db, channel, key):
    return db.execute(
        "SELECT r.* FROM source_head h JOIN source_revision r USING(channel,key,revision) "
        "WHERE h.channel=? AND h.key=?", (channel, key),
    ).fetchone()


def hydrate(row):
    return {"key": row["key"], "revision": row["revision"], "active": bool(row["active"]),
            "data": json.loads(row["data"]), "checksum": row["checksum"]}


def ingest(db, data):
    channel = policy.channel_of(data)
    key = key_of(data["key"])
    revision = revision_of(data["revision"])
    contents = data["data"]
    active = data.get("active", True)
    if type(active) is not bool:
        raise ValueError("active must be a boolean")
    digest = payload_hash({"active": active, "data": contents})
    head = get_head(db, channel, key)
    if head is not None and revision <= head["revision"]:
        previous = db.execute(
            "SELECT * FROM source_revision WHERE channel=? AND key=? AND revision=?",
            (channel, key, revision),
        ).fetchone()
        if previous is None or previous["checksum"] != digest:
            raise ServiceError(409, "revision_stale", "Revision is stale or would replace existing source data")
        return {"source": hydrate(previous), "admitted": True, "replayed_revision": True}
    try:
        normalized = normalize_record(contents) if active else {}
        if not active and head is None:
            raise ValueError("an unknown source cannot be withdrawn")
    except (ValueError, KeyError, TypeError) as error:
        message = str(error)
        db.execute(
            "INSERT INTO quarantine(channel,key,revision,checksum,reason) VALUES(?,?,?,?,?) "
            "ON CONFLICT(channel,key,revision,checksum) DO UPDATE SET hits=hits+1",
            (channel, key, revision, digest, message),
        )
        return {"admitted": False, "key": key, "revision": revision, "reason": message}
    db.execute("INSERT INTO source_revision VALUES(?,?,?,?,?,?)",
               (channel, key, revision, encode(normalized), digest, int(active)))
    db.execute(
        "INSERT INTO source_head VALUES(?,?,?) "
        "ON CONFLICT(channel,key) DO UPDATE SET revision=excluded.revision",
        (channel, key, revision),
    )
    return {"source": hydrate(get_head(db, channel, key)), "admitted": True,
            "replayed_revision": False}


def read(db, data):
    channel = policy.channel_of(data)
    key = key_of(data["key"])
    revision = data.get("revision")
    if revision is None:
        row = get_head(db, channel, key)
    else:
        row = db.execute("SELECT * FROM source_revision WHERE channel=? AND key=? AND revision=?",
                         (channel, key, revision_of(revision))).fetchone()
    if row is None:
        raise ServiceError(404, "source_unknown", "Record revision is unknown")
    return {"source": hydrate(row)}


def active_records(db, channel):
    rows = db.execute(
        "SELECT r.* FROM source_head h JOIN source_revision r USING(channel,key,revision) "
        "WHERE h.channel=? AND r.active=1 ORDER BY r.key", (channel,),
    )
    return [hydrate(row) for row in rows]


def exclusions(db, data):
    channel = policy.channel_of(data)
    key = key_of(data["key"])
    rows = db.execute(
        "SELECT revision,checksum,reason,hits FROM quarantine WHERE channel=? AND key=? "
        "ORDER BY revision DESC,checksum LIMIT 50", (channel, key),
    )
    return {"key": key, "quarantine": [dict(row) for row in rows]}


def history(db, data):
    channel = policy.channel_of(data)
    key = key_of(data["key"])
    rows = db.execute(
        "SELECT * FROM source_revision WHERE channel=? AND key=? ORDER BY revision DESC LIMIT 50",
        (channel, key),
    )
    return {"key": key, "revisions": [hydrate(row) for row in rows]}




def configure_facets(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS facet_index(
            channel TEXT NOT NULL,
            policy_version TEXT NOT NULL,
            market TEXT NOT NULL,
            band TEXT NOT NULL,
            key TEXT NOT NULL,
            PRIMARY KEY(channel,policy_version,market,band,key),
            FOREIGN KEY(channel,key) REFERENCES source_head(channel,key)
        )
    """)
    db.execute("CREATE INDEX IF NOT EXISTS facet_by_source ON facet_index(channel,key)")


def normalize_record(raw):
    low, high = raw["degrees_low"], raw["degrees_high"]
    if type(low) is not int or type(high) is not int or not -100 <= low <= high <= 80:
        raise ValueError("shipment temperature interval is impossible")
    pallets = raw["pallets"]
    if type(pallets) is not int or not 1 <= pallets <= 1000:
        raise ValueError("pallet count is outside truck limits")
    commodity = raw["commodity"]
    if not isinstance(commodity, str) or not 1 <= len(commodity.strip()) <= 100:
        raise ValueError("commodity is required")
    return {"market": policy.channel_of({"channel": raw["market"]}), "degrees_low": low,
            "degrees_high": high, "closes": policy.day_of(raw["closes"]),
            "pallets": pallets, "commodity": commodity.strip()}


def index_revision(db, channel, source, active):
    raw = source["data"]
    settings = active["settings"]
    if not source["active"] or raw["market"] not in settings["markets"]:
        return
    eligible = [(channel, active["version"], raw["market"], label, source["key"])
                for label, (low, high) in settings["bands"].items()
                if low <= raw["degrees_low"] <= raw["degrees_high"] <= high]
    db.executemany("INSERT OR IGNORE INTO facet_index VALUES(?,?,?,?,?)", eligible)


def ingest_indexed(db, data):
    response = ingest(db, data)
    if not response["admitted"] or response["replayed_revision"]:
        return response
    channel = policy.channel_of(data)
    source = response["source"]
    db.execute("DELETE FROM facet_index WHERE channel=? AND key=?", (channel, source["key"]))
    for (version,) in db.execute("SELECT version FROM policy_version WHERE channel=?", (channel,)):
        index_revision(db, channel, source, policy.definition(db, channel, version))
    return response


def candidates(db, channel, active, query):
    return [hydrate(row) for row in db.execute(
        "SELECT r.* FROM facet_index i JOIN source_head h USING(channel,key) "
        "JOIN source_revision r USING(channel,key,revision) "
        "WHERE i.channel=? AND i.policy_version=? AND i.market=? AND i.band=? "
        "AND r.active=1 ORDER BY r.key",
        (channel, active["version"], query["market"], query["band"]),
    )]
