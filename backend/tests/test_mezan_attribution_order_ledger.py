import pytest

from mezan_attribution_order_ledger import build_order_attribution_ledger_row


def _identities():
    return [
        {"provider": "snapchat_ads", "account_id": "acc-1", "campaign_id": "cmp-1", "campaign_name": "National Day"},
        {"provider": "snapchat_ads", "account_id": "acc-1", "campaign_id": "cmp-2", "campaign_name": "Mugs"},
    ]


def test_exact_campaign_id_is_confirmed_and_decision_safe():
    order = {"id": "o1", "source_details": {"source": "snapchat", "campaign_id": "cmp-1"}}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["quality"] == "confirmed"
    assert row["attribution"]["decision_safe"] is True
    assert row["attribution"]["campaign_id"] == "cmp-1"
    assert row["attribution"]["match_method"] == "exact_campaign_id"


def test_unique_campaign_name_is_inferred_not_decision_safe():
    order = {"id": "o2", "source_details": {"source": "snapchat", "campaign_name": "Mugs"}}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["quality"] == "inferred"
    assert row["attribution"]["decision_safe"] is False
    assert row["attribution"]["campaign_id"] == "cmp-2"


def test_ambiguous_campaign_name_is_not_distributed():
    identities = _identities() + [
        {"provider": "snapchat", "account_id": "acc-2", "campaign_id": "cmp-3", "campaign_name": "Mugs"}
    ]
    order = {"id": "o3", "source_details": {"source": "snapchat", "campaign_name": "Mugs"}}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=identities)
    assert row["attribution"]["quality"] == "ambiguous"
    assert row["attribution"]["campaign_id"] is None
    assert row["attribution"]["decision_safe"] is False


def test_direct_order_remains_non_campaign():
    order = {"id": "o4", "source_details": {"source": "direct"}}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["quality"] == "unattributed"
    assert row["attribution"]["campaign_id"] is None
    assert row["attribution"]["match_method"] == "explicit_non_campaign_direct"


def test_provider_purchase_count_cannot_create_attribution():
    order = {"id": "o5", "provider_purchases": 12, "source": "salla_direct"}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["quality"] == "unattributed"
    assert row["evidence"]["provider_purchase_counts_used_for_attribution"] is False


def test_line_items_keep_product_and_variant_identity():
    order = {
        "id": "o6",
        "items": [
            {"product_id": "p1", "variant_id": "v1", "sku": "SKU-1", "name": "Cup", "quantity": 2, "total": 90}
        ],
    }
    row = build_order_attribution_ledger_row(order=order)
    assert row["line_items"][0]["product_id"] == "p1"
    assert row["line_items"][0]["product_variant_id"] == "v1"
    assert row["line_items"][0]["quantity"] == 2


def test_unknown_profit_remains_unknown_not_zero():
    row = build_order_attribution_ledger_row(order={"id": "o7"})
    assert row["profit"]["known"] is False
    assert row["profit"]["net_profit_sar"] is None
    assert row["profit"]["cogs_sar"] is None


def test_known_profit_is_preserved_without_reconstruction():
    row = build_order_attribution_ledger_row(
        order={"id": "o8"},
        profit_facts={"known": True, "net_profit_sar": 55.5, "revenue_sar": 200, "source_contract": "mezan_profit_engine_v2"},
    )
    assert row["profit"]["known"] is True
    assert row["profit"]["net_profit_sar"] == 55.5
    assert row["profit"]["source_contract"] == "mezan_profit_engine_v2"


def test_verified_campaign_product_link_enriches_only_after_campaign_match():
    order = {
        "id": "o9",
        "source_details": {"source": "snapchat", "campaign_id": "cmp-1"},
        "items": [{"product_id": "p1", "variant_id": "v1", "quantity": 1}],
    }
    links = [{
        "campaign_id": "cmp-1",
        "product_id": "p1",
        "product_variant_id": "v1",
        "association_id": "link-1",
        "evidence": {"verification_status": "verified", "source": "campaign_creation"},
    }]
    row = build_order_attribution_ledger_row(
        order=order,
        campaign_identities=_identities(),
        campaign_product_links=links,
    )
    assert len(row["verified_campaign_product_links"]) == 1
    assert row["verified_campaign_product_links"][0]["association_id"] == "link-1"



def _first_party_projected_order(*, raw_campaign=None):
    raw = {"id": "native-fixture-order"}
    if raw_campaign:
        raw["source_details"] = {"source": "snapchat", "campaign_id": raw_campaign}
    return {
        "order_number": "fixture-order",
        "ad_platform_source": "snapchat",
        "campaign_id": "cmp-2",
        "mezan_attribution": {
            "confidence": "strong", "matched_by": "visitor_id",
            "acquisition_touch": {"source": "snapchat", "campaign_id": "cmp-2"},
        },
        "raw_by_source": {"salla_direct": raw},
    }


def test_first_party_flat_campaign_is_not_financial_attribution():
    order = _first_party_projected_order()
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert row["profit"]["known"] is False
    assert row["profit"]["net_profit_sar"] is None
    assert order["mezan_attribution"]["confidence"] == "strong"
    assert order["campaign_id"] == "cmp-2"


def test_first_party_nested_campaign_is_not_reintroduced():
    order = _first_party_projected_order()
    del order["campaign_id"]
    order["metadata"] = {"campaign_id": "cmp-2"}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert order["metadata"]["campaign_id"] == "cmp-2"


def test_original_salla_campaign_wins_conflicting_first_party_projection():
    order = _first_party_projected_order(raw_campaign="cmp-1")
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is True
    assert row["attribution"]["campaign_id"] == "cmp-1"
    assert order["campaign_id"] == "cmp-2"


def test_original_salla_nested_campaign_survives_first_party_record():
    order = _first_party_projected_order()
    order["raw_by_source"]["salla_direct"]["metadata"] = {
        "source": "snapchat", "campaign": {"id": "cmp-1"},
    }
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is True
    assert row["attribution"]["campaign_id"] == "cmp-1"


def test_first_party_name_hint_does_not_become_canonical_inference():
    order = _first_party_projected_order()
    del order["campaign_id"]
    order["marketing"] = {"campaign_name": "Mugs"}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert row["attribution"]["campaign_id"] is None


def test_first_party_record_does_not_change_original_direct_salla_source():
    order = _first_party_projected_order()
    order["raw_by_source"]["salla_direct"]["source_details"] = {"source": "direct"}
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert row["attribution"]["marketing_source"] == "direct"
    assert row["attribution"]["match_method"] == "explicit_non_campaign_direct"



def test_original_provider_is_not_overridden_by_first_party_projection():
    order = _first_party_projected_order(raw_campaign="cmp-1")
    order["ad_platform_source"] = "meta"
    order["mezan_attribution"]["acquisition_touch"]["source"] = "meta"
    identities = _identities() + [{
        "provider": "meta", "account_id": "meta-account", "campaign_id": "cmp-2",
    }]
    row = build_order_attribution_ledger_row(order=order, campaign_identities=identities)
    assert row["attribution"]["provider"] == "snapchat"
    assert row["attribution"]["campaign_id"] == "cmp-1"
    assert row["attribution"]["account_id"] == "acc-1"
    assert order["mezan_attribution"]["acquisition_touch"]["source"] == "meta"



@pytest.mark.parametrize("marker", [{}, {"confidence": "confirmed"}, ["invalid"], "invalid", None],
                         ids=["empty", "partial", "list", "string", "null"])
def test_present_first_party_marker_cannot_authorize_flat_fields(marker):
    order = _first_party_projected_order()
    order["mezan_attribution"] = marker
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert row["attribution"]["campaign_id"] is None
    assert order["mezan_attribution"] == marker


def test_first_party_timestamp_alone_cannot_authorize_flat_fields():
    order = _first_party_projected_order()
    del order["mezan_attribution"]
    order["first_party_attribution_updated_at"] = "2026-08-14T10:00:00+00:00"
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is False
    assert row["attribution"]["campaign_id"] is None


def test_raw_salla_identity_survives_null_and_timestamp_markers():
    order = _first_party_projected_order(raw_campaign="cmp-1")
    order["mezan_attribution"] = None
    order["first_party_attribution_updated_at"] = "2026-08-14T10:00:00+00:00"
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert row["attribution"]["decision_safe"] is True
    assert row["attribution"]["campaign_id"] == "cmp-1"
    assert row["attribution"]["provider"] == "snapchat"


def _routing_probe(monkeypatch, order):
    import sys
    import types
    import mezan_attribution_ledger_sync as sync
    calls = {}

    async def native(_db, owner, evidence_order):
        calls["native"] = (owner, evidence_order)
        return [], []

    async def general(_db, owner):
        calls["general"] = owner
        return []

    async def upsert(_db, owner, **kwargs):
        calls["upsert"] = (owner, kwargs)
        return {"order_key": kwargs["order"]["order_number"], "attribution": {}, "profit": {}}

    monkeypatch.setitem(sys.modules, "integrations_control_center.tiktok_native_attribution",
                        types.SimpleNamespace(load_tiktok_order_evidence=native))
    monkeypatch.setattr(sync, "load_verified_campaign_product_links", general)
    monkeypatch.setattr(sync, "upsert_order_attribution_ledger", upsert)
    coroutine = sync.sync_order_to_attribution_ledger(object(), user_id="fixture-owner", order=order)
    try:
        yielded = coroutine.send(None)
    except StopIteration as complete:
        return calls, complete.value
    coroutine.close()
    raise AssertionError("Unexpected external await: " + repr(yielded))


def test_raw_tiktok_route_survives_conflicting_first_party_provider(monkeypatch):
    order = _first_party_projected_order()
    order["ad_platform_source"] = "meta"
    raw = order["raw_by_source"]["salla_direct"]
    raw["source_details"] = {"source": "tiktok", "campaign_id": "native-campaign"}
    calls, result = _routing_probe(monkeypatch, order)
    assert calls["native"] == ("fixture-owner", raw)
    assert "general" not in calls
    assert calls["upsert"][1]["order"] is order
    assert result["order_key"] == order["order_number"]


def test_native_tiktok_loader_uses_raw_candidates_without_first_party_overlay(monkeypatch):
    order = _first_party_projected_order()
    order["ad_platform_source"] = "tiktok"
    raw = order["raw_by_source"]["salla_direct"]
    raw["source_details"] = {"source": "tiktok", "campaign_id": "native-campaign"}
    calls, _ = _routing_probe(monkeypatch, order)
    assert calls["native"] == ("fixture-owner", raw)
    assert calls["upsert"][1]["order"] is order
    assert order["campaign_id"] == "cmp-2"


def test_existing_native_tiktok_routing_without_marker_is_preserved(monkeypatch):
    order = {"order_number": "fixture-order", "source_details": {
        "source": "tiktok", "campaign_id": "native-campaign",
    }}
    calls, _ = _routing_probe(monkeypatch, order)
    assert calls["native"] == ("fixture-owner", order)
    assert calls["upsert"][1]["order"] is order



def test_raw_hierarchy_wins_conflicting_first_party_hierarchy():
    order = _first_party_projected_order(raw_campaign="cmp-1")
    order.update(ad_group_id="journey-group", ad_id="journey-ad", creative_id="journey-creative")
    order["raw_by_source"]["salla_direct"]["source_details"].update(
        ad_group_id="native-group", ad_id="native-ad", creative_id="native-creative",
    )
    row = build_order_attribution_ledger_row(order=order, campaign_identities=_identities())
    assert tuple(row["attribution"][key] for key in ("ad_group_id", "ad_id", "creative_id")) == (
        "native-group", "native-ad", "native-creative",
    )
    assert order["ad_group_id"] == "journey-group"
    assert order["ad_id"] == "journey-ad"
    assert order["creative_id"] == "journey-creative"


def test_marketing_evidence_selection_keeps_original_order_profit_facts(monkeypatch):
    order = _first_party_projected_order(raw_campaign="cmp-1")
    order["mezan_profit"] = {"known": True, "net_profit_sar": 55.5,
                             "source_contract": "fixture-original-order-profit"}
    order["raw_by_source"]["salla_direct"]["mezan_profit"] = {
        "known": True, "net_profit_sar": 999, "source_contract": "fixture-raw-profit",
    }
    calls, result = _routing_probe(monkeypatch, order)
    assert calls["upsert"][1]["order"] is order
    facts = calls["upsert"][1]["profit_facts"]
    assert facts["known"] is True
    assert facts["net_profit_sar"] == 55.5
    assert facts["source_contract"] == "fixture-original-order-profit"
    assert result["order_key"] == order["order_number"]
