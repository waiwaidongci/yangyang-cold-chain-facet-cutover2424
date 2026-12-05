"""Apply independently versioned operational controls to search candidates."""
import json

from ..codec import encode, payload_hash
from ..errors import ServiceError
from . import tenders as collection, facets as policy


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS control(
            channel TEXT NOT NULL,
            key TEXT NOT NULL,
            version INTEGER NOT NULL,
            starts TEXT NOT NULL,
            config TEXT NOT NULL,
            digest TEXT NOT NULL,
            PRIMARY KEY(channel,key,version),
            UNIQUE(channel,key,starts)
        )
    """)


def snapshot(db, channel, key, day):
    row = db.execute(
        "SELECT version,starts,config,digest FROM control "
        "WHERE channel=? AND key=? AND starts<=? ORDER BY starts DESC LIMIT 1",
        (channel, key, day),
    ).fetchone()
    if row is None:
        return {"control_version": None, "config": None, "control_digest": None}
    return {"control_version": row["version"], "config": json.loads(row["config"]),
            "control_digest": row["digest"], "starts": row["starts"]}


def publish(db, data):
    channel = policy.channel_of(data)
    key = collection.key_of(data["key"])
    collection.read(db, {"channel": channel, "key": key})
    version = collection.revision_of(data["version"])
    starts = policy.day_of(data["starts"])
    config = normalize_control(data["config"])
    digest = payload_hash(config)
    existing = db.execute(
        "SELECT starts,digest FROM control WHERE channel=? AND key=? AND version=?",
        (channel, key, version),
    ).fetchone()
    if existing is not None:
        if (existing["starts"], existing["digest"]) != (starts, digest):
            raise ServiceError(409, "control_immutable", "Existing control cannot be rewritten")
        return snapshot(db, channel, key, starts)
    latest = db.execute(
        "SELECT version,starts FROM control "
        "WHERE channel=? AND key=? ORDER BY version DESC LIMIT 1", (channel, key),
    ).fetchone()
    if latest and (version <= latest["version"] or starts <= latest["starts"]):
        raise ServiceError(409, "control_out_of_order", "Control version and effective date must advance")
    db.execute("INSERT INTO control VALUES(?,?,?,?,?,?)",
               (channel, key, version, starts, encode(config), digest))
    return snapshot(db, channel, key, starts)


def read(db, data):
    channel = policy.channel_of(data)
    key = collection.key_of(data["key"])
    day = policy.day_of(data["day"])
    return {"key": key} | snapshot(db, channel, key, day)


def history(db, data):
    channel = policy.channel_of(data)
    key = collection.key_of(data["key"])
    rows = db.execute(
        "SELECT version,starts,config,digest FROM control WHERE channel=? AND key=? "
        "ORDER BY version DESC LIMIT 50", (channel, key),
    )
    return {"key": key, "control_history": [
        {"version": row["version"], "starts": row["starts"],
         "config": json.loads(row["config"]), "digest": row["digest"]} for row in rows
    ]}


def eligibility(db, channel, record, query):
    live = snapshot(db, channel, record["key"], query["day"])
    if live["config"] is None:
        return live | {"eligible": False, "reason": "missing_control"}
    allowed, reason = qualify(record["data"], live["config"],
                              query | {"source_revision": record["revision"]})
    return live | {"eligible": allowed, "reason": reason}


def inspect(db, data):
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    keys = data.get("keys", [])
    if not isinstance(keys, list) or not 1 <= len(keys) <= 100:
        raise ValueError("keys must contain 1–100 source identifiers")
    states = {}
    for key in keys:
        key = collection.key_of(key)
        if key not in states:
            states[key] = snapshot(db, channel, key, day)
    absent = [key for key, control in states.items() if control["config"] is None]
    return {"day": day, "controls": states, "missing": sorted(absent)}


def integer(value, name, minimum=0, maximum=100_000):
    if type(value) is not int or not minimum <= value <= maximum:
        raise ValueError(f"{name} must be an integer from {minimum} to {maximum}")
    return value


def choice(value, name, allowed):
    if not isinstance(value, str) or value not in allowed:
        raise ValueError(f"{name} must be one of {', '.join(sorted(allowed))}")
    return value




def normalize_control(raw):
    lowest = integer(raw["audited_low"], "audited_low", -100, 80)
    highest = integer(raw["audited_high"], "audited_high", lowest, 80)
    licensed = raw["licensed"]
    if type(licensed) is not bool:
        raise ValueError("licensed must be boolean")
    return {"audited_low": lowest, "audited_high": highest, "licensed": licensed,
            "slots": integer(raw["slots"], "slots", 0, 1000)}


def qualify(source, control, query):
    if not control["licensed"]:
        return False, "license_invalid"
    if not control["audited_low"] <= source["degrees_low"] <= source["degrees_high"] <= control["audited_high"]:
        return False, "calibration_gap"
    if control["slots"] < query["pallets"]:
        return False, "carrier_capacity"
    return True, None


def corridor_audit(db, data):
    channel = policy.channel_of(data)
    day = policy.day_of(data["day"])
    market = policy.channel_of({"channel": data["market"]})
    candidates = [record for record in collection.active_records(db, channel)
                  if record["data"]["market"] == market and record["data"]["closes"] >= day]
    gap_types = {}
    for record in candidates:
        query = {"day": day, "pallets": record["data"]["pallets"]}
        evaluation = eligibility(db, channel, record, query)
        if not evaluation["eligible"]:
            gap_types.setdefault(evaluation["reason"], []).append(record["key"])
    return {"market": market, "requirements_examined": len(candidates), "carrier_gaps": gap_types}
