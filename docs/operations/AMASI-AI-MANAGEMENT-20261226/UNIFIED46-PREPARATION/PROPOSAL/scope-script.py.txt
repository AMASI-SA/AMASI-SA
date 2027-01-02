"""Exact, task-only addition to the existing Snapchat CI file scope.

This does not approve execution, suppress security checks, or permit native
financial/provider writes. The legacy allowlist and zero-write suites remain
in the workflow. Every entry below was enumerated for this reviewed task;
there are deliberately no directory patterns or generated approvals.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Mapping, Sequence


LEGACY_PROFILE = "legacy"
TASK_PROFILE = "amasi-ai-management-20261226"
EXPECTED_EVENT_METADATA = {
    "GITHUB_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_HEAD_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_BASE_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_HEAD_REF": "codex/amasi-ai-management-current-source-20261227",
    "PULL_REQUEST_BASE_REF": "hotfix/prod-snap-meta-final",
}

# Fixed literals only. Updating this list requires an explicit source review.
# Security gates and unowned accounting writers are intentionally absent.
# The two frontend dependency files cover the owner's explicit three-version
# security upgrade request; they do not authorize backend dependency changes.
# Existing legacy entries remain in the workflow.
# The two fee-contract test paths extend only reviewed additive metadata from
# the immutable05b fixtures; no calculator, golden, read-audit or guard change.
# Owner navigation metadata remains separate from employee-assignable pages.
# The Salla pair is a bounded read-only native-consumption reconciliation;
# candidate/remainder/amount rules and all writers remain outside its change.
# The reviewed stocktake pair consumes complete reservations once; permission,
# pricing, transaction and sealed-journal bodies are unchanged.
# The R2 exposure pair only reads bounded native Google lifetime media caps;
# it grants no campaign authority and does not change the shared collector.
APPROVED_EXTRA_PATHS = frozenset({
    ".github/workflows/amasi-ai-management.yml",
    ".github/workflows/mezan-mcp-gateway-tests.yml",
    "backend/ai_management_routes.py",
    "backend/background_worker_runner.py",
    "backend/demand_read_jobs.py",
    "backend/inventory_stocktake_service.py",
    "backend/integrations_control_center/ads_platform_hourly.py",
    "backend/integrations_control_center/dashboard_ads_platform_refresh.py",
    "backend/integrations_control_center/meta_campaign_reporting.py",
    "backend/integrations_control_center/google_ads_management.py",
    "backend/integrations_control_center/meta_campaign_management.py",
    "backend/integrations_control_center/tiktok_campaign_management.py",
    "backend/mezan_ai_team_plans.py",
    "backend/mezan_ai_team_runtime.py",
    "backend/mezan_ai_ads_budget_evidence.py",
    "backend/mezan_ai_ads_exposure_evidence.py",
    "backend/mezan_mcp/ads_decision_marketing.py",
    "backend/mezan_mcp/ads_decision_profit.py",
    "backend/mezan_mcp/ads_decision_read.py",
    "backend/mezan_mcp/ads_decision_reports.py",
    "backend/mezan_mcp/ads_decision_sources.py",
    "backend/mezan_mcp/ads_order_cost_evidence.py",
    "backend/mezan_mcp/ads_platforms.py",
    "backend/mezan_mcp/ai_ads_authority.py",
    "backend/mezan_mcp/ai_market.py",
    "backend/mezan_mcp/ai_executive.py",
    "backend/mezan_mcp/ai_team.py",
    "backend/mezan_mcp/finance_read.py",
    "backend/mezan_mcp/finance_stream.py",
    "backend/mezan_mcp/google_ads.py",
    "backend/operational_finance_native_export.py",
    "backend/operational_order_charge_export.py",
    "backend/operational_finance_read_model.py",
    "backend/operational_financial_activity_runtime.py",
    "backend/operational_financial_position_core.py",
    "backend/operational_inventory_projection.py",
    "backend/operational_salla_release.py",
    "backend/server.py",
    "backend/tests/test_ai_management_routes.py",
    "backend/tests/test_amasi_ai_scope_profile.py",
    "backend/tests/dashboard_runtime_fee_contract.py",
    "backend/tests/test_dashboard_runtime_fee_contract.py",
    "backend/tests/test_campaign_ai_meta_provider_uncertainty_p0_4.py",
    "backend/tests/test_inventory_stocktake_integration.py",
    "backend/tests/test_mezan_ai_ads_native_hooks.py",
    "backend/tests/test_mezan_ai_team_plans.py",
    "backend/tests/test_mezan_ai_team_runtime.py",
    "backend/tests/test_mezan_ai_ads_budget_evidence.py",
    "backend/tests/test_mezan_ai_ads_exposure_evidence.py",
    "backend/tests/test_meta_dashboard_hourly_canonical_sync.py",
    "backend/tests/test_native_ads_hourly_evidence.py",
    "backend/tests/test_tiktok_scheduler_hourly.py",
    "backend/tests/test_mezan_ai_team_worker_hook.py",
    "backend/tests/test_mezan_mcp_ads_decision.py",
    "backend/tests/test_mezan_product_profitability_catalogue_json.py",
    "backend/tests/test_mezan_budget_catalogue_capacity.py",
    "backend/tests/test_mezan_mcp_ads_order_cost_evidence.py",
    "backend/tests/test_mezan_mcp_order_cost_components.py",
    "backend/tests/test_mezan_mcp_ads_decision_marketing.py",
    "backend/tests/test_mezan_mcp_ads_inventory.py",
    "backend/tests/test_mezan_mcp_ads_platforms.py",
    "backend/tests/test_mezan_mcp_ai_ads_authority.py",
    "backend/tests/test_mezan_mcp_ai_market.py",
    "backend/tests/test_mezan_mcp_ai_executive.py",
    "backend/tests/test_mezan_mcp_ai_market_gateway.py",
    "backend/tests/test_mezan_mcp_ai_team.py",
    "backend/tests/test_mezan_mcp_finance_stream.py",
    "backend/tests/test_mezan_mcp_google_ads.py",
    "backend/tests/test_mezan_mcp_google_ads_write.py",
    "backend/tests/test_mezan_mcp_google_conversion_diagnostics.py",
    "backend/tests/test_operational_balance_inventory_projection.py",
    "backend/tests/test_operational_finance_native_export.py",
    "backend/tests/test_operational_order_charge_export.py",
    "backend/tests/test_operational_order_charge_supervision.py",
    "backend/tests/test_operational_inventory_projection_eligibility.py",
    "backend/tests/test_operational_salla_release.py",
    "backend/tests/test_operational_preparation_cpu_budget.py",
    "backend/tests/test_snapchat_native_budget_observations.py",
    "backend/tests/test_web_page_catalog_security.py",
    "backend/tests/test_web_legacy_page_policy.py",
    "backend/web_legacy_page_policy.py",
    "backend/tests/test_review_acceptance_requirements.py",
    "backend/tests/test_verify_amasi_ai_mcp.py",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/LIVE-READ-ACCEPTANCE.json",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/PROJECT-SPEC.ar.md",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/README.md",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/REQUIREMENTS.md",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/DEPENDENCIES.md",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/CI-BASELINE.md",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/STATUS.json",
    "frontend/src/App.js",
    "frontend/src/components/Sidebar.jsx",
    "frontend/src/pages/AMASIManagement.jsx",
    "frontend/src/pages/AMASIManagement.test.jsx",
    "frontend/package.json",
    "frontend/yarn.lock",
    "scripts/amasi_ai_scope_profile.py",
    "scripts/verify_amasi_ai_mcp.py",
    "scripts/verify_mezan_mcp_gateway.py",
    "scripts/run_review_v2_acceptance.py",
})

# The inventory purchase/stock task shares MCP gateway/security surfaces.
# Validate its entire PR, not the union of legacy Snapchat and AMASI AI paths.
PURCHASE_PROFILE = "alibaba-purchases-salla-stock-20261228"
PURCHASE_EVENT_METADATA = {
    **EXPECTED_EVENT_METADATA,
    "PULL_REQUEST_HEAD_REF": "codex/alibaba-purchases-salla-stock-20261228-r4",
}
PURCHASE_APPROVED_PATHS = frozenset({
    ".github/workflows/mezan-mcp-gateway-tests.yml",
    ".github/workflows/operational-balance-web.yml",
    ".github/workflows/snapchat-settings-management-v2.yml",
    ".github/workflows/warehouse-cabinet-archive.yml",
    "backend/inventory_bin_occupancy.py",
    "backend/inventory_option_policy.py",
    "backend/mezan_mcp/gateway.py",
    "backend/mezan_mcp/purchases.py",
    "backend/mezan_mcp/security.py",
    "backend/mezan_supplier_management_routes.py",
    "backend/mezan_supplier_management_routes/__init__.py",
    "backend/operational_balance_inventory.py",
    "backend/operational_balance_routes.py",
    "backend/operational_inventory_purchase_receipts.py",
    "backend/operational_opening_inventory.py",
    "backend/operational_purchase_metadata.py",
    "backend/salla_stock_opening.py",
    "backend/standalone_inventory_entry.py",
    "backend/tests/test_amasi_ai_scope_profile.py",
    "backend/tests/test_mezan_mcp_purchases.py",
    "backend/tests/test_operational_inventory_alibaba_purchase.py",
    "backend/tests/test_operational_inventory_mixed_bins.py",
    "backend/tests/test_operational_inventory_purchase_receipts.py",
    "backend/tests/test_salla_customized_stock_acceptance.py",
    "backend/tests/test_salla_opening_stale_variant_definitions.py",
    "backend/tests/test_warehouse_cabinet_labels.py",
    "backend/warehouse_cabinet_label_pdf.py",
    "backend/warehouse_location_routes.py",
    "backend/warehouse_room_routes.py",
    "backend/web_page_access.py",
    "docs/operations/ALIBABA-PURCHASE-SALLA-STOCK-20261228/STATUS.json",
    "docs/operations/MCP_INVENTORY_PURCHASES.md",
    "frontend/src/pages/PurchaseInvoices.jsx",
    "frontend/src/pages/PurchaseInvoices.test.jsx",
    "frontend/src/pages/WarehouseHierarchyWorkspace.jsx",
    "frontend/src/pages/WarehouseHierarchyWorkspace.test.jsx",
    "frontend/src/pages/operational/InventoryPurchaseDraft.jsx",
    "frontend/src/pages/operational/InventoryPurchaseReceipts.jsx",
    "frontend/src/pages/operational/InventoryPurchases.jsx",
    "frontend/src/pages/operational/InventoryPurchases.test.jsx",
    "frontend/src/pages/operational/OpeningInventory.jsx",
    "frontend/src/pages/operational/PurchaseConfiguration.jsx",
    "frontend/src/pages/operational/SallaOpenings.jsx",
    "frontend/src/pages/operational/SallaOpenings.test.jsx",
    "frontend/src/pages/operational/StandaloneInventoryEntry.jsx",
    "frontend/src/pages/operational/inventoryLocationLabel.js",
    "frontend/src/pages/operational/inventoryLocationLabel.test.js",
    "frontend/src/pages/operational/inventoryPurchaseWorkflow.js",
    "frontend/src/pages/operational/inventoryPurchaseWorkflow.test.js",
    "release/release-intent-v5.json",
    "scripts/amasi_ai_scope_profile.py",
    "scripts/testing/inventory_purchase/browser.cjs",
    "scripts/testing/inventory_purchase/fixtures.cjs",
})

# This delegated read-only advertising task owns its complete PR scope.
# Its fifteen reviewed literals do not inherit the legacy or AMASI grants.
# The source identity-batch pair only prevents duplicated order attribution;
# no campaign, authority, worker, release or accounting writer is granted.
ADS_INTELLIGENCE_PROFILE = "amasi-ads-intelligence-20261230"
ADS_INTELLIGENCE_EVENT_METADATA = {
    "GITHUB_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_HEAD_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_BASE_REPOSITORY": "AMASI-SA/AMASI-SA",
    "PULL_REQUEST_HEAD_REF": "codex/amasi-ads-intelligence-20261230",
    "PULL_REQUEST_BASE_REF": "hotfix/prod-snap-meta-final",
    "GITHUB_EVENT_NAME": "pull_request",
}
ADS_INTELLIGENCE_APPROVED_PATHS = frozenset({
    ".github/workflows/amasi-ai-management.yml",
    ".github/workflows/snapchat-settings-management-v2.yml",
    "backend/integrations_control_center/snapchat_decision_outcomes.py",
    "backend/mezan_mcp/ads_decision_marketing.py",
    "backend/mezan_mcp/ads_decision_sources.py",
    "backend/mezan_mcp/snapchat_reporting.py",
    "backend/tests/test_amasi_ai_scope_profile.py",
    "backend/tests/test_mezan_mcp_ads_identity_integrity.py",
    "backend/tests/test_mezan_mcp_ads_order_identity_batches.py",
    "backend/tests/test_mezan_mcp_ads_shared_precision.py",
    "backend/tests/test_mezan_mcp_snapchat_reporting_scope.py",
    "backend/tests/test_snapchat_decision_outcomes_v1.py",
    "docs/operations/AMASI-ADS-INTELLIGENCE-20261230/NATIVE-VERIFICATION.zip",
    "docs/operations/AMASI-ADS-INTELLIGENCE-20261230/STATUS.md",
    "scripts/amasi_ai_scope_profile.py",
})


# CI-only integration scope; financial21 must already be in the reviewed base.
PROFIT_CAMPAIGN_PROFILE = 'amasi-profit-campaign-integration-20261231'
PROFIT_CAMPAIGN_EVENT_METADATA = {'GITHUB_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_HEAD_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_BASE_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_HEAD_REF': 'codex/amasi-unified-finance-20270102-m891e', 'PULL_REQUEST_BASE_REF': 'hotfix/prod-snap-meta-final', 'GITHUB_EVENT_NAME': 'pull_request'}
PROFIT_CAMPAIGN_APPROVED_PATHS = frozenset({
    "backend/tests/test_mezan_mcp_legacy_cost_breakdown.py",
    "backend/tests/test_mezan_mcp_profit_guard_combination.py",
    "backend/tests/test_mezan_mcp_profit_status_conflicts.py",
    "backend/tests/test_mezan_mcp_refund_execution_counts.py",
    ".github/workflows/ads-auto-sync-5min-v2.yml",
    ".github/workflows/amasi-ai-management.yml",
    ".github/workflows/google-ads-full-management.yml",
    ".github/workflows/snapchat-settings-management-v2.yml",
    "backend/integrations_control_center/ads_auto_sync_scheduler.py",
    "backend/integrations_control_center/google_ads_ai.py",
    "backend/integrations_control_center/google_ads_campaign_builder.py",
    "backend/integrations_control_center/google_ads_management.py",
    "backend/integrations_control_center/google_ads_routes.py",
    "backend/integrations_control_center/google_ads_workspace.py",
    "backend/integrations_control_center/snapchat_decision_outcomes.py",
    "backend/mezan_ai_team_runtime.py",
    "backend/mezan_mcp/ads_decision_marketing.py",
    "backend/mezan_mcp/ads_decision_profit.py",
    "backend/mezan_mcp/ads_decision_sources.py",
    "backend/mezan_mcp/products_write.py",
    "backend/mezan_mcp/snapchat_reporting.py",
    "backend/tests/r246_meta_expected_identities.json",
    "backend/tests/test_amasi_ai_scope_profile.py",
    "backend/tests/test_google_ads_ai.py",
    "backend/tests/test_google_ads_campaign_builder.py",
    "backend/tests/test_google_ads_management.py",
    "backend/tests/test_google_ads_workspace.py",
    "backend/tests/test_meta_dashboard_hourly_canonical_sync.py",
    "backend/tests/test_mezan_budget_catalogue_capacity.py",
    "backend/tests/test_mezan_mcp_ads_decision_marketing.py",
    "backend/tests/test_mezan_mcp_ads_identity_integrity.py",
    "backend/tests/test_mezan_mcp_ads_order_identity_batches.py",
    "backend/tests/test_mezan_mcp_ads_shared_precision.py",
    "backend/tests/test_mezan_mcp_ai_team.py",
    "backend/tests/test_mezan_mcp_products_price_matrix.py",
    "backend/tests/test_mezan_mcp_products_write.py",
    "backend/tests/test_mezan_mcp_profit_accuracy.py",
    "backend/tests/test_mezan_mcp_snapchat_reporting_scope.py",
    "backend/tests/test_snapchat_decision_outcomes_v1.py",
    "frontend/src/components/marketing/GoogleAdsWorkspace.jsx",
    "frontend/src/components/marketing/GoogleAdsWorkspace.test.jsx",
    "frontend/src/components/marketing/GoogleCampaignComposer.jsx",
    "frontend/src/components/marketing/GoogleCampaignComposer.test.jsx",
    "scripts/amasi_ai_scope_profile.py",
    "backend/operational_order_charge_export.py",
    "backend/tests/test_operational_order_charge_payload_encoding.py",
})

MAX_PATH_BYTES = 256 * 1024
MAX_PATH_COUNT = 4096


class ScopeProfileError(ValueError):
    """Missing task proof or a path outside its reviewed extension."""


def select_profile(env: Mapping[str, str] | None = None) -> str:
    metadata = os.environ if env is None else env
    if all(metadata.get(key) == value for key, value in EXPECTED_EVENT_METADATA.items()):
        return TASK_PROFILE
    if all(metadata.get(key) == value for key, value in PURCHASE_EVENT_METADATA.items()):
        return PURCHASE_PROFILE
    if all(metadata.get(key) == value for key, value in ADS_INTELLIGENCE_EVENT_METADATA.items()):
        return ADS_INTELLIGENCE_PROFILE
    if all(metadata.get(key) == value for key, value in PROFIT_CAMPAIGN_EVENT_METADATA.items()):
        return PROFIT_CAMPAIGN_PROFILE
    return LEGACY_PROFILE


def read_paths_nul(raw: bytes) -> tuple[str, ...]:
    """Consume git's NUL format without lossy decoding or path normalization."""
    if len(raw) > MAX_PATH_BYTES:
        raise ScopeProfileError("Changed-path input exceeds the bounded scope check.")
    if not raw:
        return ()
    if not raw.endswith(b"\0"):
        raise ScopeProfileError("Changed-path input must have a final NUL terminator.")
    entries = raw[:-1].split(b"\0")
    if len(entries) > MAX_PATH_COUNT or any(not entry for entry in entries):
        raise ScopeProfileError("Changed-path input has an invalid number of paths.")
    try:
        return tuple(entry.decode("utf-8", errors="strict") for entry in entries)
    except UnicodeDecodeError as error:
        raise ScopeProfileError("Changed-path input must be valid UTF-8.") from error


def validate_extra_paths(
    paths: Sequence[str], env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    if select_profile(env) != TASK_PROFILE:
        raise ScopeProfileError("The exact approved same-repository task PR is required.")
    entries = tuple(paths)
    if len(entries) > MAX_PATH_COUNT:
        raise ScopeProfileError("Changed-path input exceeds the bounded scope check.")
    for path in entries:
        if (not isinstance(path, str) or not path or "\\" in path
                or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ScopeProfileError("Changed path is not a literal repository-relative path.")
        if path not in APPROVED_EXTRA_PATHS:
            raise ScopeProfileError("Changed path is outside the reviewed AMASI task extension: "
                                    + json.dumps(path, ensure_ascii=True))
    return entries


def validate_purchase_paths(
    paths: Sequence[str], env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    if select_profile(env) != PURCHASE_PROFILE:
        raise ScopeProfileError("The exact approved same-repository purchase task PR is required.")
    entries = tuple(paths)
    if not entries or len(entries) > MAX_PATH_COUNT:
        raise ScopeProfileError("Changed-path input has an invalid number of paths.")
    for path in entries:
        if (not isinstance(path, str) or not path or "\\" in path
                or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ScopeProfileError("Changed path is not a literal repository-relative path.")
        if path not in PURCHASE_APPROVED_PATHS:
            raise ScopeProfileError("Changed path is outside the reviewed purchase task scope: "
                                    + json.dumps(path, ensure_ascii=True))
    return entries


def validate_ads_intelligence_paths(
    paths: Sequence[str], env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Check the complete PR without inheriting another task's file grants."""
    if select_profile(env) != ADS_INTELLIGENCE_PROFILE:
        raise ScopeProfileError("The exact approved same-repository advertising intelligence task PR is required.")
    entries = tuple(paths)
    if not entries or len(entries) > MAX_PATH_COUNT:
        raise ScopeProfileError("Changed-path input has an invalid number of paths.")
    seen = set()
    for path in entries:
        if (not isinstance(path, str) or not path or "\\" in path
                or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ScopeProfileError("Changed path is not a literal repository-relative path.")
        if path not in ADS_INTELLIGENCE_APPROVED_PATHS:
            raise ScopeProfileError("Changed path is outside the reviewed advertising intelligence task scope: "
                                    + json.dumps(path, ensure_ascii=True))
        if path in seen:
            raise ScopeProfileError("Changed-path input contains a duplicate path.")
        seen.add(path)
    return entries


def validate_profit_campaign_paths(
    paths: Sequence[str], env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Validate the complete exact integration PR without unioning old grants."""
    if select_profile(env) != PROFIT_CAMPAIGN_PROFILE:
        raise ScopeProfileError("The exact approved same-repository profit/campaign integration PR is required.")
    entries = tuple(paths)
    if not entries or len(entries) > MAX_PATH_COUNT:
        raise ScopeProfileError("Changed-path input has an invalid number of paths.")
    seen = set()
    for path in entries:
        if (not isinstance(path, str) or not path or "\\" in path
                or any(ord(char) < 32 or ord(char) == 127 for char in path)
                or any(part in {"", ".", ".."} for part in path.split("/"))):
            raise ScopeProfileError("Changed path is not a literal repository-relative path.")
        if path not in PROFIT_CAMPAIGN_APPROVED_PATHS:
            raise ScopeProfileError("Changed path is outside the reviewed profit/campaign integration scope: "
                                    + json.dumps(path, ensure_ascii=True))
        if path in seen:
            raise ScopeProfileError("Changed-path input contains a duplicate path.")
        seen.add(path)
    return entries



PROFIT_CAMPAIGN_INTENT_PATH = "release/release-intent-v5.json"


def _profit_campaign_git(*args: str) -> bytes:
    """Read Git only; never fetch, refresh an index, or consume build output."""
    result = subprocess.run(
        ["git", "-C", str(Path(__file__).resolve().parents[1]), *args],
        stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1"),
    )
    if result.returncode:
        raise ScopeProfileError("Cannot prove the deployment envelope from Git.")
    return result.stdout


def _profit_campaign_sha(value: object, label: str) -> str:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9a-f]{40}", value):
        raise ScopeProfileError("Invalid full Git SHA for " + label + ".")
    return value


def _profit_campaign_json_pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ScopeProfileError("Duplicate field in tracked deployment intent.")
        result[key] = value
    return result


def _profit_campaign_tracked_intent(commit: str) -> dict:
    raw = _profit_campaign_git("ls-tree", "-z", commit, "--", PROFIT_CAMPAIGN_INTENT_PATH)
    rows = [row for row in raw.split(b"\0") if row]
    if len(rows) != 1:
        raise ScopeProfileError("A tracked regular intent blob is required.")
    try:
        header, path = rows[0].split(b"\t", 1)
        mode, kind, _ = header.split()
        if path != PROFIT_CAMPAIGN_INTENT_PATH.encode() or kind != b"blob" or mode not in {b"100644", b"100755"}:
            raise ScopeProfileError("A tracked regular intent blob is required.")
        result = json.loads(
            _profit_campaign_git("show", commit + ":" + PROFIT_CAMPAIGN_INTENT_PATH),
            object_pairs_hook=_profit_campaign_json_pairs,
        )
    except ScopeProfileError:
        raise
    except (ValueError, UnicodeError) as error:
        raise ScopeProfileError("Cannot parse the tracked deployment intent.") from error
    if not isinstance(result, dict):
        raise ScopeProfileError("The tracked deployment intent must be an object.")
    return result


def _profit_campaign_intent_header(payload: dict, keys, *, previous: bool) -> None:
    schemas = {1, 2} if previous else {2}
    schema = payload.get("schema_version")
    canonical = (set(keys) - {"source_base_git_sha", "backend_runtime_source", "release_control_source"}
                 if type(schema) is int and schema == 1 else set(keys))
    production = PROFIT_CAMPAIGN_EVENT_METADATA["PULL_REQUEST_BASE_REF"]
    if (type(schema) is not int or schema not in schemas or set(payload) != canonical
            or payload.get("kind") != "mezan_emergent_release_intent_v1"
            or type(payload.get("protocol_version")) is not int
            or payload.get("protocol_version") != 5 or payload.get("branch") != production):
        raise ScopeProfileError("Tracked intent schema, protocol, branch or fields are invalid.")
    source = _profit_campaign_sha(payload.get("source_git_sha"), "intent source")
    identity = payload.get("runtime_identity")
    if (not isinstance(identity, dict) or identity.get("source_git_sha") != source
            or identity.get("branch") != production
            or type(identity.get("protocol_version")) is not int
            or identity.get("protocol_version") != 5
            or not re.fullmatch(r"rg5-[0-9a-f]{64}", str(identity.get("release_id") or ""))):
        raise ScopeProfileError("Tracked intent runtime metadata is inconsistent.")
    if not previous and identity.get("source_base_git_sha") != payload.get("source_base_git_sha"):
        raise ScopeProfileError("Tracked intent runtime source base is inconsistent.")


def validate_profit_campaign_deployment_paths(
    paths: Sequence[str], env: Mapping[str, str] | None = None,
) -> tuple[str, ...]:
    """Account for all46 source paths plus one independently verified v5 intent.

    This is a CI scope proof, not artifact/build, owner, lease or publish approval.
    Source grants remain unchanged; the source-only validator still rejects intent.
    """
    metadata = os.environ if env is None else env
    if select_profile(metadata) != PROFIT_CAMPAIGN_PROFILE:
        raise ScopeProfileError("The exact approved same-repository integration PR is required.")
    entries = tuple(paths)
    envelope = PROFIT_CAMPAIGN_APPROVED_PATHS | {PROFIT_CAMPAIGN_INTENT_PATH}
    if (len(entries) != len(envelope) or not all(isinstance(path, str) for path in entries)
            or len(set(entries)) != len(entries) or set(entries) != envelope):
        raise ScopeProfileError("The deployment envelope must account for all46 paths and the intent.")
    base = _profit_campaign_sha(metadata.get("PULL_REQUEST_BASE_SHA"), "PR base")
    head = _profit_campaign_sha(metadata.get("PULL_REQUEST_HEAD_SHA"), "PR head")
    for sha in (base, head):
        _profit_campaign_git("cat-file", "-e", sha + "^{commit}")
    production = PROFIT_CAMPAIGN_EVENT_METADATA["PULL_REQUEST_BASE_REF"]
    if _profit_campaign_git("rev-parse", "refs/remotes/origin/" + production).decode().strip() != base:
        raise ScopeProfileError("The PR base differs from the fetched production Git ref.")
    checkout = _profit_campaign_git("rev-parse", "HEAD").decode().strip()
    if checkout != head:
        parents = _profit_campaign_git("rev-list", "--parents", "-n", "1", checkout).decode().split()
        if (parents != [checkout, base, head]
                or _profit_campaign_git("rev-parse", checkout + "^{tree}")
                != _profit_campaign_git("rev-parse", head + "^{tree}")):
            raise ScopeProfileError("Checkout is neither PR head nor its exact tree-equivalent PR merge.")
    if _profit_campaign_git("status", "--porcelain=v1", "-z", "--untracked-files=no"):
        raise ScopeProfileError("Tracked checkout changes cannot prove a deployment envelope.")
    actual = read_paths_nul(_profit_campaign_git(
        "diff", "--name-only", "-z", "--no-renames", "--diff-filter=ACDMRT", base + "..." + head,
    ))
    if len(actual) != len(entries) or set(actual) != set(entries):
        raise ScopeProfileError("The complete PR path input differs from Git.")
    payload = _profit_campaign_tracked_intent(head)
    source = _profit_campaign_sha(payload.get("source_git_sha"), "source A")
    source_base = _profit_campaign_sha(payload.get("source_base_git_sha"), "source base J")
    if source_base != base:
        raise ScopeProfileError("This integration requires the exact fetched production base J.")
    # Import only the Git/data adapter. Never import the operational guard or
    # call load_release_intent, build/materialize, filesystem manifest or lease APIs.
    root = Path(__file__).resolve().parents[1]
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    sys.dont_write_bytecode = True
    try:
        from scripts import emergent_deployment_adapter as adapter
    except ImportError as error:
        raise ScopeProfileError("The existing Git-only v5 adapter is unavailable.") from error
    if adapter.REPO_ROOT.resolve() != root:
        raise ScopeProfileError("Git adapter is not from the checked-out repository.")
    _profit_campaign_intent_header(payload, adapter.INTENT_KEYS, previous=False)
    _profit_campaign_intent_header(
        _profit_campaign_tracked_intent(source_base), adapter.INTENT_KEYS, previous=True,
    )
    # The flags restrict Git behavior; they carry no acceptance/proof value.
    before = {key: os.environ.get(key) for key in ("GIT_OPTIONAL_LOCKS", "GIT_NO_LAZY_FETCH")}
    os.environ.update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1")
    try:
        adapter._assert_candidate_source_transition(
            source_git_sha=source, source_base_git_sha=source_base,
        )
        adapter.verify_release_intent_git(payload, deployment_git_sha=head)
    except adapter.DeploymentAdapterError as error:
        raise ScopeProfileError("Existing Git-only v5 verification did not pass.") from error
    finally:
        for key, value in before.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
    source_paths = read_paths_nul(_profit_campaign_git(
        "diff", "--name-only", "-z", "--no-renames", "--diff-filter=ACDMRT", source_base, source,
    ))
    validate_profit_campaign_paths(source_paths, metadata)
    if set(source_paths) != PROFIT_CAMPAIGN_APPROVED_PATHS:
        raise ScopeProfileError("Source A must prove the complete unified46-path integration.")
    return entries


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("select-profile")
    check = commands.add_parser("check-extra-paths")
    check.add_argument("--paths-nul", type=Path, required=True)
    purchase = commands.add_parser("check-purchase-paths")
    purchase.add_argument("--paths-nul", type=Path, required=True)
    ads_intelligence = commands.add_parser("check-ads-intelligence-paths")
    ads_intelligence.add_argument("--paths-nul", type=Path, required=True)
    profit_campaign = commands.add_parser("check-profit-campaign-paths")
    profit_campaign.add_argument("--paths-nul", type=Path, required=True)
    deployment = commands.add_parser("check-profit-campaign-deployment-paths")
    deployment.add_argument("--paths-nul", type=Path, required=True)
    args = parser.parse_args(argv)
    if args.command == "select-profile":
        print(select_profile())
        return 0
    try:
        with args.paths_nul.open("rb") as source:
            raw = source.read(MAX_PATH_BYTES + 1)
        if args.command == "check-profit-campaign-deployment-paths":
            validator = validate_profit_campaign_deployment_paths
        elif args.command == "check-profit-campaign-paths":
            validator = validate_profit_campaign_paths
        elif args.command == "check-ads-intelligence-paths":
            validator = validate_ads_intelligence_paths
        else:
            validator = validate_purchase_paths if args.command == "check-purchase-paths" else validate_extra_paths
        paths = validator(read_paths_nul(raw))
    except (OSError, ScopeProfileError) as error:
        detail = str(error) if isinstance(error, ScopeProfileError) else "Cannot read changed-path input."
        print(json.dumps({"ok": False, "error": detail}, ensure_ascii=True))
        return 1
    print(json.dumps({"ok": True, "profile": select_profile(), "validated_paths": len(paths)}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
