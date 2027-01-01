"""Ad breakdowns are nested, non-additive views of the campaign cohort."""
from collections import defaultdict

from order_currency import salla_order_currency_fields
from salla_marketing_attribution import field_values
from .campaign_hover_native_sources import _array_snapshots, read_native_campaign_sources


async def snapchat_aliases(db, owner, labels, accounts):
    from .campaign_hover import _read
    names = [name for provider, name in labels.values() if provider == "snapchat"]
    if not names:
        return {}
    rows, ok = await _read(db, "mezan_snapchat_entities_v2", {
        "user_id": owner, "entity_type": "campaign", "display_name": {"$in": names}},
        {"_id": 0, "ad_account_id": 1, "external_id": 1, "display_name": 1})
    matches = defaultdict(set)
    if ok:
        for row in rows:
            matches[row.get("display_name")].add((row.get("ad_account_id"), row.get("external_id")))
    aliases = {}
    for scope, (provider, name) in labels.items():
        if provider == "snapchat" and len(matches[name]) == 1:
            account, cid = next(iter(matches[name]))
            if (provider, account) in accounts and isinstance(cid, str) and cid and not cid.startswith("salla:"):
                aliases[scope] = cid
    return aliases


async def catalog(db, owner, keys):
    from .campaign_hover import _read
    ads = defaultdict(dict)
    group_names = {}
    snap = [cid for cid, key in keys.items() if key[0] == "snapchat"]
    if snap:
        fields = dict(_id=0, ad_account_id=1, external_id=1, campaign_id=1,
                      display_name=1, ad_squad_id=1)
        query = {"user_id": owner, "campaign_id": {"$in": snap}}
        groups, ok = await _read(db, "mezan_snapchat_entities_v2",
                                 {**query, "entity_type": "ad_squad"}, fields)
        squad_names = {(r.get("ad_account_id"), r.get("external_id")): r.get("display_name") for r in groups}
        parents = {(r.get("ad_account_id"), r.get("external_id")): r.get("campaign_id")
                   for r in groups if r.get("external_id")}
        rows, complete = await _read(db, "mezan_snapchat_entities_v2", {
            "user_id": owner, "entity_type": "ad", "$or": [
                {"campaign_id": {"$in": snap}}, {"ad_squad_id": {"$in": [k[1] for k in parents]}}]}, fields)
        if ok and complete:
            for row in rows:
                account = row.get("ad_account_id")
                parent = parents.get((account, row.get("ad_squad_id")))
                cid = row.get("campaign_id") or parent
                aid = row.get("external_id")
                if aid and (not parent or parent == cid) and keys.get(cid) == ("snapchat", account):
                    gid = row.get("ad_squad_id")
                    if parent and gid:
                        group_names[cid, aid] = (gid, squad_names.get((account, gid)))
                    ads[cid][aid] = row.get("display_name") or aid
    tik = [cid for cid, key in keys.items() if key[0] == "tiktok"]
    if tik:
        rows, ok = await _array_snapshots(db, "mezan_tiktok_entities_v2", {
            "user_id": owner, "entity_type": "ad", "complete": True,
            "source_mode": "tiktok_native_hierarchy_v2"}, "entities", "campaign_id",
            tik, ["ad_account_id"], capacity=500)
        groups, groups_ok = await _array_snapshots(db, "mezan_tiktok_entities_v2", {
            "user_id": owner, "entity_type": "adgroup", "complete": True,
            "source_mode": "tiktok_native_hierarchy_v2"}, "entities", "campaign_id",
            tik, ["ad_account_id"], capacity=500)
        names = {(r.get("ad_account_id"), g.get("campaign_id"), g.get("entity_id")): g.get("entity_name")
                 for r in groups if groups_ok for g in r["selected"]}
        if ok:
            for row in rows:
                for item in row["selected"]:
                    cid, aid = item.get("campaign_id"), item.get("entity_id")
                    if aid and keys.get(cid) == ("tiktok", row.get("ad_account_id")):
                        gid = item.get("adgroup_id")
                        group_names[cid, aid] = (gid, names.get((row.get("ad_account_id"), cid, gid)))
                        ads[cid][aid] = item.get("entity_name") or aid
    return ads, group_names


def match_ad(raw, ads):
    ids = field_values(raw, "ad_id")
    if ids:
        return ids[0] if len(ids) == 1 and ids[0] in ads else None
    tags = field_values(raw, "utm_content", "content")
    if len(tags) == 1:
        matches = [aid for aid, name in ads.items() if tags[0] in (aid, name)]
        if len(matches) == 1:
            return matches[0]
    return None


async def breakdown(db, owner, reports, cohorts, accounts, windows, now):
    from .campaign_hover import _amount, _blank
    keys = {cid: (r["provider"], r["account_id"]) for cid, r in reports.items()
            if r.get("account_id") and r.get("orders") is not None}
    ads, group_names = await catalog(db, owner, keys)
    ids = list({aid for group in ads.values() for aid in group})
    if not ids or len(ids) > 500:
        return {}, {}
    active = {key: accounts[key] for key in keys.values() if key[0] in ("snapchat", "tiktok")}
    _, facts, ok = await read_native_campaign_sources(db, owner, ids, active, windows, now, level="ad")
    amounts = defaultdict(list)
    if ok:
        for aid, key, fact in facts:
            value = _amount(fact.get("spend_sar"))
            if value is None and fact.get("currency_native") == "SAR":
                value = _amount(fact.get("spend_native"))
            amounts[key, aid, fact.get("campaign_id")].append(value)
    children, subsets = {}, {}
    for cid, group in ads.items():
        parent = reports[cid]
        buckets = defaultdict(list)
        for row in cohorts[cid]:
            raw = row["raw_by_source"]["salla_direct"]
            buckets[match_ad(raw, group)].append(row)
        parent.update(ads=[], campaign_only_orders=len(buckets[None]))
        for aid, name in group.items():
            values = amounts[keys[cid], aid, cid if keys[cid][0] == "snapchat" else None]
            spend = values[0] if len(values) == 1 else None
            orders = buckets[aid]
            if not orders and not spend:
                continue
            sales = [_amount(salla_order_currency_fields(r["raw_by_source"]["salla_direct"]).get("total_amount_sar"))
                     for r in orders]
            child = {**_blank(cid), "ad_id": aid, "ad_name": name, "orders": len(orders),
                     "provider": keys[cid][0], "account_id": keys[cid][1],
                     "spend_sar": spend, "sales_sar": None if None in sales else round(sum(sales), 2),
                     "spend_warning": "intraday_ad_attribution"}
            gid, group_name = group_names.get((cid, aid), (None, None))
            child.update(group_name=group_name if group_name != gid else None,
                         group_id=gid, unique_name=sum(name == n or name == k for k, n in group.items()) == 1)
            parent["ads"].append(child)
            children[cid, aid] = child
            subsets[cid, aid] = orders
    return children, subsets
