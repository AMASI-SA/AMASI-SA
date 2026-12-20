from copy import deepcopy
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import APIRouter, BackgroundTasks, HTTPException
from pydantic import ValidationError

from integrations_control_center import snapchat_campaign_management as module
from integrations_control_center import snapchat_entity_settings as settings_module


class Result:
    def __init__(self, matched_count=1):
        self.matched_count = matched_count


def _matches(row, query):
    return all(row.get(key) == value for key, value in query.items())


class Collection:
    def __init__(self):
        self.rows = []

    async def create_index(self, *args, **kwargs):
        return kwargs.get("name")

    async def insert_one(self, row):
        self.rows.append(deepcopy(row))

    async def find_one(self, query, projection=None):
        for row in self.rows:
            if _matches(row, query):
                output = deepcopy(row)
                if projection and projection.get("_id") == 0:
                    output.pop("_id", None)
                return output
        return None

    async def update_one(self, query, update, upsert=False):
        for row in self.rows:
            if not _matches(row, query):
                continue
            row.update(deepcopy(update.get("$set") or {}))
            for key, value in (update.get("$inc") or {}).items():
                row[key] = row.get(key, 0) + value
            return Result(1)
        return Result(0)


class DB:
    def __init__(self):
        self.collections = {}

    def __getitem__(self, name):
        return self.collections.setdefault(name, Collection())


class Provider:
    def __init__(self):
        self.entities = {}
        self.executions = []
        self.reads = []

    async def management_role(self, account, action):
        return {"allowed": True, "role": "general", "reason": None}

    async def read_entity(self, entity_type, entity_id):
        self.reads.append((entity_type, entity_id))
        return deepcopy(self.entities[(entity_type, entity_id)])

    async def execute(self, operation):
        self.executions.append(deepcopy(operation))
        if operation["method"] == "POST":
            source = deepcopy(operation["body"][operation["plural"]][0])
            entity_id = f"created-{operation['entity_type']}"
            source["id"] = entity_id
            self.entities[(operation["entity_type"], entity_id)] = source
            return deepcopy(source)
        entity_id = operation.get("target_id")
        if not entity_id:
            entity_id = operation["path"].rsplit("/", 1)[-1]
        current = self.entities[(operation["entity_type"], entity_id)]
        for patch in operation["body"]:
            key = patch["path"].lstrip("/")
            if patch["op"] == "remove":
                current.pop(key, None)
            else:
                current[key] = deepcopy(patch.get("value"))
        return deepcopy(current)


def fresh_settings_timestamps():
    observed = datetime.now(timezone.utc)
    return {
        "settings_synced_at": observed.isoformat(),
        "provider_updated_at": (observed - timedelta(seconds=30)).isoformat(),
        "freshness_seconds": 0,
        "freshness_threshold_seconds": 1800,
        "reason": "provider_snapshot_fresh",
    }


@pytest.fixture(autouse=True)
def fresh_management_settings_gate(monkeypatch):
    async def resolve_settings(
        db,
        user_id,
        entity_type,
        unified_entity_id,
        provider_entity_id=None,
        parent_unified_id=None,
        *,
        now=None,
    ):
        return {
            "unified_entity_id": unified_entity_id,
            "provider_entity_id": provider_entity_id or unified_entity_id,
            "provider_parent_id": parent_unified_id,
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": True, "reason": "available"},
            },
            **fresh_settings_timestamps(),
            "currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
            "bid_micro": 20_000_000,
            "bid_usd": 20.0,
            "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
        }

    async def list_settings(
        db,
        user_id,
        entity_type=None,
        *,
        limit=500,
        now=None,
    ):
        return []

    monkeypatch.setattr(
        module, "resolve_financial_management_settings", resolve_settings
    )
    monkeypatch.setattr(
        settings_module, "list_financial_management_settings", list_settings
    )


class FailingAccessTokenContext:
    def __init__(self, error):
        self.error = error

    async def access_token(self):
        raise self.error


def campaign_create(**overrides):
    values = {
        "action": "campaign.create",
        "account_id": "account-1",
        "payload": {
            "name": "Mezan safe campaign",
            "start_time": "2026-08-11T00:00:00Z",
            "objective_v2_properties": {"objective_v2_type": "SALES"},
            "daily_budget_micro": 40_000_000,
        },
        "reason": "اختبار إنشاء آمن ومتوقف",
        "idempotency_key": "campaign-create-001",
    }
    values.update(overrides)
    return module.SnapchatManagementProposalInput(**values)


def ad_squad_create(**overrides):
    values = {
        "action": "ad_squad.create",
        "account_id": "account-1",
        "parent_id": "campaign-1",
        "payload": {
            "name": "Mezan safe ad squad",
            "type": "SNAP_ADS",
            "targeting": {"geos": ["sa"]},
            "placement_v2": {"config": "AUTOMATIC"},
            "billing_event": "IMPRESSION",
            "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
            "optimization_goal": "IMPRESSIONS",
            "daily_budget_micro": 40_000_000,
        },
        "reason": "اختبار إنشاء مجموعة إعلانية متوقفة",
        "idempotency_key": "ad-squad-create-001",
    }
    values.update(overrides)
    return module.SnapchatManagementProposalInput(**values)


@pytest.mark.asyncio
async def test_management_provider_converts_reauth_token_error_to_bounded_json():
    provider = module.SnapchatManagementProvider(DB(), "owner-1")
    provider.context = FailingAccessTokenContext(
        module.SnapchatNativeSyncError(
            "snapchat_needs_reauth",
            "Snapchat authorization must be renewed.",
            status_code=409,
            result={
                "needs_reauth": True,
                "access_token": "must-not-leak",
                "provider_payload": {"secret": "must-not-leak"},
            },
        )
    )

    with pytest.raises(HTTPException) as raised:
        await provider._request("GET", "/me/organizations")

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "snapchat_needs_reauth",
        "message": "Snapchat authorization must be renewed.",
        "retryable": False,
        "needs_reauth": True,
    }
    assert "must-not-leak" not in str(raised.value.detail)


@pytest.mark.asyncio
async def test_management_provider_preserves_retryable_token_failure_contract():
    provider = module.SnapchatManagementProvider(DB(), "owner-1")
    provider.context = FailingAccessTokenContext(
        module.SnapchatNativeSyncError(
            "snapchat_token_refresh_failed",
            "Snapchat token refresh failed.",
            status_code=502,
            retryable=True,
        )
    )

    with pytest.raises(HTTPException) as raised:
        await provider._request("POST", "/adaccounts/account-1/campaigns", body={})

    assert raised.value.status_code == 502
    assert raised.value.detail == {
        "code": "snapchat_token_refresh_failed",
        "message": "Snapchat token refresh failed.",
        "retryable": True,
    }


@pytest.mark.asyncio
async def test_provider_get_rejects_wrapper_identity_different_from_requested_path(
    monkeypatch,
):
    provider = module.SnapchatManagementProvider(DB(), "owner-1")

    async def wrong_entity(*args, **kwargs):
        return {
            "campaigns": [
                {
                    "sub_request_status": "SUCCESS",
                    "campaign": {"id": "wrong-campaign", "status": "PAUSED"},
                }
            ]
        }

    monkeypatch.setattr(provider, "_request", wrong_entity)

    with pytest.raises(HTTPException) as raised:
        await provider.read_entity("campaign", "expected-campaign")

    assert raised.value.detail == {
        "code": "snapchat_management_provider_identity_mismatch",
        "phase": "provider_get_response",
        "expected_provider_entity_id": "expected-campaign",
        "actual_provider_entity_id": "wrong-campaign",
    }


def test_campaign_creation_is_forced_paused_and_uses_fixed_snap_path():
    operation = module.build_snapchat_operation(campaign_create())
    entity = operation["body"]["campaigns"][0]
    assert operation["method"] == "POST"
    assert operation["path"] == "/adaccounts/account-1/campaigns"
    assert entity["status"] == "PAUSED"
    assert entity["ad_account_id"] == "account-1"
    assert operation["activates_delivery"] is False


def test_active_create_is_rejected_even_when_activation_is_acknowledged():
    with pytest.raises(ValidationError):
        campaign_create(
            payload={
                "name": "unsafe",
                "start_time": "2026-08-11T00:00:00Z",
                "status": "ACTIVE",
                "objective_v2_properties": {"objective_v2_type": "SALES"},
            },
            activation_acknowledged=True,
        )


def test_campaign_update_uses_json_patch_not_put():
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="campaign-1",
        payload={"status": "PAUSED", "daily_budget_micro": 55_000_000},
        reason="خفض الميزانية وإيقاف الحملة",
        idempotency_key="campaign-update-001",
    )
    operation = module.build_snapchat_operation(payload)
    assert operation["method"] == "PATCH"
    assert operation["path"] == "/adaccounts/account-1/campaigns/campaign-1"
    assert {patch["path"] for patch in operation["body"]} == {
        "/daily_budget_micro",
        "/status",
    }


def test_unverified_context_cannot_be_used_as_decision_basis():
    with pytest.raises(ValidationError, match="only verified evidence"):
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="campaign-1",
            payload={"status": "PAUSED"},
            reason="اقتراح موسمي غير متحقق",
            idempotency_key="unverified-evidence-used",
            supporting_evidence=[
                {
                    "kind": "payday",
                    "value": "يوم 27",
                    "source": "اقتراح المستخدم",
                    "verification_status": "user_suggestion",
                    "confidence": 0.4,
                    "used_in_decision": True,
                    "weight": 0.2,
                }
            ],
        )


def test_external_proposal_cannot_self_mark_evidence_verified():
    with pytest.raises(ValidationError, match="Mezan collectors"):
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="campaign-1",
            payload={"status": "PAUSED"},
            reason="النتائج والمخزون هما الأساس",
            idempotency_key="verified-supporting-evidence",
            supporting_evidence=[
                {
                    "kind": "inventory",
                    "value": {"quantity": 0},
                    "source": "mezan_products_v2",
                    "verification_status": "verified",
                    "confidence": 1,
                    "used_in_decision": True,
                    "weight": 0.8,
                }
            ],
        )


def test_product_scope_is_explicit_and_separate_from_sales_attribution():
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="campaign-1",
        payload={"daily_budget_micro": 70_000_000},
        reason="توسيع مبيعات منتج المشط مع حماية المكسب",
        idempotency_key="comb-product-scope",
        products=[
            {
                "product_id": "710474094",
                "product_name": "مشط شنب ولحية معدني مخصص بالاسم",
            }
        ],
    )

    assert payload.products[0].product_id == "710474094"
    assert payload.products[0].product_name.startswith("مشط شنب")


def test_budget_above_runtime_ceiling_is_rejected(monkeypatch):
    monkeypatch.setenv(module.MAX_DAILY_BUDGET_ENV, "10000000")
    with pytest.raises(ValueError, match="safety range|between"):
        module.build_snapchat_operation(
            campaign_create(
                payload={
                    "name": "too high",
                    "start_time": "2026-08-11T00:00:00Z",
                    "objective_v2_properties": {"objective_v2_type": "SALES"},
                    "daily_budget_micro": 11_000_000,
                }
            )
        )


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("entity_kind", "field", "invalid_value"),
    [
        ("campaign", "daily_budget_micro", 90_000_000.5),
        ("campaign", "daily_budget_micro", float("inf")),
        ("campaign", "daily_budget_micro", "90000000"),
        ("campaign", "lifetime_spend_cap_micro", True),
        ("ad_squad", "lifetime_budget_micro", True),
        ("ad_squad", "bid_micro", False),
    ],
)
async def test_invalid_micro_types_fail_before_any_provider_write(
    monkeypatch,
    entity_kind,
    field,
    invalid_value,
):
    db = DB()
    provider = Provider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    monkeypatch.setattr(module, "_selected_account", selected)
    if entity_kind == "campaign":
        payload_values = deepcopy(campaign_create().payload)
        payload_values[field] = invalid_value
        payload = campaign_create(
            payload=payload_values,
            idempotency_key=f"invalid-campaign-{field}-{type(invalid_value).__name__}",
        )
    else:
        payload_values = deepcopy(ad_squad_create().payload)
        if field == "lifetime_budget_micro":
            payload_values.pop("daily_budget_micro")
        payload_values[field] = invalid_value
        payload = ad_squad_create(
            payload=payload_values,
            idempotency_key=f"invalid-ad-squad-{field}-{type(invalid_value).__name__}",
        )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.status_code == 422
    assert raised.value.detail["code"] == "snapchat_management_payload_invalid"
    assert raised.value.detail["message"] == f"{field} must be an integer"
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


def test_creative_requires_profile_and_does_not_accept_status():
    with pytest.raises(ValueError, match="profile_properties.profile_id"):
        module.build_snapchat_operation(
            module.SnapchatManagementProposalInput(
                action="creative.create",
                account_id="account-1",
                payload={
                    "name": "creative",
                    "type": "SNAP_AD",
                    "headline": "متجر أماسي",
                    "top_snap_media_id": "media-1",
                },
                reason="اختبار متطلبات الإبداع",
                idempotency_key="creative-profile-required",
            )
        )

    with pytest.raises(ValueError, match="unsupported fields: status"):
        module.build_snapchat_operation(
            module.SnapchatManagementProposalInput(
                action="creative.create",
                account_id="account-1",
                payload={
                    "name": "creative",
                    "type": "SNAP_AD",
                    "headline": "متجر أماسي",
                    "top_snap_media_id": "media-1",
                    "profile_properties": {"profile_id": "profile-1"},
                    "status": "PAUSED",
                },
                reason="اختبار منع حقول غير مدعومة",
                idempotency_key="creative-status-rejected",
            )
        )


@pytest.mark.asyncio
async def test_full_create_approval_execute_and_verified_rollback(monkeypatch):
    db = DB()
    provider = Provider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "display_name": "AMASI"}

    async def upsert(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")

    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        campaign_create(),
        provider=provider,
    )
    assert preview["status"] == "previewed"
    assert preview["creates_paused"] is True
    assert preview["provider_write_reached"] is False

    approved = await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )
    assert approved["status"] == "approved"

    completed = await module.execute_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        provider=provider,
    )
    assert completed["status"] == "completed"
    assert completed["verification"]["verified"] is True
    assert completed["verification"]["status"] == "PAUSED"

    rolled_back = await module.rollback_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementRollbackInput(
            confirmation_phrase=completed["confirmation_phrase"],
            reason="إنهاء اختبار الحملة المتوقفة",
        ),
        provider=provider,
    )
    assert rolled_back["status"] == "rolled_back"
    assert provider.entities[("campaign", "created-campaign")]["status"] == "PAUSED"


@pytest.mark.asyncio
async def test_rollback_rejects_wrong_provider_read_identity_before_write(monkeypatch):
    class WrongRollbackReadProvider(Provider):
        wrong_identity = False

        async def read_entity(self, entity_type, entity_id):
            entity = await super().read_entity(entity_type, entity_id)
            if self.wrong_identity:
                entity["id"] = "wrong-campaign"
            return entity

    db = DB()
    provider = WrongRollbackReadProvider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "display_name": "AMASI"}

    async def upsert(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        campaign_create(idempotency_key="rollback-wrong-identity"),
        provider=provider,
    )
    await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )
    completed = await module.execute_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        provider=provider,
    )
    provider.wrong_identity = True
    writes_before_rollback = len(provider.executions)

    with pytest.raises(HTTPException) as raised:
        await module.rollback_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            preview["proposal_id"],
            module.SnapchatManagementRollbackInput(
                confirmation_phrase=completed["confirmation_phrase"],
                reason="اختبار منع التراجع على هوية خاطئة",
            ),
            provider=provider,
        )

    assert raised.value.detail == {
        "code": "snapchat_management_provider_identity_mismatch",
        "phase": "rollback_prewrite_read",
        "expected_provider_entity_id": "created-campaign",
        "actual_provider_entity_id": "wrong-campaign",
    }
    assert len(provider.executions) == writes_before_rollback
    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    assert stored["status"] == "completed"
    assert stored["rollback_write_state"] == "not_attempted"
    assert stored["rollback_write_uncertain"] is False


@pytest.mark.asyncio
async def test_execution_kill_switch_blocks_before_provider_write(monkeypatch):
    db = DB()
    proposal_id = "01234567-0000-0000-0000-000000000000"
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "approved",
        }
    )
    monkeypatch.delenv(module.MUTATIONS_ENABLED_ENV, raising=False)
    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            proposal_id,
            provider=Provider(),
        )
    assert raised.value.detail["code"] == "snapchat_campaign_mutations_disabled"


@pytest.mark.asyncio
async def test_activation_has_independent_kill_switch(monkeypatch):
    db = DB()
    proposal_id = "11234567-0000-0000-0000-000000000000"
    activation_operation = module.build_snapchat_operation(
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="campaign-1",
            payload={"status": "ACTIVE"},
            reason="اختبار مفتاح تشغيل مستقل",
            idempotency_key="activation-switch-test",
            activation_acknowledged=True,
        )
    )
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "approved",
            "account_id": "account-1",
            "target_id": "campaign-1",
            "action": "campaign.update",
            "operation": activation_operation,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=10)
            ).isoformat(),
        }
    )
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    monkeypatch.delenv(module.ACTIVATION_ENABLED_ENV, raising=False)
    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            proposal_id,
            provider=Provider(),
        )
    assert raised.value.detail["code"] == "snapchat_campaign_activation_disabled"


@pytest.mark.asyncio
async def test_update_proposal_rejects_campaign_from_other_account(monkeypatch):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "campaign-1")] = {
        "id": "campaign-1",
        "ad_account_id": "another-account",
        "status": "PAUSED",
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1"}

    monkeypatch.setattr(module, "_selected_account", selected)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="campaign-1",
        payload={"status": "PAUSED"},
        reason="اختبار عزل الحسابات الإعلانية",
        idempotency_key="campaign-update-other-account",
    )
    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )
    assert raised.value.detail["code"] == "snapchat_management_target_account_mismatch"


@pytest.mark.asyncio
async def test_recent_improvement_is_documented_without_becoming_a_fixed_rule(
    monkeypatch,
):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "campaign-1")] = {
        "id": "campaign-1",
        "ad_account_id": "account-1",
        "status": "ACTIVE",
        "daily_budget_micro": 100_000_000,
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "timezone": "Asia/Riyadh"}

    async def baseline(*args, **kwargs):
        return {
            "windows": [{"days": 3}, {"days": 7}],
            "recent_trend": {"recent_improving": True},
            "inventory": [],
            "inventory_delivery_blocked": False,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_capture_proposal_baseline", baseline)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="campaign-1",
        payload={"status": "PAUSED"},
        reason="أفكر في الإيقاف رغم التحسن",
        idempotency_key="recent-improvement-pause",
    )

    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        payload,
        provider=provider,
    )

    assert preview["status"] == "previewed"
    assert preview["trend_review"] == {
        "recent_improvement_observed": True,
        "delivery_decrease_or_pause": True,
        "separate_explanation_recorded": False,
        "policy": ("supporting_observation_only; never_a_fixed_rule_or_primary_basis"),
    }


@pytest.mark.asyncio
async def test_verified_out_of_stock_blocks_budget_increase(monkeypatch):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "campaign-1")] = {
        "id": "campaign-1",
        "ad_account_id": "account-1",
        "status": "ACTIVE",
        "daily_budget_micro": 100_000_000,
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "timezone": "Asia/Riyadh"}

    async def baseline(*args, **kwargs):
        return {
            "windows": [{"days": 14}],
            "recent_trend": {"recent_improving": False},
            "inventory": [
                {
                    "salla_product_id": "101",
                    "status": "out_of_stock",
                    "quantity": 0,
                    "delivery_blocked": True,
                }
            ],
            "inventory_delivery_blocked": True,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_capture_proposal_baseline", baseline)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="campaign-1",
        payload={"daily_budget_micro": 120_000_000},
        reason="اختبار منع الرفع مع نفاد المخزون",
        idempotency_key="inventory-blocks-budget-rise",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.detail["code"] == (
        "snapchat_management_inventory_blocks_delivery_increase"
    )
    assert raised.value.detail["inventory"][0]["status"] == "out_of_stock"


@pytest.mark.asyncio
async def test_failed_verification_without_verified_after_snapshot_blocks_rollback(
    monkeypatch,
):
    db = DB()
    provider = Provider()
    proposal_id = "21234567-0000-0000-0000-000000000000"
    provider.entities[("campaign", "created-campaign")] = {
        "id": "created-campaign",
        "ad_account_id": "account-1",
        "status": "ACTIVE",
    }
    operation = module.build_snapchat_operation(campaign_create())
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "failed",
            "account_id": "account-1",
            "action": "campaign.create",
            "provider_write_reached": True,
            "provider_entity_id": "created-campaign",
            "operation": operation,
        }
    )

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1"}

    async def upsert(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    with pytest.raises(HTTPException) as raised:
        await module.rollback_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            proposal_id,
            module.SnapchatManagementRollbackInput(
                confirmation_phrase="تراجع 21234567",
                reason="إيقاف كيان وصل إلى Snapchat قبل فشل التحقق",
            ),
            provider=provider,
        )
    assert raised.value.detail["code"] == (
        "snapchat_management_rollback_verified_snapshot_missing"
    )
    assert provider.entities[("campaign", "created-campaign")]["status"] == "ACTIVE"


@pytest.mark.asyncio
async def test_execution_rejects_stale_approved_proposal(monkeypatch):
    db = DB()
    proposal_id = "31234567-0000-0000-0000-000000000000"
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "approved",
            "expires_at": (
                datetime.now(timezone.utc) - timedelta(minutes=1)
            ).isoformat(),
        }
    )
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            proposal_id,
            provider=Provider(),
        )
    assert raised.value.detail["code"] == "snapchat_management_proposal_expired"


@pytest.mark.asyncio
async def test_execution_rejects_tampered_provider_path(monkeypatch):
    db = DB()
    proposal_id = "41234567-0000-0000-0000-000000000000"
    operation = module.build_snapchat_operation(campaign_create())
    operation["path"] = "/adaccounts/another-account/campaigns"
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "approved",
            "account_id": "account-1",
            "action": "campaign.create",
            "operation": operation,
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=10)
            ).isoformat(),
        }
    )
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            proposal_id,
            provider=Provider(),
        )
    assert (
        raised.value.detail["code"] == "snapchat_management_operation_integrity_failed"
    )


def test_nested_bulk_error_preserves_safe_provider_detail():
    with pytest.raises(HTTPException) as raised:
        module._extract_entity(
            {
                "request_status": "SUCCESS",
                "ads": [
                    {
                        "sub_request_status": "ERROR",
                        "errors": [
                            {
                                "error": {
                                    "error_code": "E_CREATIVE_AD_TYPE",
                                    "error_message": (
                                        "Creative type WEB_VIEW requires REMOTE_WEBPAGE"
                                    ),
                                },
                            }
                        ],
                    }
                ],
            },
            "ads",
            "ad",
        )
    assert raised.value.detail == {
        "code": "snapchat_management_subrequest_failed",
        "message": "رفض Snapchat الكيان داخل العملية.",
        "provider_error_code": "E_CREATIVE_AD_TYPE",
        "provider_error_message": ("Creative type WEB_VIEW requires REMOTE_WEBPAGE"),
    }


@pytest.mark.asyncio
async def test_ad_preview_rejects_web_view_with_snap_ad_before_write(monkeypatch):
    db = DB()
    provider = Provider()
    provider.entities.update(
        {
            ("ad_squad", "squad-1"): {
                "id": "squad-1",
                "campaign_id": "campaign-1",
            },
            ("campaign", "campaign-1"): {
                "id": "campaign-1",
                "ad_account_id": "account-1",
            },
            ("creative", "creative-1"): {
                "id": "creative-1",
                "ad_account_id": "account-1",
                "type": "WEB_VIEW",
            },
        }
    )

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1"}

    monkeypatch.setattr(module, "_selected_account", selected)
    payload = module.SnapchatManagementProposalInput(
        action="ad.create",
        account_id="account-1",
        parent_id="squad-1",
        payload={
            "name": "Safe paused ad",
            "creative_id": "creative-1",
            "type": "SNAP_AD",
        },
        reason="اختبار توافق نوع الإعلان مع الإبداع",
        idempotency_key="web-view-snap-ad-mismatch",
    )
    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )
    assert raised.value.status_code == 422
    assert raised.value.detail == {
        "code": "snapchat_management_creative_ad_type_mismatch",
        "message": ("نوع الإبداع WEB_VIEW يتطلب نوع إعلان REMOTE_WEBPAGE في Snapchat."),
        "creative_type": "WEB_VIEW",
        "requested_ad_type": "SNAP_AD",
        "allowed_ad_types": ["REMOTE_WEBPAGE"],
    }
    assert db[module.PROPOSAL_COLLECTION].rows == []
    assert provider.executions == []


@pytest.mark.asyncio
async def test_ad_preview_accepts_web_view_with_remote_webpage(monkeypatch):
    db = DB()
    provider = Provider()
    provider.entities.update(
        {
            ("ad_squad", "squad-1"): {
                "id": "squad-1",
                "campaign_id": "campaign-1",
            },
            ("campaign", "campaign-1"): {
                "id": "campaign-1",
                "ad_account_id": "account-1",
            },
            ("creative", "creative-1"): {
                "id": "creative-1",
                "ad_account_id": "account-1",
                "type": "WEB_VIEW",
            },
        }
    )

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1"}

    monkeypatch.setattr(module, "_selected_account", selected)
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        module.SnapchatManagementProposalInput(
            action="ad.create",
            account_id="account-1",
            parent_id="squad-1",
            payload={
                "name": "Safe paused ad",
                "creative_id": "creative-1",
                "type": "REMOTE_WEBPAGE",
            },
            reason="اختبار نوع الإعلان الصحيح للإبداع",
            idempotency_key="web-view-remote-webpage-valid",
        ),
        provider=provider,
    )
    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    entity = stored["operation"]["body"]["ads"][0]
    assert preview["status"] == "previewed"
    assert entity["type"] == "REMOTE_WEBPAGE"
    assert entity["status"] == "PAUSED"
    assert provider.executions == []


def test_public_proposal_exposes_only_safe_failure_state():
    proposal = module._public_proposal(
        {
            "proposal_id": "proposal-1",
            "status": "failed",
            "failed_at": "2026-08-11T19:57:54+00:00",
            "failure": {
                "code": "snapchat_management_request_failed",
                "provider_error_message": "Creative type mismatch",
            },
            "provider_entity_id": "ad-1",
        }
    )
    assert proposal["failed_at"] == "2026-08-11T19:57:54+00:00"
    assert proposal["provider_entity_id"] == "ad-1"
    assert proposal["failure"] == {
        "code": "snapchat_management_request_failed",
        "provider_error_message": "Creative type mismatch",
    }


@pytest.mark.asyncio
async def test_execute_route_queues_exactly_one_background_attempt(monkeypatch):
    router = APIRouter()
    calls = []

    async def current_user():
        return {"id": "owner-1"}

    async def fake_execute(db, user_id, actor_id, proposal_id):
        calls.append((db, user_id, actor_id, proposal_id))

    monkeypatch.setattr(module, "execute_snapchat_management_proposal", fake_execute)
    db = DB()
    module.attach_snapchat_campaign_management_routes(
        router,
        db,
        current_user,
        lambda user: user,
    )
    route = next(
        item
        for item in router.routes
        if item.path.endswith("/management/proposals/{proposal_id}/execute")
    )
    background_tasks = BackgroundTasks()
    proposal_id = "51234567-0000-0000-0000-000000000000"
    db[module.PROPOSAL_COLLECTION].rows.append(
        {
            "proposal_id": proposal_id,
            "user_id": "owner-1",
            "status": "approved",
            "expires_at": (
                datetime.now(timezone.utc) + timedelta(minutes=10)
            ).isoformat(),
        }
    )
    response = await route.endpoint(
        proposal_id=proposal_id,
        background_tasks=background_tasks,
        user={"id": "owner-1"},
    )
    assert route.status_code == 202
    assert response == {
        "provider": module.SNAPCHAT_PROVIDER_ID,
        "proposal_id": proposal_id,
        "status": "executing",
    }
    assert calls == []
    assert len(background_tasks.tasks) == 1
    await background_tasks()
    assert calls == [(db, "owner-1", "owner-1", proposal_id)]


def test_structured_field_changes_preserve_raw_micro_and_exact_usd():
    changes = module._structured_field_changes(
        original={
            "daily_budget_micro": 100_250_000,
            "bid_micro": 25_000_000,
            "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
        },
        requested={
            "daily_budget_micro": 90_125_000,
            "bid_micro": 20_000_000,
            "bid_strategy": "TARGET_COST",
        },
        verified={
            "daily_budget_micro": 90_125_000,
            "bid_micro": 20_000_000,
            "bid_strategy": "TARGET_COST",
        },
        currency="USD",
        actor_id="owner-1",
        provider_entity_id="provider-squad",
        occurred_at="2026-08-28T12:30:00+00:00",
    )

    assert changes["fields"]["daily_budget_micro"] == {
        "before": 100_250_000,
        "after": 90_125_000,
        "before_micro": 100_250_000,
        "after_micro": 90_125_000,
        "before_usd": 100.25,
        "after_usd": 90.125,
        "currency": "USD",
    }
    assert changes["fields"]["bid_micro"]["before_usd"] == 25.0
    assert changes["fields"]["bid_micro"]["after_usd"] == 20.0
    assert changes["fields"]["bid_strategy"] == {
        "before": "LOWEST_COST_WITH_MAX_BID",
        "after": "TARGET_COST",
    }
    assert changes["actor_id"] == "owner-1"
    assert changes["provider_entity_id"] == "provider-squad"
    assert changes["provider_reread_verified"] is True


def test_settings_proof_preserves_freshness_reason_and_provider_timestamp():
    proof = module._safe_settings_proof(
        {
            "unified_entity_id": "unified-squad",
            "provider_entity_id": "provider-squad",
            "provider_parent_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "account_currency": "USD",
            "settings_synced_at": "2026-08-28T12:00:00+00:00",
            "provider_updated_at": "2026-08-28T11:59:30+00:00",
            "quality": {
                "settings_status": "settings_complete",
                "freshness_seconds": 120,
                "freshness_threshold_seconds": 1800,
                "reason": "complete",
                "provider_updated_at": "2026-08-28T11:59:30+00:00",
                "financial_controls_allowed": True,
                "financial_field_controls": {
                    "daily_budget": {"allowed": True, "reason": "available"},
                    "bid": {"allowed": True, "reason": "available"},
                },
            },
        }
    )

    assert proof["settings_synced_at"] == "2026-08-28T12:00:00+00:00"
    assert proof["last_synced_at"] == "2026-08-28T12:00:00+00:00"
    assert proof["freshness_seconds"] == 120
    assert proof["freshness_threshold_seconds"] == 1800
    assert proof["reason"] == "complete"
    assert proof["provider_updated_at"] == "2026-08-28T11:59:30+00:00"


@pytest.mark.asyncio
@pytest.mark.parametrize("native_currency, changed_currency", [("USD", None), ("SAR", None), ("SAR", "USD"), ("SAR", "rollback_USD")])
async def test_financial_preview_and_execute_use_only_verified_provider_ids(
    monkeypatch, native_currency, changed_currency,
):
    db = DB()
    provider = Provider()
    live_currency = [native_currency]
    async def read_account(account_id):
        assert account_id == "account-1"
        return {"id": account_id, "currency": live_currency[0]}
    provider.read_account = read_account
    provider.entities.update(
        {
            ("ad_squad", "provider-squad"): {
                "id": "provider-squad",
                "campaign_id": "provider-campaign",
                "status": "PAUSED",
                "daily_budget_micro": 100_000_000,
                "bid_micro": 20_000_000,
                "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
            },
            ("campaign", "provider-campaign"): {
                "id": "provider-campaign",
                "ad_account_id": "account-1",
                "status": "PAUSED",
            },
        }
    )

    async def selected(*args, **kwargs):
        return {
            "ad_account_id": "account-1",
            "display_name": "AMASI",
            "currency": native_currency,
            "connection_provenance": "api_connection",
            "connection_status": "connected",
        }

    settings_versions = []

    async def exact_settings(
        db,
        user_id,
        entity_type,
        unified_entity_id,
        provider_entity_id=None,
        parent_unified_id=None,
        *,
        now=None,
    ):
        assert entity_type == "ad_squad"
        assert unified_entity_id == "unified-squad"
        assert provider_entity_id in {None, "provider-squad"}
        assert parent_unified_id == "unified-campaign"
        settings_versions.append(len(settings_versions) + 1)
        timestamps = fresh_settings_timestamps()
        timestamps["provider_updated_at"] = (
            f"provider-settings-version-{settings_versions[-1]}"
        )
        return {
            "unified_entity_id": "unified-squad",
            "provider_entity_id": "provider-squad",
            "provider_parent_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": True, "reason": "available"},
            },
            **timestamps,
            "currency": native_currency,
            "connection_provenance": "api_connection",
            "connection_status": "connected",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
            "bid_micro": 20_000_000,
            "bid_usd": 20.0,
            "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
        }

    async def upsert(*args, **kwargs):
        return True

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", exact_settings)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")

    payload = module.SnapchatManagementProposalInput(
        action="ad_squad.update",
        account_id="account-1",
        target_id="unified-squad",
        parent_id="unified-campaign",
        provider_target_id="provider-squad",
        provider_parent_id="provider-campaign",
        payload={
            "daily_budget_micro": 50_000_000,
            "bid_micro": 15_000_000,
            "bid_strategy": "TARGET_COST",
        },
        reason="اختبار معرف المزود وسجل القيم المالية",
        idempotency_key="provider-id-financial-audit",
    )
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        payload,
        provider=provider,
    )

    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    assert preview["unified_entity_id"] == "unified-squad"
    assert preview["provider_target_id"] == "provider-squad"
    assert preview["provider_parent_id"] == "provider-campaign"
    assert stored["operation"]["path"] == (
        "/campaigns/provider-campaign/adsquads/provider-squad"
    )
    assert ("ad_squad", "unified-squad") not in provider.reads
    assert ("campaign", "unified-campaign") not in provider.reads
    assert provider.executions == []
    assert preview["field_changes"]["daily_budget_micro"]["before_micro"] == 100_000_000
    assert preview["field_changes"]["daily_budget_micro"]["after_usd"] == (50.0 if native_currency == "USD" else None)
    assert preview["field_changes"]["bid_micro"]["before_usd"] == (20.0 if native_currency == "USD" else None)
    assert preview["field_changes"]["bid_micro"]["after_usd"] == (15.0 if native_currency == "USD" else None)
    assert preview["field_changes"]["bid_strategy"] == {
        "before": "LOWEST_COST_WITH_MAX_BID",
        "after": "TARGET_COST",
    }

    approved = await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )
    assert approved["status"] == "approved"

    if changed_currency == "USD":
        live_currency[0] = changed_currency
        with pytest.raises(HTTPException) as raised:
            await module.execute_snapchat_management_proposal(
                db, "owner-1", "owner-1", preview["proposal_id"], provider=provider)
        assert raised.value.detail["code"] == "snapchat_management_native_currency_unverified"
        assert provider.executions == []
        return
    if native_currency == "SAR":
        assert stored["native_currency_proof"]["currency"] == "SAR"
        assert preview["field_changes"]["daily_budget_micro"]["after_native"] == 50
        assert preview["field_changes"]["daily_budget_micro"]["after_usd"] is None
        assert datetime.fromisoformat(stored["native_currency_proof"]["observed_at"]).tzinfo is not None
    completed = await module.execute_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        provider=provider,
    )
    assert completed["status"] == "completed"
    if changed_currency == "rollback_USD":
        live_currency[0] = "USD"
        writes_before = len(provider.executions)
        with pytest.raises(HTTPException) as raised:
            await module.rollback_snapchat_management_proposal(
                db, "owner-1", "owner-1", preview["proposal_id"],
                module.SnapchatManagementRollbackInput(
                    confirmation_phrase=completed["confirmation_phrase"], reason="currency mismatch regression"),
                provider=provider)
        assert raised.value.detail["code"] == "snapchat_management_native_currency_unverified"
        assert len(provider.executions) == writes_before
        return
    assert completed["provider_entity_id"] == "provider-squad"
    assert settings_versions == [1, 2, 3]
    assert completed["settings_proof"]["provider_updated_at"] == (
        "provider-settings-version-1"
    )
    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    assert stored["execution_settings_proof"]["provider_updated_at"] == (
        "provider-settings-version-3"
    )
    assert provider.executions[0]["path"] == (
        "/campaigns/provider-campaign/adsquads/provider-squad"
    )
    assert "unified-squad" not in str(provider.executions[0])
    assert completed["field_change_metadata"]["provider_reread_verified"] is True
    assert completed["field_changes"]["daily_budget_micro"]["after_micro"] == 50_000_000
    assert completed["field_changes"]["bid_micro"]["after_usd"] == (15.0 if native_currency == "USD" else None)
    assert completed["field_changes"]["bid_strategy"] == {
        "before": "LOWEST_COST_WITH_MAX_BID",
        "after": "TARGET_COST",
    }
    assert completed["field_change_metadata"]["actor_id"] == "owner-1"
    assert completed["field_change_metadata"]["occurred_at"]
    assert completed["field_change_metadata"]["provider_entity_id"] == "provider-squad"
    assert completed["verification"]["field_changes_verified"] is True
    assert (
        completed["verification"]["provider_snapshot"]["daily_budget_micro"]
        == 50_000_000
    )
    assert completed["verification"]["provider_snapshot"]["bid_micro"] == 15_000_000
    assert (
        completed["verification"]["provider_snapshot"]["bid_strategy"] == "TARGET_COST"
    )


@pytest.mark.asyncio
async def test_stale_settings_block_financial_preview_before_provider_read_or_write(
    monkeypatch,
):
    db = DB()
    provider = Provider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def stale_settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_stale",
            "financial_controls_allowed": False,
            "settings_synced_at": "2026-08-28T11:29:59+00:00",
            "provider_updated_at": "2026-08-28T11:29:30+00:00",
            "freshness_seconds": 1801,
            "freshness_threshold_seconds": 1800,
            "reason": "settings_older_than_freshness_threshold",
            "currency": "USD",
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", stale_settings)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="unified-campaign",
        provider_target_id="provider-campaign",
        payload={"daily_budget_micro": 90_000_000},
        reason="اختبار الإغلاق عند تقادم الإعدادات",
        idempotency_key="stale-preview-blocked",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.detail == {
        "code": "snapchat_management_financial_settings_unavailable",
        "message": "غير متاح — فشل جلب الإعدادات",
        "settings_status": "settings_stale",
        "financial_controls_allowed": False,
        "settings_synced_at": "2026-08-28T11:29:59+00:00",
        "provider_updated_at": "2026-08-28T11:29:30+00:00",
        "freshness_seconds": 1801,
        "freshness_threshold_seconds": 1800,
        "reason": "settings_older_than_freshness_threshold",
    }
    assert provider.reads == []
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


@pytest.mark.asyncio
async def test_execution_rechecks_settings_freshness_before_provider_write(
    monkeypatch,
):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "provider-campaign")] = {
        "id": "provider-campaign",
        "ad_account_id": "account-1",
        "status": "PAUSED",
        "daily_budget_micro": 100_000_000,
    }
    gate = {"fresh": True}

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": (
                "settings_complete" if gate["fresh"] else "settings_stale"
            ),
            "financial_controls_allowed": gate["fresh"],
            "financial_field_controls": {
                "daily_budget": {
                    "allowed": gate["fresh"],
                    "reason": "available" if gate["fresh"] else "settings_stale",
                },
                "bid": {
                    "allowed": gate["fresh"],
                    "reason": "available" if gate["fresh"] else "settings_stale",
                },
            },
            "currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", settings)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="unified-campaign",
            provider_target_id="provider-campaign",
            payload={"daily_budget_micro": 90_000_000},
            reason="اختبار إعادة بوابة الإعدادات قبل التنفيذ",
            idempotency_key="stale-execute-blocked",
        ),
        provider=provider,
    )
    await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )
    provider.reads.clear()
    gate["fresh"] = False

    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            preview["proposal_id"],
            provider=provider,
        )

    assert raised.value.detail["code"] == (
        "snapchat_management_financial_settings_unavailable"
    )
    assert provider.reads == []
    assert provider.executions == []


@pytest.mark.asyncio
async def test_settings_freshness_crossing_1800_at_write_fence_blocks_provider(
    monkeypatch,
):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "provider-campaign")] = {
        "id": "provider-campaign",
        "ad_account_id": "account-1",
        "status": "PAUSED",
        "daily_budget_micro": 100_000_000,
    }
    base = datetime.now(timezone.utc).replace(microsecond=0)
    synced_at = base - timedelta(seconds=1799)

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": "not_applicable"},
            },
            "settings_synced_at": synced_at.isoformat(),
            "provider_updated_at": (synced_at - timedelta(seconds=10)).isoformat(),
            "freshness_seconds": 1799,
            "freshness_threshold_seconds": 1800,
            "reason": "provider_snapshot_fresh",
            "account_currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", settings)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="unified-campaign",
            provider_target_id="provider-campaign",
            payload={"daily_budget_micro": 90_000_000},
            reason="اختبار عبور حد صلاحية الإعدادات عند الكتابة",
            idempotency_key="freshness-crosses-write-fence",
        ),
        provider=provider,
    )
    await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )

    clock = {"now": base}
    monkeypatch.setattr(module, "_utcnow", lambda: clock["now"])
    proposals = db[module.PROPOSAL_COLLECTION]
    original_update_one = proposals.update_one

    async def advance_during_write_claim(query, update, upsert=False):
        result = await original_update_one(query, update, upsert=upsert)
        if (update.get("$set") or {}).get("provider_write_state") == "attempting":
            clock["now"] = base + timedelta(seconds=2)
        return result

    proposals.update_one = advance_during_write_claim

    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            preview["proposal_id"],
            provider=provider,
        )

    assert raised.value.detail == {
        "code": "snapchat_management_financial_settings_unavailable",
        "message": "غير متاح — فشل جلب الإعدادات",
        "settings_status": "settings_stale",
        "financial_controls_allowed": False,
        "settings_synced_at": synced_at.isoformat(),
        "provider_updated_at": (synced_at - timedelta(seconds=10)).isoformat(),
        "freshness_seconds": 1801,
        "freshness_threshold_seconds": 1800,
        "reason": "settings_older_than_freshness_threshold",
    }
    assert provider.executions == []
    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    assert stored["status"] == "approved"
    assert stored["provider_write_state"] == "not_attempted"
    assert stored["provider_write_reached"] is False
    assert stored["provider_write_uncertain"] is False


@pytest.mark.asyncio
async def test_entity_settings_get_is_database_only_and_never_writes_provider(
    monkeypatch,
):
    db = DB()
    router = APIRouter()
    provider = Provider()
    settings_read_calls = 0

    async def current_user():
        return {"id": "owner-1"}

    def require_owner(user):
        return user

    async def list_settings(
        db,
        user_id,
        entity_type=None,
        unified_entity_id=None,
        parent_unified_id=None,
        *,
        now=None,
        limit=500,
    ):
        nonlocal settings_read_calls
        settings_read_calls += 1
        return {
            "provider": module.SNAPCHAT_PROVIDER_ID,
            "provider_write_calls": 0,
            "items": [
                {
                    "entity_type": entity_type,
                    "unified_entity_id": unified_entity_id,
                    "provider_entity_id": "provider-campaign",
                    "mapping_status": "verified",
                    "mapping_verified": True,
                    "quality": {
                        "settings_status": "complete",
                        "financial_controls_allowed": True,
                    },
                }
            ],
        }

    monkeypatch.setattr(
        settings_module, "list_financial_management_settings", list_settings
    )
    module.attach_snapchat_campaign_management_routes(
        router, db, current_user, require_owner
    )
    endpoint = next(
        route.endpoint
        for route in router.routes
        if route.path == f"/{module.SNAPCHAT_PROVIDER_ID}/management/entity-settings"
        and "GET" in route.methods
    )
    result = await endpoint(
        entity_type="campaign",
        unified_entity_id="unified-campaign",
        limit=500,
        user={"id": "owner-1"},
    )

    assert settings_read_calls == 1
    assert result["items"][0]["provider_entity_id"] == "provider-campaign"
    assert len(provider.executions) == 0
    assert len(provider.reads) == 0


@pytest.mark.asyncio
async def test_bid_only_gate_uses_bid_control_not_daily_budget_global_gate(
    monkeypatch,
):
    async def bid_only_settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-squad",
            "provider_entity_id": "provider-squad",
            "provider_parent_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            # Daily budget is unavailable, so the aggregate/global flag is
            # false. A bid-only change remains safe when its own proof is fresh.
            "financial_controls_allowed": False,
            "financial_field_controls": {
                "daily_budget": {
                    "allowed": False,
                    "reason": "provider_field_missing",
                },
                "bid": {"allowed": True, "reason": "available"},
            },
            "account_currency": "USD",
            "bid_micro": 20_000_000,
            "bid_usd": 20.0,
            "bid_strategy": "TARGET_COST",
        }

    monkeypatch.setattr(
        module, "resolve_financial_management_settings", bid_only_settings
    )
    payload = module.SnapchatManagementProposalInput(
        action="ad_squad.update",
        account_id="account-1",
        target_id="unified-squad",
        parent_id="unified-campaign",
        provider_target_id="provider-squad",
        provider_parent_id="provider-campaign",
        payload={"bid_micro": 18_000_000},
        reason="اختبار بوابة الحقل المالي المتغير فقط",
        idempotency_key="bid-only-field-gate",
    )

    proof = await module._resolve_management_settings_proof(
        DB(),
        "owner-1",
        payload,
        require_financial=True,
    )

    assert proof["financial_controls_allowed"] is False
    assert proof["financial_field_controls"]["bid"]["allowed"] is True


def test_public_field_changes_are_directly_enumerable_with_separate_metadata():
    public = module._public_proposal(
        {
            "proposal_id": "proposal-field-contract",
            "status": "completed",
            "field_changes": {
                "fields": {
                    "daily_budget_micro": {
                        "before": 100_000_000,
                        "after": 90_000_000,
                    },
                    "bid_strategy": {
                        "before": "LOWEST_COST_WITH_MAX_BID",
                        "after": "TARGET_COST",
                    },
                },
                "actor_id": "owner-1",
                "occurred_at": "2026-08-28T12:30:00+00:00",
                "provider_entity_id": "provider-squad",
                "provider_reread_verified": True,
            },
        }
    )

    assert set(public["field_changes"]) == {
        "daily_budget_micro",
        "bid_strategy",
    }
    assert public["field_change_metadata"] == {
        "actor_id": "owner-1",
        "occurred_at": "2026-08-28T12:30:00+00:00",
        "provider_entity_id": "provider-squad",
        "provider_reread_verified": True,
    }
    assert public["change_audit"]["fields"] == public["field_changes"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("settings_status", "bid_reason"),
    [
        ("settings_stale", "settings_stale"),
        ("settings_complete", "provider_field_missing"),
    ],
)
async def test_bid_only_stale_or_missing_proof_blocks_before_provider_io(
    monkeypatch,
    settings_status,
    bid_reason,
):
    db = DB()
    provider = Provider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def unavailable_bid(*args, **kwargs):
        return {
            "unified_entity_id": "unified-squad",
            "provider_entity_id": "provider-squad",
            "provider_parent_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": settings_status,
            "financial_controls_allowed": False,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": bid_reason},
            },
            "account_currency": "USD",
            "bid_micro": None,
            "bid_usd": None,
            "bid_strategy": "TARGET_COST",
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(
        module, "resolve_financial_management_settings", unavailable_bid
    )
    payload = module.SnapchatManagementProposalInput(
        action="ad_squad.update",
        account_id="account-1",
        target_id="unified-squad",
        parent_id="unified-campaign",
        provider_target_id="provider-squad",
        provider_parent_id="provider-campaign",
        payload={"bid_micro": 18_000_000},
        reason="اختبار منع المزايدة دون إثبات حديث",
        idempotency_key=f"bid-proof-{settings_status}-{bid_reason}",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.detail["code"] == (
        "snapchat_management_financial_settings_unavailable"
    )
    assert provider.reads == []
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


@pytest.mark.asyncio
async def test_provider_account_binding_mismatch_blocks_before_provider_io(
    monkeypatch,
):
    db = DB()
    provider = Provider()

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def wrong_account(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "provider_parent_id": None,
            "ad_account_id": "another-account",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": "not_applicable"},
            },
            **fresh_settings_timestamps(),
            "account_currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", wrong_account)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="unified-campaign",
        provider_target_id="provider-campaign",
        payload={"daily_budget_micro": 90_000_000},
        reason="اختبار ربط الحساب والكيان الأصلي",
        idempotency_key="provider-account-binding",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.detail == {
        "code": "snapchat_management_provider_account_mapping_unverified",
        "message": (
            "تعذر إثبات ارتباط الكيان بحساب Snapchat المختار؛ "
            "لم تُنشأ معاينة ولم يصل أي تعديل إلى المزود."
        ),
        "requested_account_id": "account-1",
        "provider_account_id": "another-account",
        "unified_entity_id": "unified-campaign",
        "provider_entity_id": "provider-campaign",
    }
    assert provider.reads == []
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("provider_budget", "missing_provider_fields", "mismatched_fields"),
    [
        (None, ["daily_budget_micro"], []),
        (110_000_000, [], ["daily_budget_micro"]),
    ],
)
async def test_provider_financial_read_must_match_cached_proof_before_insert(
    monkeypatch,
    provider_budget,
    missing_provider_fields,
    mismatched_fields,
):
    db = DB()
    provider = Provider()
    provider.entities[("campaign", "provider-campaign")] = {
        "id": "provider-campaign",
        "ad_account_id": "account-1",
        "status": "PAUSED",
        **(
            {"daily_budget_micro": provider_budget}
            if provider_budget is not None
            else {}
        ),
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": "not_applicable"},
            },
            "account_currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", settings)
    payload = module.SnapchatManagementProposalInput(
        action="campaign.update",
        account_id="account-1",
        target_id="unified-campaign",
        provider_target_id="provider-campaign",
        payload={"daily_budget_micro": 90_000_000},
        reason="اختبار مطابقة قراءة Snapchat مع إثبات الإعدادات",
        idempotency_key=f"provider-proof-mismatch-{provider_budget}",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail == {
        "code": "snapchat_management_financial_settings_provider_mismatch",
        "message": (
            "تختلف قراءة Snapchat الحالية عن إثبات الإعدادات؛ "
            "لم تُنشأ معاينة ولم يصل أي تعديل إلى المزود."
        ),
        "provider_entity_id": "provider-campaign",
        "missing_provider_fields": missing_provider_fields,
        "missing_settings_proof_fields": [],
        "mismatched_fields": mismatched_fields,
    }
    assert provider.reads == [("campaign", "provider-campaign")]
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("action", "field", "parent_id"),
    [
        ("campaign.update", "lifetime_spend_cap_micro", None),
        ("ad_squad.update", "lifetime_budget_micro", "unified-campaign"),
    ],
)
async def test_unproven_lifetime_financial_updates_are_denied_before_provider_io(
    action,
    field,
    parent_id,
):
    db = DB()
    provider = Provider()
    payload = module.SnapchatManagementProposalInput(
        action=action,
        account_id="account-1",
        target_id="unified-target",
        parent_id=parent_id,
        payload={field: 500_000_000},
        reason="اختبار منع الحقل المالي غير المشمول بإثبات الإعدادات",
        idempotency_key=f"unproven-{field}",
    )

    with pytest.raises(HTTPException) as raised:
        await module.create_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            payload,
            provider=provider,
        )

    assert raised.value.status_code == 409
    assert raised.value.detail["code"] == "snapchat_management_financial_field_unproven"
    assert raised.value.detail["unsupported_fields"] == [field]
    assert provider.reads == []
    assert provider.executions == []
    assert db[module.PROPOSAL_COLLECTION].rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "mismatch_phase", ["response", "readback", "reconciliation_readback"]
)
async def test_update_execute_rejects_wrong_provider_identity_and_retains_fence(
    monkeypatch,
    mismatch_phase,
):
    class WrongIdentityProvider(Provider):
        def __init__(self):
            super().__init__()
            self.after_write = False
            self.post_write_reads = 0

        async def execute(self, operation):
            if mismatch_phase == "response":
                result = await super().execute(operation)
                result["id"] = "wrong-campaign"
                return result
            if mismatch_phase == "reconciliation_readback":
                self.executions.append(deepcopy(operation))
                self.after_write = True
                return {
                    "id": "provider-campaign",
                    "ad_account_id": "account-1",
                    "status": "PAUSED",
                    "daily_budget_micro": 90_000_000,
                }
            result = await super().execute(operation)
            self.after_write = True
            return result

        async def read_entity(self, entity_type, entity_id):
            if mismatch_phase == "reconciliation_readback" and self.after_write:
                self.post_write_reads += 1
                if self.post_write_reads >= 2:
                    self.reads.append((entity_type, entity_id))
                    return {
                        "id": "wrong-campaign",
                        "ad_account_id": "account-1",
                        "status": "PAUSED",
                        "daily_budget_micro": 100_000_000,
                    }
            if mismatch_phase == "readback" and self.after_write:
                self.reads.append((entity_type, entity_id))
                return {
                    "id": "wrong-campaign",
                    "ad_account_id": "account-1",
                    "status": "PAUSED",
                    "daily_budget_micro": 90_000_000,
                }
            return await super().read_entity(entity_type, entity_id)

    db = DB()
    provider = WrongIdentityProvider()
    provider.entities[("campaign", "provider-campaign")] = {
        "id": "provider-campaign",
        "ad_account_id": "account-1",
        "status": "PAUSED",
        "daily_budget_micro": 100_000_000,
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": "not_applicable"},
            },
            **fresh_settings_timestamps(),
            "account_currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", settings)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="unified-campaign",
            provider_target_id="provider-campaign",
            payload={"daily_budget_micro": 90_000_000},
            reason="اختبار رفض هوية مزود خاطئة بعد الكتابة",
            idempotency_key=f"provider-identity-{mismatch_phase}",
        ),
        provider=provider,
    )
    await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )

    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            preview["proposal_id"],
            provider=provider,
        )

    if mismatch_phase == "reconciliation_readback":
        assert raised.value.detail["code"] == "snapchat_management_verification_failed"
    else:
        assert raised.value.detail["code"] == (
            "snapchat_management_provider_identity_mismatch"
        )
        assert raised.value.detail["expected_provider_entity_id"] == "provider-campaign"
        assert raised.value.detail["actual_provider_entity_id"] == "wrong-campaign"
    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    assert stored["status"] == "failed"
    assert stored["provider_entity_id"] == "provider-campaign"
    assert stored["provider_write_state"] == "unknown_needs_reconciliation"
    assert stored["provider_write_uncertain"] is True
    if mismatch_phase == "reconciliation_readback":
        assert stored["failure"]["provider_reread_identity_mismatch"] == {
            "code": "snapchat_management_provider_identity_mismatch",
            "phase": "provider_write_reconciliation_readback",
            "expected_provider_entity_id": "provider-campaign",
            "actual_provider_entity_id": "wrong-campaign",
        }
    assert len(provider.executions) == 1
    active_leases = [
        row
        for row in db[module.ENTITY_LEASE_COLLECTION].rows
        if row.get("proposal_id") == preview["proposal_id"]
        and row.get("active") is True
    ]
    assert len(active_leases) == 1


@pytest.mark.asyncio
async def test_failed_post_write_reread_exposes_snapshot_mismatches_and_audit(
    monkeypatch,
):
    class MismatchingProvider(Provider):
        async def execute(self, operation):
            result = await super().execute(operation)
            entity_id = str(operation.get("target_id") or "")
            self.entities[(operation["entity_type"], entity_id)][
                "daily_budget_micro"
            ] = 89_000_000
            return deepcopy(self.entities[(operation["entity_type"], entity_id)])

    db = DB()
    provider = MismatchingProvider()
    provider.entities[("campaign", "provider-campaign")] = {
        "id": "provider-campaign",
        "ad_account_id": "account-1",
        "status": "PAUSED",
        "daily_budget_micro": 100_000_000,
    }

    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "currency": "USD"}

    async def settings(*args, **kwargs):
        return {
            "unified_entity_id": "unified-campaign",
            "provider_entity_id": "provider-campaign",
            "ad_account_id": "account-1",
            "mapping_status": "verified",
            "mapping_verified": True,
            "settings_status": "settings_complete",
            "financial_controls_allowed": True,
            "financial_field_controls": {
                "daily_budget": {"allowed": True, "reason": "available"},
                "bid": {"allowed": False, "reason": "not_applicable"},
            },
            **fresh_settings_timestamps(),
            "account_currency": "USD",
            "daily_budget_micro": 100_000_000,
            "daily_budget_usd": 100.0,
        }

    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "resolve_financial_management_settings", settings)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        module.SnapchatManagementProposalInput(
            action="campaign.update",
            account_id="account-1",
            target_id="unified-campaign",
            provider_target_id="provider-campaign",
            payload={"daily_budget_micro": 90_000_000},
            reason="اختبار سجل فشل إعادة القراءة بعد الكتابة",
            idempotency_key="failed-post-write-reread-audit",
        ),
        provider=provider,
    )
    await module.approve_snapchat_management_proposal(
        db,
        "owner-1",
        "owner-1",
        preview["proposal_id"],
        module.SnapchatManagementApprovalInput(
            confirm_token=preview["confirm_token"],
            expected_revision=preview["revision"],
        ),
    )

    with pytest.raises(HTTPException) as raised:
        await module.execute_snapchat_management_proposal(
            db,
            "owner-1",
            "owner-1",
            preview["proposal_id"],
            provider=provider,
        )
    assert raised.value.detail["code"] == "snapchat_management_verification_failed"

    stored = db[module.PROPOSAL_COLLECTION].rows[0]
    public = module._public_proposal(stored)
    assert public["status"] == "failed"
    assert public["verification"]["verified"] is False
    assert (
        public["verification"]["provider_snapshot"]["daily_budget_micro"] == 89_000_000
    )
    assert public["verification"]["mismatched_fields"] == ["daily_budget_micro"]
    assert public["reconciliation"]["verified"] is False
    assert (
        public["reconciliation"]["provider_reread_snapshot"]["daily_budget_micro"]
        == 89_000_000
    )
    assert public["provider_reread"]["verified"] is False
    assert public["provider_reread"]["mismatched_fields"] == ["daily_budget_micro"]
    assert public["field_change_metadata"]["provider_reread_verified"] is False
    assert public["field_change_metadata"]["mismatched_fields"] == [
        "daily_budget_micro"
    ]
    assert public["field_changes"]["daily_budget_micro"]["before_micro"] == 100_000_000
    assert public["field_changes"]["daily_budget_micro"]["after_micro"] == 89_000_000

    failed_audit = next(
        row
        for row in db[module.AUDIT_COLLECTION].rows
        if row["event"] == "execution_failed"
    )
    assert failed_audit["detail"]["provider_reread"]["verified"] is False
    assert (
        failed_audit["detail"]["provider_reread"]["snapshot"]["daily_budget_micro"]
        == 89_000_000
    )
    assert failed_audit["detail"]["reconciliation"]["mismatched_fields"] == [
        "daily_budget_micro"
    ]


def test_missing_provider_reread_never_fabricates_requested_after_values():
    changes = module._structured_field_changes(
        original={"daily_budget_micro": 100_000_000},
        requested={"daily_budget_micro": 90_000_000},
        verified=None,
        provider_reread_verified=False,
        currency="USD",
        actor_id="owner-1",
        provider_entity_id="provider-campaign",
    )

    assert changes["provider_reread_verified"] is False
    assert changes["fields"]["daily_budget_micro"] == {
        "before": 100_000_000,
        "after": None,
        "before_micro": 100_000_000,
        "after_micro": None,
        "before_usd": 100.0,
        "after_usd": None,
        "currency": "USD",
    }


def test_legacy_partial_reread_keeps_unobserved_after_values_unavailable():
    public = module._public_proposal(
        {
            "proposal_id": "legacy-partial-reread",
            "status": "failed",
            "action": "ad_squad.update",
            "target_id": "unified-squad",
            "provider_target_id": "provider-squad",
            "actor_id": "owner-1",
            "executed_by": "owner-1",
            "created_at": "2026-08-27T10:00:00+00:00",
            "executed_at": "2026-08-27T10:02:00+00:00",
            "settings_proof": {"currency": "USD"},
            "operation": {
                "changes": {
                    "daily_budget_micro": 90_000_000,
                    "bid_micro": 15_000_000,
                }
            },
            "original_snapshot": {
                "daily_budget_micro": 100_000_000,
                "bid_micro": 20_000_000,
            },
            "verification": {
                "verified": False,
                "provider_snapshot": {"daily_budget_micro": 89_000_000},
                "mismatched_fields": ["daily_budget_micro", "bid_micro"],
            },
        }
    )

    assert public["field_change_metadata"]["provider_reread_verified"] is False
    assert public["field_changes"]["daily_budget_micro"]["after_micro"] == 89_000_000
    assert public["field_changes"]["daily_budget_micro"]["after_usd"] == 89.0
    assert public["field_changes"]["bid_micro"]["after"] is None
    assert public["field_changes"]["bid_micro"]["after_micro"] is None
    assert public["field_changes"]["bid_micro"]["after_usd"] is None


def test_legacy_financial_history_is_derived_without_migration_or_currency_guess():
    row = {
        "proposal_id": "legacy-yesterday",
        "status": "completed",
        "action": "ad_squad.update",
        "target_id": "unified-squad",
        "provider_target_id": "provider-squad",
        "actor_id": "owner-1",
        "executed_by": "owner-1",
        "created_at": "2026-08-27T10:00:00+00:00",
        "executed_at": "2026-08-27T10:02:00+00:00",
        "settings_proof": {"currency": "USD"},
        "operation": {
            "changes": {
                "daily_budget_micro": 90_000_000,
                "bid_micro": 15_000_000,
                "bid_strategy": "TARGET_COST",
            }
        },
        "original_snapshot": {
            "daily_budget_micro": 100_000_000,
            "bid_micro": 20_000_000,
            "bid_strategy": "LOWEST_COST_WITH_MAX_BID",
        },
        "verification": {
            "verified": True,
            "verified_at": "2026-08-27T10:02:00+00:00",
            "provider_snapshot": {
                "daily_budget_micro": 90_000_000,
                "bid_micro": 15_000_000,
                "bid_strategy": "TARGET_COST",
            },
        },
    }

    public = module._public_proposal(row)

    assert public["field_changes"]["daily_budget_micro"] == {
        "before": 100_000_000,
        "after": 90_000_000,
        "before_micro": 100_000_000,
        "after_micro": 90_000_000,
        "before_usd": 100.0,
        "after_usd": 90.0,
        "currency": "USD",
    }
    assert public["field_changes"]["bid_micro"]["before_usd"] == 20.0
    assert public["field_changes"]["bid_micro"]["after_usd"] == 15.0
    assert public["field_changes"]["bid_strategy"] == {
        "before": "LOWEST_COST_WITH_MAX_BID",
        "after": "TARGET_COST",
    }
    assert public["field_change_metadata"]["provider_reread_verified"] is True
    assert "original_snapshot" not in public
    assert module.PROPOSAL_LIST_PROJECTION["original_snapshot.daily_budget_micro"] == 1
    assert "original_snapshot" not in module.PROPOSAL_LIST_PROJECTION
    assert module.PROPOSAL_LIST_PROJECTION["operation.changes"] == 1
    assert "operation.body" not in module.PROPOSAL_LIST_PROJECTION

    row["settings_proof"] = {}
    without_currency_proof = module._public_proposal(row)
    assert (
        without_currency_proof["field_changes"]["daily_budget_micro"]["before_usd"]
        is None
    )
    assert (
        without_currency_proof["field_changes"]["daily_budget_micro"]["after_usd"]
        is None
    )
    assert (
        without_currency_proof["field_changes"]["daily_budget_micro"]["currency"]
        is None
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("raw,provenance", [
    ({"id": "wrong-account", "currency": "SAR"}, "api_connection"),
    ({"id": "account-1", "currency": "USD"}, "api_connection"),
    ({"id": "account-1"}, "api_connection"),
    ({"id": "account-1", "currency": "ZZZ"}, "api_connection"),
    ({"id": "account-1", "currency": "SAR"}, None),
])
async def test_sar_missing_or_mismatched_native_account_proof_blocks_write(raw, provenance):
    provider = Provider()
    async def read_account(account_id):
        return raw
    provider.read_account = read_account
    account = {"ad_account_id": "account-1", "currency": "SAR",
               "connection_status": "connected", "connection_provenance": provenance}
    with pytest.raises(HTTPException) as raised:
        await module._verify_native_currency(provider, account, "account-1")
    assert raised.value.detail["code"] == "snapchat_management_native_currency_unverified"
    assert provider.executions == []


@pytest.mark.asyncio
async def test_native_account_reader_uses_exact_get_and_rejects_ambiguous_wrappers(monkeypatch):
    provider = module.SnapchatManagementProvider(DB(), "owner-1")
    calls = []
    response = {"adaccounts": [{"adaccount": {"id": "account-1", "currency": "SAR"}}]}
    async def request(method, path):
        calls.append((method, path))
        return response
    monkeypatch.setattr(provider, "_request", request)
    assert await provider.read_account("account-1") == {"id": "account-1", "currency": "SAR"}
    assert calls == [("GET", "/adaccounts/account-1")]
    response["adaccounts"].append(response["adaccounts"][0])
    assert await provider.read_account("account-1") == {}


def creative_update(**updates):
    values = dict(action="creative.update", account_id="account-1", target_id="creative-1",
        payload={"headline": "هدية الشتاء"}, reason="تحسين عنوان المحتوى المشترك",
        idempotency_key="creative-update-regression", creative_shared_impact_acknowledged=True)
    values.update(updates)
    return module.SnapchatManagementProposalInput(**values)


def test_creative_update_acknowledgment_fixed_patch_and_fingerprint():
    with pytest.raises(ValidationError):
        creative_update(creative_shared_impact_acknowledged=False)
    operation = module.build_snapchat_operation(creative_update())
    assert operation["path"] == "/adaccounts/account-1/creatives/creative-1"
    assert operation["body"] == [{"op": "replace", "path": "/headline", "value": "هدية الشتاء"}]
    assert operation["activates_delivery"] is False
    assert module.snapchat_management_request_fingerprint(creative_update()) != module.snapchat_management_request_fingerprint(creative_update(payload={"headline": "هدية أخرى"}))


@pytest.mark.parametrize("changes", [{"status": "ACTIVE"}, {"creative_id": "other"}, {"top_snap_media_id": "media-2"}, {"headline": "x" * 35}, {"shareable": "true"}])
def test_creative_update_rejects_unsupported_controls(changes):
    with pytest.raises(ValueError):
        module.build_snapchat_operation(creative_update(payload=changes))


class CreativeUpdateProvider(Provider):
    def __init__(self):
        super().__init__()
        self.entities[("creative", "creative-1")] = {"id": "creative-1", "ad_account_id": "account-1", "headline": "عنوان سابق", "type": "WEB_VIEW"}
        self.ads = [{"id": "ad-2", "creative_id": "creative-1"}, {"id": "ad-1", "creative_id": "creative-1"}]

    async def execute(self, operation):
        result = await super().execute(operation)
        if getattr(self, "timeout_once", False):
            self.timeout_once = False
            raise HTTPException(status_code=502, detail={"code": "snapchat_management_network_error"})
        return result

    async def _list_complete(self, path, **kwargs):
        assert path == "/adaccounts/account-1/ads"
        return deepcopy(self.ads)


@pytest.mark.asyncio
@pytest.mark.parametrize("timeout_once", [False, True])
async def test_creative_update_preview_execute_retry_and_rollback(monkeypatch, timeout_once):
    db, provider = DB(), CreativeUpdateProvider()
    provider.timeout_once = timeout_once
    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "display_name": "AMASI"}
    async def upsert(*args, **kwargs):
        return True
    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(db, "owner-1", "owner-1", creative_update(), provider=provider)
    assert preview["creative_shared_impact"]["ad_ids"] == ["ad-1", "ad-2"]
    await module.approve_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], module.SnapchatManagementApprovalInput(confirm_token=preview["confirm_token"], expected_revision=preview["revision"]))
    completed = await module.execute_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], provider=provider)
    assert completed["status"] == "completed"
    assert completed["verification"]["provider_snapshot"]["headline"] == "هدية الشتاء"
    await module.execute_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], provider=provider)
    assert len(provider.executions) == 1
    result = await module.rollback_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], module.SnapchatManagementRollbackInput(confirmation_phrase=completed["confirmation_phrase"], reason="إعادة المحتوى السابق للاختبار"), provider=provider)
    assert result["status"] == "rolled_back"
    assert provider.entities[("creative", "creative-1")]["headline"] == "عنوان سابق"
    assert len(provider.executions) == 2
    expected_event = "execution_reconciled_applied" if timeout_once else "executed_and_verified"
    assert any(row["event"] == expected_event for row in db[module.AUDIT_COLLECTION].rows)


@pytest.mark.asyncio
async def test_creative_update_rechecks_shared_scope_and_account():
    provider = CreativeUpdateProvider()
    impact = await module._creative_update_impact(provider, "account-1", "creative-1")
    row = {"account_id": "account-1", "target_id": "creative-1", "creative_shared_impact": impact, "creative_shared_impact_acknowledged": True}
    provider.ads.append({"id": "new-ad", "creative_id": "creative-1"})
    with pytest.raises(HTTPException) as error:
        await module._assert_creative_update_impact(provider, row)
    assert error.value.detail["code"] == "snapchat_creative_shared_impact_changed"
    with pytest.raises(HTTPException) as error:
        await module._creative_update_impact(provider, "different-account", "creative-1")
    assert error.value.detail["code"] == "snapchat_management_target_account_mismatch"
    assert provider.executions == []


def test_creative_update_stored_fingerprint_rejects_tampering():
    operation = module.build_snapchat_operation(creative_update())
    row = {"action": "creative.update", "account_id": "account-1", "target_id": "creative-1", "creative_shared_impact_acknowledged": True, "intent_fingerprint": module.snapchat_management_intent_fingerprint(operation)}
    module._assert_stored_operation_integrity(row, operation)
    operation["changes"]["headline"] = "عنوان متغير"
    operation["body"][0]["value"] = "عنوان متغير"
    with pytest.raises(ValueError, match="fingerprint"):
        module._assert_stored_operation_integrity(row, operation)


@pytest.mark.asyncio
@pytest.mark.parametrize("count", [200, 201])
async def test_creative_shared_impact_never_silently_truncates(count):
    provider = CreativeUpdateProvider()
    provider.ads = [{"id": f"ad-{index}", "creative_id": "creative-1"} for index in range(count)]
    if count > 200:
        with pytest.raises(HTTPException) as error:
            await module._creative_update_impact(provider, "account-1", "creative-1")
        assert error.value.detail["code"] == "snapchat_creative_shared_impact_too_large"
        assert error.value.detail["ad_count"] == count
    else:
        impact = await module._creative_update_impact(provider, "account-1", "creative-1")
        public = module._safe_provider_value(impact)
        assert public["ad_count"] == len(public["ad_ids"]) == count


@pytest.mark.asyncio
async def test_creative_rollback_final_fence_blocks_scope_drift_during_token_refresh(monkeypatch):
    import httpx
    db, provider = DB(), CreativeUpdateProvider()
    async def selected(*args, **kwargs):
        return {"ad_account_id": "account-1", "display_name": "AMASI"}
    async def upsert(*args, **kwargs):
        return True
    monkeypatch.setattr(module, "_selected_account", selected)
    monkeypatch.setattr(module, "_upsert_entity", upsert)
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    preview = await module.create_snapchat_management_proposal(db, "owner-1", "owner-1", creative_update(), provider=provider)
    await module.approve_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], module.SnapchatManagementApprovalInput(confirm_token=preview["confirm_token"], expected_revision=preview["revision"]))
    completed = await module.execute_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], provider=provider)
    real = module.SnapchatManagementProvider(db, "owner-1")
    monkeypatch.setattr(real, "read_entity", provider.read_entity)
    monkeypatch.setattr(real, "_list_complete", provider._list_complete)
    monkeypatch.setattr(real, "management_role", provider.management_role)
    async def refresh():
        # Happens inside _request, after the outer rollback preflight.
        provider.ads.append({"id": "ad-added-during-refresh", "creative_id": "creative-1"})
        return "test-token"
    monkeypatch.setattr(real.context, "access_token", refresh)
    requests = []
    async def transport(request):
        requests.append(request.method)
        return httpx.Response(500, json={"request_status": "ERROR"})
    client_type = httpx.AsyncClient
    monkeypatch.setattr(module.httpx, "AsyncClient", lambda **kwargs: client_type(transport=httpx.MockTransport(transport), **kwargs))
    with pytest.raises(module.SnapchatFinalAuthorizationNotSent) as error:
        await module.rollback_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], module.SnapchatManagementRollbackInput(confirmation_phrase=completed["confirmation_phrase"], reason="اختبار تغير القائمة أثناء تحديث التوكن"), provider=real)
    assert error.value.detail["code"] == "snapchat_creative_shared_impact_changed"
    assert requests == []
    row = await db[module.PROPOSAL_COLLECTION].find_one({"proposal_id": preview["proposal_id"]})
    assert row["status"] == "completed"
    assert row["rollback_write_state"] == "not_attempted"
    assert row["rollback_write_uncertain"] is False
    assert provider.entities[("creative", "creative-1")]["headline"] == "هدية الشتاء"


@pytest.mark.asyncio
@pytest.mark.parametrize(("kind", "field", "parent_id"), [
    ("campaign", "lifetime_spend_cap_micro", None),
    ("ad_squad", "lifetime_budget_micro", "campaign-1"),
])
@pytest.mark.parametrize("currency", ["USD", "SAR"])
async def test_native_lifetime_update_reuses_settings_approval_execution_and_readback(
        monkeypatch, kind, field, parent_id, currency):
    from unittest.mock import AsyncMock
    db, provider = DB(), Provider()
    provider.entities[("campaign", "campaign-1")] = {
        "id": "campaign-1", "ad_account_id": "account-1", "status": "PAUSED",
        "lifetime_spend_cap_micro": 100_000_000}
    if kind == "ad_squad":
        provider.entities[(kind, "squad-1")] = {"id": "squad-1", "campaign_id": "campaign-1",
            "status": "PAUSED", "lifetime_budget_micro": 100_000_000}
    target_id = "campaign-1" if kind == "campaign" else "squad-1"
    proof = {"unified_entity_id": target_id, "provider_entity_id": target_id,
        "provider_parent_id": parent_id, "ad_account_id": "account-1", "mapping_status": "verified",
        "mapping_verified": True, "settings_status": "settings_complete", "currency": currency,
        "financial_controls_allowed": False, field: 100_000_000,
        "financial_field_controls": {field.removesuffix("_micro"): {"allowed": True}},
        **fresh_settings_timestamps()}
    monkeypatch.setattr(module, "_selected_account", AsyncMock(return_value={
        "ad_account_id": "account-1", "currency": currency, "connection_provenance": "api_connection",
        "connection_status": "connected", "timezone": "Asia/Riyadh"}))
    provider.read_account = AsyncMock(return_value={"id": "account-1", "currency": currency})
    monkeypatch.setattr(module, "resolve_financial_management_settings", AsyncMock(return_value=proof))
    monkeypatch.setattr(module, "_capture_proposal_baseline", AsyncMock(return_value={
        "windows": [], "inventory_delivery_blocked": False}))
    monkeypatch.setattr(module, "_upsert_entity", AsyncMock(return_value=True))
    for name in ("_ensure_proposal_product_links", "_refresh_verified_entity_cache_deferred_safe",
            "_adopt_proposal_products_deferred_safe", "_record_management_decision_deferred_safe"):
        monkeypatch.setattr(module, name, AsyncMock(return_value=True))
    monkeypatch.setenv(module.MUTATIONS_ENABLED_ENV, "true")
    request = module.SnapchatManagementProposalInput(action=kind + ".update", account_id="account-1",
        target_id=target_id, parent_id=parent_id, payload={field: 50_000_000}, settings_proof=proof,
        reason="تخفيض الحد الإجمالي وفق اعتماد المالك", idempotency_key=f"lifetime-{kind}-{currency}")
    preview = await module.create_snapchat_management_proposal(db, "owner-1", "owner-1", request, provider=provider)
    assert provider.executions == []
    assert preview["field_changes"][field]["before_micro"] == 100_000_000
    assert preview["field_changes"][field]["after_micro"] == 50_000_000
    await module.approve_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"],
        module.SnapchatManagementApprovalInput(confirm_token=preview["confirm_token"], expected_revision=preview["revision"]))
    completed = await module.execute_snapchat_management_proposal(db, "owner-1", "owner-1", preview["proposal_id"], provider=provider)
    assert completed["status"] == "completed"
    assert provider.entities[(kind, target_id)][field] == 50_000_000
    assert len(provider.executions) == 1


def test_lifetime_client_proof_does_not_replace_native_snapshot():
    with pytest.raises(HTTPException) as raised:
        module._assert_provider_financial_snapshot_matches_proof(operation={
            "changes": {"lifetime_spend_cap_micro": 50_000_000}},
            provider_snapshot={"id": "campaign-1", "lifetime_spend_cap_micro": 100_000_000},
            settings_proof={"lifetime_spend_cap_micro": 90_000_000})
    assert raised.value.detail["mismatched_fields"] == ["lifetime_spend_cap_micro"]
