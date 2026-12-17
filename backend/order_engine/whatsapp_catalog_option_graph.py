"""Versioned READ-ONLY evidence for simple Salla conditional option graphs.

This evidence is not an inclusive surcharge or checkout quote. The consumer
must independently verify current storefront identity and inclusive fees.
Keep the older v1 product wire shape untouched.
"""
from .whatsapp_salla_catalog_projection import InvalidProduct, ident, amount


def _require(ok):
    if not ok:
        raise InvalidProduct("unsupported_option_graph")


def _inactive(value):
    return value is None or value is False or type(value) is int and value == 0


def conditional_option_graph(raw, projected):
    """Fail closed for unverified, advanced, SKU, cyclic or unknown conditions."""
    _require(type(raw) is dict and type(projected) is dict)
    _require(projected.get("options_verified") is True)
    _require(ident(raw.get("id")) == projected.get("product_id"))
    _require(raw.get("skus") == [] and not projected.get("variants"))
    _require(_inactive(raw.get("active_advance")) and _inactive(raw.get("has_restriction")))
    rows=raw.get("options")
    _require(type(rows) is list and 0 < len(rows) <= 32)
    options=projected["options"]
    _require(len(options)==len(rows))
    by_id={}
    values=set()
    result=[]
    for source, option in zip(rows, options):
        oid=ident(source.get("id"))
        _require(oid==option["id"] and oid not in by_id and oid not in values)
        _require(option["purpose"]=="form" and option["type"] in ("radio","select","text","textarea"))
        _require(all(_inactive(source.get(k)) for k in
            ("advance","associated_with_order_time","availability_range","not_same_day_order",
             "availability_duration","choose_date_time","from_date_time","to_date_time","block_days")))
        source_values=source.get("values")
        _require(type(source_values) is list and len(source_values)==len(option["values"])<=12)
        if option["type"] in ("text","textarea"):
            _require(not source_values and _inactive(source.get("additional_price")))
        else:
            _require(bool(source_values))
        choice_ids=set()
        for raw_value,value in zip(source_values,option["values"]):
            vid=ident(raw_value.get("id"))
            _require(vid==value["id"] and vid not in choice_ids and vid not in values and vid not in by_id and vid!=oid)
            _require("price" in raw_value and amount(raw_value["price"])==value["price_delta_sar"])
            _require(type(raw_value.get("is_out_of_stock")) is bool and raw_value["is_out_of_stock"] is value["out_of_stock"])
            _require(_inactive(raw_value.get("advance")))
            choice_ids.add(vid)
        values.update(choice_ids)
        by_id[oid]=(option,choice_ids)
        condition=option["condition"]
        if condition is not None:
            op=source.get("visibility_condition_type")
            _require(type(op) is str and op in ("=","==","!="))
            condition=dict(condition,operator="==" if op in ("=","==") else "!=")
        else:
            _require(all(source.get(k) in (None,"") for k in
                         ("visibility_condition_type","visibility_condition_option","visibility_condition_value")))
        result.append(dict(option,condition=condition))
    # Do not evaluate arbitrary expressions. A simple parent is a verified
    # single choice, and all chains must be complete and acyclic.
    parents={}
    for option in result:
        condition=option["condition"]
        if condition is not None:
            parent=condition["option_id"]
            _require(parent in by_id and parent!=option["id"])
            parent_option, choices=by_id[parent]
            _require(parent_option["type"] in ("radio","select") and condition["value_id"] in choices)
            parents[option["id"]]=parent
    for oid in parents:
        seen=set()
        while oid in parents:
            _require(oid not in seen)
            seen.add(oid)
            oid=parents[oid]
    return dict(projected,source="verified_salla_mezan_option_graph_v2",options=result)
