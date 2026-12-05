"""Manage immutable search policy versions and schedule online changes."""
from datetime import date
import json
import re

from ..codec import encode, payload_hash
from ..errors import ServiceError


CHANNEL = re.compile(r"[a-z][a-z0-9-]{0,31}\Z")
VERSION = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")


def configure(db):
    db.execute("""
        CREATE TABLE IF NOT EXISTS policy_version(
            channel TEXT NOT NULL,
            version TEXT NOT NULL,
            digest TEXT NOT NULL,
            settings TEXT NOT NULL,
            PRIMARY KEY(channel, version)
        )
    """)
    db.execute("""
        CREATE TABLE IF NOT EXISTS activation(
            channel TEXT NOT NULL,
            starts TEXT NOT NULL,
            version TEXT NOT NULL,
            reason TEXT NOT NULL,
            sequence INTEGER PRIMARY KEY,
            FOREIGN KEY(channel, version) REFERENCES policy_version(channel, version),
            UNIQUE(channel,starts)
        )
    """)


def channel_of(data):
    channel = data.get("channel", "primary")
    if not isinstance(channel, str) or not CHANNEL.fullmatch(channel):
        raise ValueError("channel must be a lowercase identifier")
    return channel


def version_of(value):
    if not isinstance(value, str) or not VERSION.fullmatch(value):
        raise ValueError("version must be a nonempty identifier")
    return value


def day_of(value):
    if not isinstance(value, str):
        raise ValueError("date must be YYYY-MM-DD")
    parsed = date.fromisoformat(value)
    if parsed.isoformat() != value:
        raise ValueError("date must be YYYY-MM-DD")
    return value


def definition(db, channel, version):
    row = db.execute(
        "SELECT * FROM policy_version WHERE channel=? AND version=?",
        (channel, version),
    ).fetchone()
    if row is None:
        raise ServiceError(404, "policy_unknown", "Policy version is unknown in this channel")
    return {"channel": channel, "version": version, "digest": row["digest"],
            "settings": json.loads(row["settings"])}


def stage(db, data):
    channel = channel_of(data)
    version = version_of(data["version"])
    settings = normalize_settings(data["settings"])
    checksum = payload_hash(settings)
    existing = db.execute(
        "SELECT digest FROM policy_version WHERE channel=? AND version=?",
        (channel, version),
    ).fetchone()
    if existing is not None:
        if existing["digest"] != checksum:
            raise ServiceError(409, "version_immutable", "Version already has different settings")
        return definition(db, channel, version)
    db.execute("INSERT INTO policy_version VALUES(?,?,?,?)",
               (channel, version, checksum, encode(settings)))
    return definition(db, channel, version)


def current(db, channel, day):
    row = db.execute(
        "SELECT version,starts,sequence FROM activation "
        "WHERE channel=? AND starts<=? ORDER BY starts DESC LIMIT 1",
        (channel, day),
    ).fetchone()
    if row is None:
        raise ServiceError(409, "policy_inactive", "No policy is effective on the requested date")
    active = definition(db, channel, row["version"])
    return active | {"effective_date": row["starts"], "activation": row["sequence"]}


def activate(db, data):
    channel = channel_of(data)
    version = version_of(data["version"])
    starts = day_of(data["starts"])
    definition(db, channel, version)
    reason = data.get("reason", "scheduled")
    if not isinstance(reason, str) or not reason.strip() or len(reason) > 240:
        raise ValueError("reason must have 1–240 characters")
    reason = reason.strip()
    existing = db.execute("SELECT version,reason FROM activation WHERE channel=? AND starts=?",
                          (channel, starts)).fetchone()
    if existing:
        if (existing["version"], existing["reason"]) != (version, reason):
            raise ServiceError(409, "activation_collision", "A different activation owns this date")
        return current(db, channel, starts)
    latest = db.execute("SELECT max(starts) FROM activation WHERE channel=?", (channel,)).fetchone()[0]
    if latest is not None and starts <= latest:
        raise ServiceError(409, "activation_retroactive", "Changes must advance the activation timeline")
    db.execute("INSERT INTO activation(channel,starts,version,reason) VALUES(?,?,?,?)",
               (channel, starts, version, reason))
    return current(db, channel, starts)


def read(db, data):
    return current(db, channel_of(data), day_of(data["day"]))


def timeline(db, data):
    channel = channel_of(data)
    start = day_of(data.get("from", "0001-01-01"))
    end = day_of(data.get("through", "9999-12-31"))
    if start > end:
        raise ValueError("timeline start must precede end")
    history = [dict(row) for row in db.execute(
        "SELECT starts,version,reason,sequence FROM activation "
        "WHERE channel=? AND starts BETWEEN ? AND ? ORDER BY starts LIMIT 250",
        (channel, start, end),
    )]
    return {"channel": channel, "activation_history": history}


def differing_keys(db, data):
    channel = channel_of(data)
    before = definition(db, channel, version_of(data["from"]))["settings"]
    after = definition(db, channel, version_of(data["to"]))["settings"]
    changed = {key: {"before": before.get(key), "after": after.get(key)}
               for key in sorted(before.keys() | after.keys())
               if before.get(key) != after.get(key)}
    return {"channel": channel, "changes": changed}




def normalize_settings(raw):
    if not isinstance(raw, dict) or not isinstance(raw.get("bands"), dict):
        raise ValueError("bands must map facet keys to Celsius intervals")
    bands = raw["bands"]
    if not 1 <= len(bands) <= 24:
        raise ValueError("1–24 bands are required")
    normalized = {}
    for key, interval in bands.items():
        name = channel_of({"channel": key})
        if not isinstance(interval, list) or len(interval) != 2:
            raise ValueError("temperature interval requires two endpoints")
        low, high = interval
        if type(low) is not int or type(high) is not int or not -100 <= low <= high <= 80:
            raise ValueError("temperature interval has invalid Celsius limits")
        normalized[name] = [low, high]
    aliases = raw.get("aliases", {})
    if not isinstance(aliases, dict) or len(aliases) > 50:
        raise ValueError("aliases must be an object of up to 50 entries")
    for alias, destination in aliases.items():
        channel_of({"channel": alias})
        if destination not in normalized or alias in normalized:
            raise ValueError("aliases must point to a facet and cannot shadow one")
    markets = raw["markets"]
    if not isinstance(markets, list) or not 1 <= len(markets) <= 30:
        raise ValueError("markets must contain 1–30 identifiers")
    return {"bands": normalized, "aliases": aliases,
            "markets": sorted({channel_of({"channel": value}) for value in markets})}


def stage_indexed(db, data):
    active = stage(db, data)
    from . import tenders as collection
    for record in collection.active_records(db, active["channel"]):
        collection.index_revision(db, active["channel"], record, active)
    return active | {"indexed": db.execute(
        "SELECT count(DISTINCT key) FROM facet_index WHERE channel=? AND policy_version=?",
        (active["channel"], active["version"]),
    ).fetchone()[0]}
