"""Opaque document/party attribution from an already validated native source.

These fields describe review grouping only. They grant no posting authority
and never replace a collector's owner, date or financial-evidence checks.
"""
from operational_monitor_projection_integrity import fingerprint

PARTY_KINDS = frozenset({"provider", "bank", "courier", "store_driver", "supplier",
                         "employee_salary", "workspace_user", "advertising", "operating_expense"})
DOCUMENT_KINDS = frozenset({"order", "invoice", "receipt", "payment", "statement",
                            "salary", "advance", "movement", "period", "event",
                            "return", "asset", "stock_order", "piece"})


def text(value):
    return (type(value) is str and 0 < len(value) <= 180 and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def identifier(value):
    return (type(value) is str and 0 < len(value) <= 512 and value == value.strip()
            and all(ord(c) >= 32 and ord(c) != 127 for c in value))


def identity_fields(owner, document_kind, document_id, party_kind=None, party_id=None):
    if not identifier(owner) or document_kind not in DOCUMENT_KINDS:
        raise ValueError("monitor document attribution invalid")
    if not identifier(document_id):
        return {}  # Preserve the original finding as an unattributed source case.
    result = {"monitor_document_kind": document_kind,
              "monitor_document_key": fingerprint(["monitor-document-v1", owner, document_kind, document_id])}
    if party_kind is not None or party_id is not None:
        if party_kind not in PARTY_KINDS:
            raise ValueError("monitor party attribution invalid")
        if not identifier(party_id):
            return result
        result.update(monitor_party_kind=party_kind,
                      monitor_party_key=fingerprint(["monitor-party-v1", owner, party_kind, party_id]))
    return result


async def label_parties(db, owner, candidate):
    """Worker-only identity labels; no names or guessed IDs from customer text.

Unknown/deleted/ambiguous directory entries retain their document evidence
without acquiring a fictitious party. Only opaque keys reach the cache.
"""
    wanted = {}
    for row in candidate["findings"]:
        if row.get("monitor_party_kind") and row.get("monitor_party_key"):
            wanted.setdefault(row["monitor_party_kind"], set()).add(row["monitor_party_key"])
    names = {}
    fixed = {
        "provider": {"salla": "سلة", "tabby": "تابي", "tamara": "تمارا", "emkan": "إمكان", "paypal": "باي بال"},
        "advertising": {"snapchat": "سناب شات", "meta": "ميتا", "google_ads": "إعلانات جوجل", "tiktok": "تيك توك"},
    }
    directories = {"supplier": "mezan_suppliers_v2", "store_driver": "store_drivers",
                   "employee_salary": "operating_salaries"}
    for kind, keys in wanted.items():
        rows = [{"id": key, "name": name} for key, name in fixed.get(kind, {}).items()]
        if kind in directories:
            rows = await db[directories[kind]].find(
                {"user_id": owner}, {"_id": 0, "user_id": 1, "id": 1, "name": 1},
            ).limit(2001).to_list(2001)
            if len(rows) > 2000 or any(row.get("user_id") != owner for row in rows):
                raise ValueError("monitor party directory scope invalid")
        elif kind == "workspace_user":
            rows = await db["users"].find(
                {"$or": [{"id": owner}, {"created_by": owner}]},
                {"_id": 0, "id": 1, "name": 1, "created_by": 1},
            ).limit(2001).to_list(2001)
            if len(rows) > 2000 or any(row.get("id") != owner and row.get("created_by") != owner for row in rows):
                raise ValueError("monitor workspace identity scope invalid")
        elif kind in {"bank", "courier", "operating_expense"}:
            from operational_balance_sources import entities
            rows = await entities(db, owner, kind, include_unready=True)
        seen = set()
        for row in rows:
            identity, name = row.get("id"), row.get("name")
            if not identifier(identity):
                continue
            key = fingerprint(["monitor-party-v1", owner, kind, identity])
            if key not in keys:
                continue
            if key in seen:
                names.pop((kind, key), None)
                continue
            seen.add(key)
            if text(name):
                names[kind, key] = name
    return {**candidate, "findings": [
        {**row, **({"monitor_party_name": names[row["monitor_party_kind"], row["monitor_party_key"]]}
                   if (row.get("monitor_party_kind"), row.get("monitor_party_key")) in names else {})}
        for row in candidate["findings"]]}
