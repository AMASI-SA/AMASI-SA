"""The task branch may add only its explicitly reviewed CI scope."""
from hashlib import sha256
import importlib.util
import json
import os
from pathlib import Path
import re
import shlex
import shutil
import subprocess
import sys
import textwrap

import pytest


ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "scripts/amasi_ai_scope_profile.py"
WORKFLOW = ROOT / ".github/workflows/snapchat-settings-management-v2.yml"


def load_profile():
    spec = importlib.util.spec_from_file_location("amasi_ai_scope_profile", SCRIPT)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def task_env():
    return {
        "GITHUB_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_HEAD_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_BASE_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_HEAD_REF": "codex/amasi-ai-management-current-source-20261227",
        "PULL_REQUEST_BASE_REF": "hotfix/prod-snap-meta-final",
    }


@pytest.mark.parametrize("changed_key,value", [
    ("GITHUB_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_BASE_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REF", "codex/snapchat-settings"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r2-current-20261227-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r1-current-20261226"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r3-native-budget-20261227-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r4-hourly-evidence-20261227-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-next-20261227-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-current-source-20261227-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-next-20261227"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r2-current-20261227"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r3-native-budget-20261227"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ai-management-r4-hourly-evidence-20261227"),
    ("PULL_REQUEST_BASE_REF", "main"),
    ("PULL_REQUEST_BASE_REF", "hotfix/prod-snap-meta-final-extra"),
])
def test_unrelated_or_fork_pr_keeps_original_profile(changed_key, value):
    profile = load_profile()
    env = task_env()
    env[changed_key] = value
    assert profile.select_profile(env) == "legacy"
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_extra_paths(["backend/mezan_mcp/ai_ads_authority.py"], env)


@pytest.mark.parametrize("missing", list(task_env()))
def test_incomplete_metadata_never_selects_task_profile(missing):
    env = task_env()
    env.pop(missing)
    assert load_profile().select_profile(env) == "legacy"


def test_task_profile_requires_all_exact_event_values():
    profile = load_profile()
    assert profile.select_profile(task_env()) == "amasi-ai-management-20261226"
    assert profile.select_profile({}) == "legacy"


def test_explicit_reviewed_task_surfaces_are_accepted():
    paths = [
        "backend/mezan_mcp/ads_decision_marketing.py",
        "backend/mezan_mcp/ads_decision_profit.py",
        "backend/mezan_mcp/ads_platforms.py",
        "backend/mezan_mcp/ai_ads_authority.py",
        "backend/mezan_mcp/google_ads.py",
        "backend/mezan_mcp/ai_team.py",
        "backend/operational_finance_native_export.py",
        "backend/operational_order_charge_export.py",
        "backend/tests/test_operational_order_charge_export.py",
        "backend/tests/test_operational_order_charge_supervision.py",
        "backend/operational_inventory_projection.py",
        "backend/inventory_stocktake_service.py",
        "backend/tests/test_inventory_stocktake_integration.py",
        "backend/operational_salla_release.py",
        "backend/tests/test_operational_salla_release.py",
        "backend/ai_management_routes.py",
        "backend/mezan_ai_team_runtime.py",
        "backend/tests/test_mezan_mcp_google_conversion_diagnostics.py",
        "frontend/src/App.js",
        "frontend/src/components/Sidebar.jsx",
        "frontend/src/pages/AMASIManagement.jsx",
        "frontend/src/pages/AMASIManagement.test.jsx",
        "frontend/package.json",
        "frontend/yarn.lock",
        "backend/tests/test_mezan_mcp_ai_market_gateway.py",
        "backend/background_worker_runner.py",
        "backend/tests/test_mezan_ai_team_worker_hook.py",
        "backend/tests/test_web_page_catalog_security.py",
        "backend/tests/test_web_legacy_page_policy.py",
        "backend/web_legacy_page_policy.py",
        "backend/tests/test_review_acceptance_requirements.py",
        "backend/mezan_mcp/ai_executive.py",
        "backend/mezan_mcp/ads_order_cost_evidence.py",
        "backend/mezan_ai_ads_budget_evidence.py",
        "backend/mezan_ai_ads_exposure_evidence.py",
        "backend/tests/test_mezan_mcp_ai_executive.py",
        "backend/tests/test_mezan_mcp_ads_order_cost_evidence.py",
        "backend/tests/test_mezan_mcp_order_cost_components.py",
        "backend/tests/test_mezan_ai_ads_budget_evidence.py",
        "backend/tests/test_mezan_ai_ads_exposure_evidence.py",
        "backend/tests/test_snapchat_native_budget_observations.py",
        "backend/integrations_control_center/ads_platform_hourly.py",
        "backend/integrations_control_center/dashboard_ads_platform_refresh.py",
        "backend/integrations_control_center/meta_campaign_reporting.py",
        "backend/tests/test_meta_dashboard_hourly_canonical_sync.py",
        "backend/tests/test_native_ads_hourly_evidence.py",
        "backend/tests/test_mezan_product_profitability_catalogue_json.py",
        "backend/tests/test_mezan_budget_catalogue_capacity.py",
        "backend/tests/test_tiktok_scheduler_hourly.py",
        "scripts/run_review_v2_acceptance.py",
        ".github/workflows/mezan-mcp-gateway-tests.yml",
        ".github/workflows/amasi-ai-management.yml",
        "scripts/amasi_ai_scope_profile.py",
        "backend/tests/test_amasi_ai_scope_profile.py",
        "backend/tests/dashboard_runtime_fee_contract.py",
        "backend/tests/test_dashboard_runtime_fee_contract.py",
    ]
    paths.extend(
        "docs/operations/AMASI-AI-MANAGEMENT-20261226/" + name
        for name in ("STATUS.json", "PROJECT-SPEC.ar.md", "README.md",
                     "LIVE-READ-ACCEPTANCE.json", "REQUIREMENTS.md", "DEPENDENCIES.md", "CI-BASELINE.md")
    )
    assert load_profile().validate_extra_paths(paths, task_env()) == tuple(paths)


@pytest.mark.parametrize("path", [
    "backend/tests/test_snapchat_native_budget_observations.py",
    "backend/tests/test_native_ads_hourly_evidence.py",
    "backend/tests/test_mezan_product_profitability_catalogue_json.py",
    "backend/tests/test_mezan_budget_catalogue_capacity.py",
])
def test_reviewed_native_roundtrips_are_triggered_and_run_in_original_snapshot_job(path):
    text = (ROOT / ".github/workflows/amasi-ai-management.yml").read_text(encoding="utf-8")
    triggers = text.split("    paths:\n", 1)[1].split("\npermissions:", 1)[0]
    assert re.search(r"^      - " + re.escape(path) + r"$", triggers, re.MULTILINE)
    step = text.split(
        "      - name: Verify bounded financial reads, attribution, ownership and restart fences\n", 1,
    )[1].split("\n      - name:", 1)[0]
    command = step.split("        run: >-\n", 1)[1].split()
    assert command[:6] == ["python", "-m", "pytest", "--noconftest", "-q", "--junitxml=amasi-ai-contracts.xml"]
    assert command.count(path) == 1
    assert not any(part.startswith(("-k", "--deselect", "--ignore")) for part in command)
    assert "GOOGLE_ADS_TEST_MONGO_URI: mongodb://127.0.0.1:27017/?replicaSet=amasi-ai" in text
    profile = load_profile()
    assert task_env()["PULL_REQUEST_HEAD_REF"] == "codex/amasi-ai-management-current-source-20261227"
    assert profile.EXPECTED_EVENT_METADATA == task_env()
    assert profile.validate_extra_paths([path], task_env()) == (path,)
    for branch in (
        "codex/amasi-ai-management-r1-next-20261226",
        "codex/amasi-ai-management-r2-current-20261227",
        "codex/amasi-ai-management-r3-native-budget-20261227-extra",
        "codex/amasi-ai-management-r3-native-budget-20261227",
        "codex/amasi-ai-management-r4-hourly-evidence-20261227",
        "codex/amasi-ai-management-r4-hourly-evidence-20261227-extra",
        "codex/amasi-ai-management-next-20261227-extra",
        "codex/amasi-ai-management-current-source-20261227-extra",
        "codex/amasi-ai-management-next-source-20261227",
        "codex/amasi-ai-management-next-source-20261227-extra",
        "codex/amasi-ai-management-next-20261227",
    ):
        env = dict(task_env(), PULL_REQUEST_HEAD_REF=branch)
        assert profile.select_profile(env) == "legacy"
        with pytest.raises(profile.ScopeProfileError, match="exact approved"):
            profile.validate_extra_paths([path], env)


@pytest.mark.parametrize("path", [
    "backend/operational_balance_store.py",
    "backend/orders_db.py",
    "backend/invoice_routes.py",
    "backend/integrations/qoyod/invoice_builder.py",
    "backend/integrations/qoyod/live_send_gate.py",
    "backend/integrations/qoyod/api_client.py",
    "backend/integrations/qoyod_manual/send.py",
    "backend/salla_orders.py",
    "backend/salla_webhooks.py",
    "backend/requirements.txt",
    ".github/workflows/security-gate.yml",
    "scripts/production_release_guard.py",
    "release/release-intent-v5.json",
    "backend/mezan_mcp/new_unreviewed_write.py",
    "backend/mezan_mcp/*",
    "docs/operations/AMASI-AI-MANAGEMENT-20261226/unreviewed.md",
])
def test_unreviewed_financial_writes_dependencies_and_guards_stay_denied(path):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError, match="outside the reviewed"):
        profile.validate_extra_paths(["backend/mezan_mcp/ai_ads_authority.py", path], task_env())


@pytest.mark.parametrize("path", [
    "./backend/mezan_mcp/ai_ads_authority.py",
    "backend/mezan_mcp/../mezan_mcp/ai_ads_authority.py",
    "backend//mezan_mcp/ai_ads_authority.py",
    "backend\\mezan_mcp\\ai_ads_authority.py",
    "/backend/mezan_mcp/ai_ads_authority.py",
    "backend/mezan_mcp/ai_ads_authority.py\n::notice::untrusted",
    "backend/mezan_mcp/ai_ads_authority.py\r",
    "backend/mezan_mcp/ai_ads_authority.py\x00",
])
def test_path_spelling_cannot_expand_the_reviewed_set(path):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_extra_paths([path], task_env())


def test_nul_parser_fails_closed_for_truncation_encoding_and_empty_paths():
    profile = load_profile()
    assert profile.read_paths_nul(b"") == ()
    assert profile.read_paths_nul(b"backend/mezan_mcp/ai_ads_authority.py\0") == (
        "backend/mezan_mcp/ai_ads_authority.py",
    )
    for raw in (b"no-terminator", b"\0", b"path\0\0", b"\xff\0"):
        with pytest.raises(profile.ScopeProfileError):
            profile.read_paths_nul(raw)


def test_cli_rechecks_metadata_and_escapes_rejection_output(tmp_path):
    paths = tmp_path / "changed.nul"
    paths.write_bytes(b"backend/mezan_mcp/ai_ads_authority.py\0")
    env = dict(os.environ, **task_env())
    command = [sys.executable, str(SCRIPT), "check-extra-paths", "--paths-nul", str(paths)]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout)["validated_paths"] == 1
    env["PULL_REQUEST_HEAD_REPOSITORY"] = "fork/AMASI-SA"
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode != 0
    env.update(task_env())
    paths.write_bytes(b"unreviewed\n::notice::injected\0")
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode != 0
    assert "\n::notice::" not in result.stdout + result.stderr


def test_legacy_literal_scope_and_all_existing_snap_tests_are_unchanged():
    text = WORKFLOW.read_text(encoding="utf-8")
    guard = text.split("          rejected=0", 1)[1].split('          if [[ "${rejected}"', 1)[0]
    paths = re.findall(r"^\s*([^\s]+?)(?:\|\\|\))\s*$", guard, re.MULTILINE)
    paths = [path for path in paths if path != "*"]
    assert len(paths) == 146
    assert sha256("\n".join(paths).encode()).hexdigest() == (
        "69845f0309a058850d2e21135176dd44c168bb6cfcb5ed7b9ee3e0f829faffd4"
    )
    assert sha256(text[text.index("  backend-tests:"):].encode()).hexdigest() == (
        "d4aa80f16fa71a8e27386208268afdd1b0640a47febe9294490e7ce2911101e5"
    )


def test_workflow_checks_complete_pr_and_exact_profile_before_applicability():
    text = WORKFLOW.read_text(encoding="utf-8")
    assert "--name-only -z --no-renames --diff-filter=ACDMRT" in text
    assert '"${PULL_REQUEST_BASE_SHA}...${PULL_REQUEST_HEAD_SHA}"' in text
    assert "scope_profile=" in text
    assert text.index("scope_profile=") < text.index('if [[ "${owned_changed}" != "true" ]]')
    assert "check-extra-paths" in text
    assert "PULL_REQUEST_HEAD_REPOSITORY: ${{ github.event.pull_request.head.repo.full_name }}" in text
    assert "PULL_REQUEST_BASE_REPOSITORY: ${{ github.event.pull_request.base.repo.full_name }}" in text
    assert "PULL_REQUEST_HEAD_REF: ${{ github.event.pull_request.head.ref }}" in text
    assert "PULL_REQUEST_BASE_REF: ${{ github.event.pull_request.base.ref }}" in text


def purchase_env():
    return dict(task_env(), PULL_REQUEST_HEAD_REF="codex/alibaba-purchases-salla-stock-20261228-r4")


@pytest.mark.parametrize("changed_key,value", [
    ("GITHUB_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_BASE_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REF", "codex/alibaba-purchases-salla-stock-20261228-extra"),
    ("PULL_REQUEST_BASE_REF", "main"),
    ("PULL_REQUEST_BASE_REF", "hotfix/prod-snap-meta-final-extra"),
])
def test_purchase_profile_requires_exact_same_repository_event(changed_key, value):
    profile = load_profile()
    env = purchase_env()
    assert profile.select_profile(env) == "alibaba-purchases-salla-stock-20261228"
    assert profile.validate_purchase_paths(["backend/mezan_mcp/purchases.py"], env)
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_extra_paths(["backend/mezan_mcp/ai_ads_authority.py"], env)
    env[changed_key] = value
    assert profile.select_profile(env) == "legacy"
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_purchase_paths(["backend/mezan_mcp/purchases.py"], env)


@pytest.mark.parametrize("missing", list(task_env()))
def test_purchase_profile_requires_all_metadata(missing):
    env = purchase_env()
    env.pop(missing)
    assert load_profile().select_profile(env) == "legacy"


@pytest.mark.parametrize("path", [
    "backend/mezan_mcp/snapchat.py",  # legacy allowlist is not a grant
    "backend/mezan_mcp/ai_ads_authority.py",  # AMASI extension is not a grant
    "backend/operational_balance_store.py",
    "backend/integrations/qoyod/api_client.py",
    "backend/requirements.txt",
    "backend/salla_orders.py",
    "scripts/production_release_guard.py",
    ".github/workflows/security-gate.yml",
    "docs/operations/ALIBABA-PURCHASE-SALLA-STOCK-20261228/new.md",
    "backend/mezan_mcp/*",
    "./backend/mezan_mcp/purchases.py",
    "backend/mezan_mcp/purchases.py\n::notice::injected",
])
def test_purchase_profile_rejects_unreviewed_even_with_legacy_owned_file(path):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_purchase_paths(["backend/mezan_mcp/gateway.py", path], purchase_env())


def test_exact_purchase_allowlist_is_bounded_and_scopes_are_disjoint():
    profile = load_profile()
    paths = sorted(profile.PURCHASE_APPROVED_PATHS)
    assert len(paths) == 53
    assert profile.validate_purchase_paths(paths, purchase_env()) == tuple(paths)
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_purchase_paths([], purchase_env())
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_purchase_paths(paths, task_env())
    assert "release/release-intent-v5.json" not in profile.APPROVED_EXTRA_PATHS


@pytest.mark.parametrize("changed,metadata,exit_code,run_tests", [
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/purchases.py", "release/release-intent-v5.json"],
     purchase_env(), 0, "true"),
    (["backend/operational_opening_inventory.py"], purchase_env(), 0, "true"),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/snapchat.py"], purchase_env(), 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/ai_ads_authority.py"], purchase_env(), 1, None),
    (["backend/mezan_mcp/purchases.py", "scripts/production_release_guard.py"], purchase_env(), 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/purchases.py"],
     dict(purchase_env(), PULL_REQUEST_HEAD_REPOSITORY="fork/AMASI-SA"), 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/purchases.py"],
     dict(purchase_env(), PULL_REQUEST_HEAD_REF="codex/alibaba-purchases-salla-stock-20261228-extra"), 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/ai_ads_authority.py"], {}, 0, "true"),
    (["backend/mezan_mcp/ai_ads_authority.py"], {}, 0, "true"),
    (["backend/mezan_mcp/ai_ads_authority.py", "backend/integrations/qoyod/api_client.py"], {}, 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/orders_db.py"], {}, 1, None),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/ai_ads_authority.py"],
     {"PULL_REQUEST_HEAD_REF": "codex/other-task"}, 1, None),
    (["backend/mezan_mcp/gateway.py"], {"PULL_REQUEST_HEAD_REF": "codex/other-task"}, 0, "true"),
    (["backend/mezan_mcp/ai_ads_authority.py"], {"PULL_REQUEST_HEAD_REF": "codex/other-task"}, 0, "false"),
    (["backend/mezan_mcp/ads_decision_read.py", "backend/tests/test_mezan_mcp_ai_executive.py"],
     {"PULL_REQUEST_HEAD_REF": "codex/amasi-executive-financial-view-20261228"}, 0, "false"),
    (["backend/mezan_mcp/ads_decision_read.py", "backend/tests/test_mezan_mcp_ai_executive.py"], {}, 0, "true"),
    (["backend/mezan_mcp/gateway.py", "backend/mezan_mcp/ai_ads_authority.py"],
     {"PULL_REQUEST_HEAD_REPOSITORY": "fork/AMASI-SA"}, 1, None),
])
def test_actual_workflow_shell_keeps_legacy_behavior_and_checks_whole_task_pr(
    tmp_path, changed, metadata, exit_code, run_tests,
):
    # Execute the checked-in step with a read-only git test double. No fetch,
    # checkout, database, or provider is used by this regression test.
    bash = (Path("C:/Program Files/Git/bin/bash.exe") if os.name == "nt"
            else Path(shutil.which("bash") or "/missing-bash"))
    assert bash.is_file(), "The workflow regression requires the CI shell."
    workflow = WORKFLOW.read_text(encoding="utf-8")
    body = textwrap.dedent(workflow.split("        run: |\n", 1)[1].split("\n  backend-tests:", 1)[0])
    python = shlex.quote(sys.executable.replace("\\", "/"))
    prefix = f'''python() {{ {python} "$@"; }}
git() {{
  if [[ "$1" == "cat-file" ]]; then return 0; fi
  if [[ "$1" == "diff" && "$2" == "--name-only" ]]; then
    python -c 'import json, os, sys; sys.stdout.buffer.write(b"".join(p.encode()+b"\\0" for p in json.loads(os.environ["TEST_CHANGED_PATHS"])))'
    return $?
  fi
  if [[ "$1" == "diff" && "$2" == "--stat" ]]; then printf 'test diff stat\\n'; return 0; fi
  return 97
}}
'''
    output_file = tmp_path / "output.txt"
    env = dict(os.environ, **task_env())
    env.update(metadata)
    env.update({
        "TEST_CHANGED_PATHS": json.dumps(changed),
        "RUNNER_TEMP": tmp_path.as_posix(),
        "GITHUB_OUTPUT": output_file.as_posix(),
        "GITHUB_STEP_SUMMARY": (tmp_path / "summary.txt").as_posix(),
        "PULL_REQUEST_BASE_SHA": "a" * 40,
        "PULL_REQUEST_HEAD_SHA": "b" * 40,
    })
    shell_script = tmp_path / "scope-guard.sh"
    shell_script.write_text(prefix + body, encoding="utf-8", newline="\n")
    result = subprocess.run([str(bash), "--noprofile", "--norc", shell_script.as_posix()],
                            cwd=ROOT, env=env, capture_output=True, text=True, timeout=15)
    assert result.returncode == exit_code, result.stdout + result.stderr
    output = output_file.read_text() if output_file.exists() else ""
    assert output == (f"run_tests={run_tests}\n" if run_tests else "")


ADS_INTELLIGENCE_PATHS = (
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
)


def ads_intelligence_env():
    return {
        "GITHUB_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_HEAD_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_BASE_REPOSITORY": "AMASI-SA/AMASI-SA",
        "PULL_REQUEST_HEAD_REF": "codex/amasi-ads-intelligence-20261230",
        "PULL_REQUEST_BASE_REF": "hotfix/prod-snap-meta-final",
        "GITHUB_EVENT_NAME": "pull_request",
    }


def test_ads_intelligence_profile_accepts_only_its_fifteen_literal_paths():
    profile = load_profile()
    assert profile.select_profile(ads_intelligence_env()) == "amasi-ads-intelligence-20261230"
    assert profile.ADS_INTELLIGENCE_EVENT_METADATA == ads_intelligence_env()
    assert profile.ADS_INTELLIGENCE_APPROVED_PATHS == frozenset(ADS_INTELLIGENCE_PATHS)
    assert len(profile.ADS_INTELLIGENCE_APPROVED_PATHS) == 15
    assert profile.validate_ads_intelligence_paths(ADS_INTELLIGENCE_PATHS, ads_intelligence_env()) == ADS_INTELLIGENCE_PATHS
    for env in (task_env(), purchase_env(), {}):
        with pytest.raises(profile.ScopeProfileError, match="exact approved"):
            profile.validate_ads_intelligence_paths(ADS_INTELLIGENCE_PATHS, env)
    for validator in (profile.validate_extra_paths, profile.validate_purchase_paths):
        with pytest.raises(profile.ScopeProfileError, match="exact approved"):
            validator(ADS_INTELLIGENCE_PATHS, ads_intelligence_env())


@pytest.mark.parametrize("changed_key,value", [
    ("GITHUB_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_BASE_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ads-intelligence-20261230-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-ads-intelligence-2026123"),
    ("PULL_REQUEST_HEAD_REF", "codex/other-task"),
    ("PULL_REQUEST_BASE_REF", "main"),
    ("PULL_REQUEST_BASE_REF", "hotfix/prod-snap-meta-final-extra"),
    ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("GITHUB_EVENT_NAME", "pull_request_target"),
])
def test_ads_intelligence_profile_rejects_wrong_event_metadata(changed_key, value):
    profile = load_profile()
    env = dict(ads_intelligence_env(), **{changed_key: value})
    assert profile.select_profile(env) == "legacy"
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_ads_intelligence_paths(ADS_INTELLIGENCE_PATHS, env)


@pytest.mark.parametrize("missing", list(ads_intelligence_env()))
def test_ads_intelligence_profile_requires_every_metadata_field(missing):
    profile = load_profile()
    env = ads_intelligence_env()
    env.pop(missing)
    assert profile.select_profile(env) == "legacy"
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_ads_intelligence_paths(ADS_INTELLIGENCE_PATHS, env)


@pytest.mark.parametrize("path", [
    "backend/mezan_mcp/gateway.py",  # Legacy ownership is not a grant here.
    "backend/mezan_mcp/ai_ads_authority.py",  # Original AMASI scope is separate.
    "backend/background_worker_runner.py",
    "backend/campaign_ai_monitor.py",
    "backend/integrations_control_center/snapchat_campaign_publication.py",
    "backend/integrations_control_center/meta_campaign_management.py",
    "backend/integrations_control_center/tiktok_campaign_management.py",
    "backend/orders_db.py",
    "backend/integrations/qoyod/api_client.py",
    "backend/requirements.txt",
    "scripts/production_release_guard.py",
    "release/release-intent-v5.json",
    ".github/workflows/security-gate.yml",
    "backend/mezan_mcp/ads_decision_profit.py",
    "backend/tests/test_mezan_mcp_ads_identity_integrity_extra.py",
    "docs/operations/AMASI-ADS-INTELLIGENCE-20261230/extra.md",
    "docs/operations/AMASI-ADS-INTELLIGENCE-20261230/NATIVE-VERIFICATION-extra.zip",
    "docs/operations/AMASI-ADS-INTELLIGENCE-20261230/NATIVE-VERIFICATION.json",
    "backend/mezan_mcp/*",
    "./backend/mezan_mcp/ads_decision_marketing.py",
    "backend/mezan_mcp/../mezan_mcp/ads_decision_marketing.py",
    "backend//mezan_mcp/ads_decision_marketing.py",
    "backend\\mezan_mcp\\ads_decision_marketing.py",
    "/backend/mezan_mcp/ads_decision_marketing.py",
    "backend/mezan_mcp/ads_decision_marketing.py\n::notice::injected",
    "backend/mezan_mcp/ads_decision_marketing.py\r",
    "backend/mezan_mcp/ads_decision_marketing.py\x00",
])
def test_ads_intelligence_profile_does_not_union_other_profiles_or_adjacent_paths(path):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_ads_intelligence_paths([ADS_INTELLIGENCE_PATHS[0], path], ads_intelligence_env())


@pytest.mark.parametrize("paths", [[], [ADS_INTELLIGENCE_PATHS[0]] * 2, [None], [1]])
def test_ads_intelligence_profile_rejects_empty_duplicate_or_nonliteral_paths(paths):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_ads_intelligence_paths(paths, ads_intelligence_env())


def test_ads_intelligence_cli_checks_nul_paths_and_exact_event(tmp_path):
    paths = tmp_path / "changed.nul"
    paths.write_bytes(b"".join(path.encode() + b"\0" for path in ADS_INTELLIGENCE_PATHS))
    env = dict(os.environ, **ads_intelligence_env())
    command = [sys.executable, str(SCRIPT), "check-ads-intelligence-paths", "--paths-nul", str(paths)]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"ok": True, "profile": "amasi-ads-intelligence-20261230", "validated_paths": 15}
    for raw in (b"no-terminator", b"\0", b"path\0\0", b"\xff\0",
                b"unreviewed\n::notice::injected\0", b"backend/mezan_mcp/gateway.py\0"):
        paths.write_bytes(raw)
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        assert result.returncode == 1
        assert json.loads(result.stdout)["ok"] is False
        assert "\n::notice::" not in result.stdout + result.stderr
    paths.write_bytes(b"".join(path.encode() + b"\0" for path in ADS_INTELLIGENCE_PATHS))
    env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 1


@pytest.mark.parametrize("changed,metadata,exit_code,run_tests", [
    (list(ADS_INTELLIGENCE_PATHS), ads_intelligence_env(), 0, "true"),
    (["backend/mezan_mcp/ads_decision_sources.py"], ads_intelligence_env(), 0, "true"),
    (["docs/operations/AMASI-ADS-INTELLIGENCE-20261230/STATUS.md"], ads_intelligence_env(), 0, "true"),
    (["backend/mezan_mcp/gateway.py"], ads_intelligence_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "backend/mezan_mcp/gateway.py"], ads_intelligence_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "backend/mezan_mcp/ai_ads_authority.py"], ads_intelligence_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "scripts/production_release_guard.py"], ads_intelligence_env(), 1, None),
    (list(ADS_INTELLIGENCE_PATHS), dict(ads_intelligence_env(), PULL_REQUEST_HEAD_REPOSITORY="fork/AMASI-SA"), 1, None),
    (list(ADS_INTELLIGENCE_PATHS), dict(ads_intelligence_env(), GITHUB_EVENT_NAME="workflow_dispatch"), 1, None),
    (list(ADS_INTELLIGENCE_PATHS), dict(ads_intelligence_env(), PULL_REQUEST_HEAD_REF="codex/amasi-ads-intelligence-20261230-extra"), 1, None),
])
def test_ads_intelligence_workflow_checks_its_complete_pr_before_legacy_scope(
    tmp_path, changed, metadata, exit_code, run_tests,
):
    test_actual_workflow_shell_keeps_legacy_behavior_and_checks_whole_task_pr(
        tmp_path, changed, metadata, exit_code, run_tests,
    )


PROFIT_CAMPAIGN_PATHS = (
    'backend/tests/test_mezan_mcp_legacy_cost_breakdown.py',
    'backend/tests/test_mezan_mcp_profit_guard_combination.py',
    'backend/tests/test_mezan_mcp_profit_status_conflicts.py',
    'backend/tests/test_mezan_mcp_refund_execution_counts.py',
    '.github/workflows/ads-auto-sync-5min-v2.yml',
    '.github/workflows/amasi-ai-management.yml',
    '.github/workflows/google-ads-full-management.yml',
    '.github/workflows/snapchat-settings-management-v2.yml',
    'backend/integrations_control_center/ads_auto_sync_scheduler.py',
    'backend/integrations_control_center/google_ads_ai.py',
    'backend/integrations_control_center/google_ads_campaign_builder.py',
    'backend/integrations_control_center/google_ads_management.py',
    'backend/integrations_control_center/google_ads_routes.py',
    'backend/integrations_control_center/google_ads_workspace.py',
    'backend/integrations_control_center/snapchat_decision_outcomes.py',
    'backend/mezan_ai_team_runtime.py',
    'backend/mezan_mcp/ads_decision_marketing.py',
    'backend/mezan_mcp/ads_decision_profit.py',
    'backend/mezan_mcp/ads_decision_sources.py',
    'backend/mezan_mcp/products_write.py',
    'backend/mezan_mcp/snapchat_reporting.py',
    'backend/tests/r246_meta_expected_identities.json',
    'backend/tests/test_amasi_ai_scope_profile.py',
    'backend/tests/test_google_ads_ai.py',
    'backend/tests/test_google_ads_campaign_builder.py',
    'backend/tests/test_google_ads_management.py',
    'backend/tests/test_google_ads_workspace.py',
    'backend/tests/test_meta_dashboard_hourly_canonical_sync.py',
    'backend/tests/test_mezan_budget_catalogue_capacity.py',
    'backend/tests/test_mezan_mcp_ads_decision_marketing.py',
    'backend/tests/test_mezan_mcp_ads_identity_integrity.py',
    'backend/tests/test_mezan_mcp_ads_order_identity_batches.py',
    'backend/tests/test_mezan_mcp_ads_shared_precision.py',
    'backend/tests/test_mezan_mcp_ai_team.py',
    'backend/tests/test_mezan_mcp_products_price_matrix.py',
    'backend/tests/test_mezan_mcp_products_write.py',
    'backend/tests/test_mezan_mcp_profit_accuracy.py',
    'backend/tests/test_mezan_mcp_snapchat_reporting_scope.py',
    'backend/tests/test_snapchat_decision_outcomes_v1.py',
    'frontend/src/components/marketing/GoogleAdsWorkspace.jsx',
    'frontend/src/components/marketing/GoogleAdsWorkspace.test.jsx',
    'frontend/src/components/marketing/GoogleCampaignComposer.jsx',
    'frontend/src/components/marketing/GoogleCampaignComposer.test.jsx',
    'scripts/amasi_ai_scope_profile.py',
    'backend/operational_order_charge_export.py',
    'backend/tests/test_operational_order_charge_payload_encoding.py',
)


def profit_campaign_env():
    return {'GITHUB_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_HEAD_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_BASE_REPOSITORY': 'AMASI-SA/AMASI-SA', 'PULL_REQUEST_HEAD_REF': 'codex/amasi-unified-finance-20270102-me931', 'PULL_REQUEST_BASE_REF': 'hotfix/prod-snap-meta-final', 'GITHUB_EVENT_NAME': 'pull_request'}


def test_profit_campaign_profile_has_only_its_exact_forty_six_paths():
    profile = load_profile()
    env = profit_campaign_env()
    assert profile.select_profile(env) == "amasi-profit-campaign-integration-20261231"
    assert profile.PROFIT_CAMPAIGN_EVENT_METADATA == env
    assert profile.PROFIT_CAMPAIGN_APPROVED_PATHS == frozenset(PROFIT_CAMPAIGN_PATHS)
    assert len(PROFIT_CAMPAIGN_PATHS) == len(set(PROFIT_CAMPAIGN_PATHS)) == 46
    assert "scripts/amasi_ai_scope_profile.py" in PROFIT_CAMPAIGN_PATHS
    assert "backend/tests/test_amasi_ai_scope_profile.py" in PROFIT_CAMPAIGN_PATHS
    assert profile.validate_profit_campaign_paths(PROFIT_CAMPAIGN_PATHS, env) == PROFIT_CAMPAIGN_PATHS


@pytest.mark.parametrize("changed_key,value", [
    ("GITHUB_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_BASE_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-unified-finance-20270102-me931-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-unified-finance-20270102-m891e"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-profit-campaign-integration-20270101-r3-m6c35"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-profit-campaign-integration-20261231"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-unified-finance-20270102-me93"),
    ("PULL_REQUEST_HEAD_REF", "codex/other-task"),
    ("PULL_REQUEST_BASE_REF", "main"),
    ("PULL_REQUEST_BASE_REF", "hotfix/prod-snap-meta-final-extra"),
    ("GITHUB_EVENT_NAME", "push"),
    ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("GITHUB_EVENT_NAME", "pull_request_target"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-profit-campaign-integration-20270102-m891e"),
    ("PULL_REQUEST_HEAD_REF", "codex/charge-payload-cpu-m891e-20270102"),
])
def test_profit_campaign_profile_rejects_wrong_branch_base_repository_or_event(changed_key, value):
    profile = load_profile()
    env = dict(profit_campaign_env(), **{changed_key: value})
    assert profile.select_profile(env) != profile.PROFIT_CAMPAIGN_PROFILE
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_profit_campaign_paths(PROFIT_CAMPAIGN_PATHS, env)


@pytest.mark.parametrize("missing", list(profit_campaign_env()))
def test_profit_campaign_profile_requires_every_metadata_field(missing):
    profile = load_profile()
    env = profit_campaign_env()
    env.pop(missing)
    assert profile.select_profile(env) != profile.PROFIT_CAMPAIGN_PROFILE
    with pytest.raises(profile.ScopeProfileError, match="exact approved"):
        profile.validate_profit_campaign_paths(PROFIT_CAMPAIGN_PATHS, env)


def test_profit_campaign_profile_cannot_borrow_or_lend_another_profile():
    profile = load_profile()
    for env, expected in (
        (task_env(), profile.TASK_PROFILE),
        (purchase_env(), profile.PURCHASE_PROFILE),
        (ads_intelligence_env(), profile.ADS_INTELLIGENCE_PROFILE),
        ({}, profile.LEGACY_PROFILE),
    ):
        assert profile.select_profile(env) == expected
        with pytest.raises(profile.ScopeProfileError, match="exact approved"):
            profile.validate_profit_campaign_paths(PROFIT_CAMPAIGN_PATHS, env)
    for validator in (
        profile.validate_extra_paths, profile.validate_purchase_paths,
        profile.validate_ads_intelligence_paths,
    ):
        with pytest.raises(profile.ScopeProfileError, match="exact approved"):
            validator(PROFIT_CAMPAIGN_PATHS, profit_campaign_env())


@pytest.mark.parametrize("paths", [
    [], [PROFIT_CAMPAIGN_PATHS[0]] * 2, [None], [1],
    [PROFIT_CAMPAIGN_PATHS[0]] * 4097,
])
def test_profit_campaign_profile_refuses_empty_duplicate_nonliteral_or_over_cap(paths):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_profit_campaign_paths(paths, profit_campaign_env())


@pytest.mark.parametrize("path", [
    './backend/mezan_mcp/ads_decision_marketing.py',
    '.env',
    '.github/workflows/g47-focused-integration.yml',
    '.github/workflows/mezan-mcp-gateway-tests.yml',
    '.github/workflows/operational-balance-web.yml',
    '.github/workflows/security-gate.yml',
    '/backend/mezan_mcp/ads_decision_marketing.py',
    'AGENTS.md',
    'backend/.env',
    'backend//mezan_mcp/ads_decision_marketing.py',
    'backend/accounting_atomic.py',
    'backend/background_worker_runner.py',
    'backend/campaign_ai_monitor.py',
    'backend/dashboard_operational_statement_fees.py',
    'backend/integrations_control_center/meta_campaign_management.py',
    'backend/integrations_control_center/snapchat_campaign_publication.py',
    'backend/integrations_control_center/tiktok_campaign_management.py',
    'backend/mezan_mcp/*',
    'backend/mezan_mcp/../mezan_mcp/ads_decision_marketing.py',
    'backend/mezan_mcp/ads_decision_marketing.py\x00',
    'backend/mezan_mcp/ads_decision_marketing.py\n::notice::injected',
    'backend/mezan_mcp/ads_decision_marketing.py\r',
    'backend/mezan_mcp/ads_decision_marketing_extra.py',
    'backend/mezan_mcp/ai_ads_authority.py',
    'backend/mezan_mcp/gateway.py',
    'backend/mezan_mcp/inventory_evidence_read.py',
    'backend/mezan_mcp/inventory_read.py',
    'backend/mongo_transaction_retry.py',
    'backend/operational_atomic.py',
    'backend/release_identity.py',
    'backend/release_protocol_v5.py',
    'backend/requirements.txt',
    'backend/tests/test_customer_return_restock.py',
    'backend/tests/test_dashboard_operational_statement_fees.py',
    'backend/tests/test_dashboard_statement_payment_fees.py',
    'backend/tests/test_g47_operational_boundary.py',
    'backend/tests/test_mezan_mcp_ai_ads_authority.py',
    'backend/tests/test_mezan_mcp_inventory_snapshot.py',
    'backend/tests/test_mezan_mcp_profit_accuracy_extra.py',
    'backend/tests/test_mezan_mcp_legacy_cost_breakdown_extra.py',
    'backend/tests/test_mezan_mcp_profit_guard_combination_extra.py',
    'backend/tests/test_mezan_mcp_profit_status_conflicts_extra.py',
    'backend/tests/test_mezan_mcp_refund_execution_counts_extra.py',
    'backend/tests/test_operational_balance_cost_source_diagnostics.py',
    'backend/tests/test_operational_order_charge_export.py',
    'backend/tests/test_paid_bundle_files.py',
    'backend\\mezan_mcp\\ads_decision_marketing.py',
    'docs/operations/AMASI-ADS-INTELLIGENCE-20261230/NATIVE-VERIFICATION.zip',
    'docs/operations/AMASI-ADS-INTELLIGENCE-20261230/STATUS.md',
    'docs/operations/AMASI-PROFIT-ACCURACY-20261230/STATUS.json',
    'frontend/package.json',
    'frontend/yarn.lock',
    'release/release-intent-v5.json',
    'scripts/emergent_deployment_adapter.py',
    'scripts/production_release_guard.py',
    'backend/operational_order_charge_export_extra.py',
    'backend/tests/test_operational_order_charge_payload_encoding_extra.py',
])
def test_profit_campaign_profile_rejects_undeclared_release_financial_worker_or_adjacent_path(path):
    profile = load_profile()
    with pytest.raises(profile.ScopeProfileError):
        profile.validate_profit_campaign_paths([PROFIT_CAMPAIGN_PATHS[0], path], profit_campaign_env())


def test_profit_campaign_cli_uses_original_nul_parser_and_exact_pull_request_identity(tmp_path):
    paths = tmp_path / "integration-changed.nul"
    valid = b"".join(path.encode() + b"\0" for path in PROFIT_CAMPAIGN_PATHS)
    paths.write_bytes(valid)
    env = dict(os.environ, **profit_campaign_env())
    command = [sys.executable, str(SCRIPT), "check-profit-campaign-paths", "--paths-nul", str(paths)]
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {
        "ok": True, "profile": "amasi-profit-campaign-integration-20261231", "validated_paths": 46,
    }
    for raw in (b"no-terminator", b"\0", b"path\0\0", b"\xff\0",
                b"backend/.env\0", valid + valid,
                b"backend/mezan_mcp/ads_decision_marketing.py\n::notice::injected\0"):
        paths.write_bytes(raw)
        result = subprocess.run(command, env=env, capture_output=True, text=True)
        assert result.returncode == 1
        assert json.loads(result.stdout)["ok"] is False
        assert "\n::notice::" not in result.stdout + result.stderr
    paths.write_bytes(valid)
    env["GITHUB_EVENT_NAME"] = "workflow_dispatch"
    result = subprocess.run(command, env=env, capture_output=True, text=True)
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("changed,metadata,exit_code,run_tests", [
    (list(PROFIT_CAMPAIGN_PATHS), profit_campaign_env(), 0, "true"),
    (['backend/tests/test_mezan_mcp_legacy_cost_breakdown.py', 'backend/tests/test_mezan_mcp_profit_guard_combination.py', 'backend/tests/test_mezan_mcp_profit_status_conflicts.py', 'backend/tests/test_mezan_mcp_refund_execution_counts.py'], profit_campaign_env(), 0, "true"),
    (["backend/mezan_mcp/ads_decision_profit.py"], profit_campaign_env(), 0, "true"),
    (["scripts/amasi_ai_scope_profile.py"], profit_campaign_env(), 0, "true"),
    (list(PROFIT_CAMPAIGN_PATHS) + ["backend/orders_db.py"], profit_campaign_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "scripts/production_release_guard.py"],
     profit_campaign_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "backend/operational_atomic.py"],
     profit_campaign_env(), 1, None),
    (["backend/mezan_mcp/snapchat_reporting.py", "backend/.env"], profit_campaign_env(), 1, None),
    (["docs/operations/AMASI-ADS-INTELLIGENCE-20261230/STATUS.md"],
     profit_campaign_env(), 1, None),
    (list(PROFIT_CAMPAIGN_PATHS),
     dict(profit_campaign_env(), PULL_REQUEST_HEAD_REF="codex/amasi-unified-finance-20270102-me931-extra"),
     1, None),
    (list(PROFIT_CAMPAIGN_PATHS),
     dict(profit_campaign_env(), PULL_REQUEST_HEAD_REF="codex/amasi-unified-finance-20270102-m891e"),
     1, None),
    (list(PROFIT_CAMPAIGN_PATHS),
     dict(profit_campaign_env(), PULL_REQUEST_HEAD_REF="codex/amasi-profit-campaign-integration-20270101-r3-m6c35"),
     1, None),
    (list(PROFIT_CAMPAIGN_PATHS), dict(profit_campaign_env(), GITHUB_EVENT_NAME="push"), 1, None),
    (list(PROFIT_CAMPAIGN_PATHS), dict(profit_campaign_env(), GITHUB_EVENT_NAME="workflow_dispatch"), 1, None),
    (list(PROFIT_CAMPAIGN_PATHS), dict(profit_campaign_env(), PULL_REQUEST_BASE_REF="main"), 1, None),
    (["backend/operational_order_charge_export.py", "backend/tests/test_operational_order_charge_payload_encoding.py"], profit_campaign_env(), 0, "true"),
    (list(PROFIT_CAMPAIGN_PATHS),
     dict(profit_campaign_env(), PULL_REQUEST_HEAD_REF="codex/amasi-profit-campaign-integration-20270102-m891e"), 1, None),
    (list(PROFIT_CAMPAIGN_PATHS),
     dict(profit_campaign_env(), PULL_REQUEST_HEAD_REF="codex/charge-payload-cpu-m891e-20270102"), 1, None),
])
def test_profit_campaign_workflow_checks_complete_scope_without_legacy_or_profile_union(
    tmp_path, changed, metadata, exit_code, run_tests,
):
    test_actual_workflow_shell_keeps_legacy_behavior_and_checks_whole_task_pr(
        tmp_path, changed, metadata, exit_code, run_tests,
    )


# These fixtures exercise real local Git P->J->A->B with the actual data
# verifier. They do not mock a verifier result, build, DB, provider, lease or UI.
# Their minimal intent fixtures prove the scope/Git envelope only; original
# Readiness remains responsible for the complete artifact/runtime identity.
def _profit_scope_git(root, *args):
    result = subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True,
        env=dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1", GIT_TERMINAL_PROMPT="0"),
    )
    return result.stdout.strip()


def _profit_scope_commit_intent(case, payload, message="intent update"):
    (case["root"] / "release/release-intent-v5.json").write_text(json.dumps(payload), encoding="utf-8")
    _profit_scope_git(case["root"], "add", "release/release-intent-v5.json")
    _profit_scope_git(case["root"], "commit", "-qm", message)
    case["head"] = _profit_scope_git(case["root"], "rev-parse", "HEAD")
    case["payload"] = payload


@pytest.fixture
def profit_campaign_git_factory(tmp_path):
    from scripts import emergent_deployment_adapter as adapter
    from unittest.mock import patch
    count = 0

    def create(*, touched_then_reverted=False, previous_bad=None, previous_schema=2):
        nonlocal count
        count += 1
        root = tmp_path / ("git-pair-" + str(count))
        root.mkdir()
        _profit_scope_git(root, "init", "-q")
        _profit_scope_git(root, "config", "user.name", "Synthetic Scope")
        _profit_scope_git(root, "config", "user.email", "scope@example.test")
        _profit_scope_git(root, "config", "core.autocrlf", "false")
        for path in PROFIT_CAMPAIGN_PATHS:
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("baseline P\n", encoding="utf-8")
        # Helper code is tracked unchanged in P, never sourced from build output.
        for path in ("scripts/emergent_deployment_adapter.py", "backend/release_protocol_v5.py",
                     "backend/frontend_build_identity.py"):
            target = root / path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes((ROOT / path).read_bytes())
        (root / "scripts/__init__.py").write_text("", encoding="utf-8")
        (root / ".gitignore").write_text("frontend/build/\nbackend/release_identity.json\n__pycache__/\n", encoding="utf-8")
        _profit_scope_git(root, "add", ".")
        _profit_scope_git(root, "commit", "-qm", "synthetic source P")
        previous = _profit_scope_git(root, "rev-parse", "HEAD")
        prior_keys = (set(adapter.INTENT_KEYS) - {"source_base_git_sha", "backend_runtime_source", "release_control_source"}
                      if previous_schema == 1 else set(adapter.INTENT_KEYS))
        prior = {key: None for key in prior_keys}
        prior.update(schema_version=previous_schema, kind=adapter.INTENT_KIND, protocol_version=5,
                     source_git_sha=previous, branch="hotfix/prod-snap-meta-final",
                     runtime_identity={"source_git_sha": previous, "branch": "hotfix/prod-snap-meta-final",
                                       "protocol_version": 5, "release_id": "rg5-" + "0" * 64})
        if previous_bad == "branch":
            prior["branch"] = "other"
        elif previous_bad == "runtime_source":
            prior["runtime_identity"]["source_git_sha"] = "f" * 40
        elif previous_bad == "schema_bool":
            prior["schema_version"] = True
        path = root / "release/release-intent-v5.json"
        path.parent.mkdir()
        path.write_text(json.dumps(prior), encoding="utf-8")
        _profit_scope_git(root, "add", "release/release-intent-v5.json")
        _profit_scope_git(root, "commit", "-qm", "synthetic prior intent J")
        source_base = _profit_scope_git(root, "rev-parse", "HEAD")
        _profit_scope_git(root, "update-ref", "refs/remotes/origin/hotfix/prod-snap-meta-final", source_base)
        if touched_then_reverted:
            original = path.read_bytes()
            path.write_bytes(original + b" ")
            _profit_scope_git(root, "commit", "-qam", "intent touch before A")
            path.write_bytes(original)
            _profit_scope_git(root, "commit", "-qam", "intent revert before A")
        for relative in PROFIT_CAMPAIGN_PATHS:
            target = root / relative
            if relative in ("scripts/amasi_ai_scope_profile.py", ".github/workflows/snapchat-settings-management-v2.yml"):
                target.write_bytes((ROOT / relative).read_bytes())
            else:
                target.write_text("source A " + relative + "\n", encoding="utf-8")
        _profit_scope_git(root, "add", ".")
        _profit_scope_git(root, "commit", "-qm", "synthetic full46 source A")
        source = _profit_scope_git(root, "rev-parse", "HEAD")
        payload = {key: None for key in adapter.INTENT_KEYS}
        with patch.object(adapter, "REPO_ROOT", root):
            backend = adapter._git_source_manifest(scope=adapter.BACKEND_RUNTIME_SOURCE_SCOPE,
                                                   source_git_sha=source, source_base_git_sha=source_base)
            control = adapter._git_source_manifest(scope=adapter.RELEASE_CONTROL_SOURCE_SCOPE,
                                                   source_git_sha=source, source_base_git_sha=source_base)
        payload.update(schema_version=2, kind=adapter.INTENT_KIND, protocol_version=5,
                       source_git_sha=source, source_base_git_sha=source_base,
                       branch="hotfix/prod-snap-meta-final", backend_runtime_source=backend,
                       release_control_source=control,
                       runtime_identity={"source_git_sha": source, "source_base_git_sha": source_base,
                                         "branch": "hotfix/prod-snap-meta-final", "protocol_version": 5,
                                         "release_id": "rg5-" + "1" * 64})
        case = {"root": root, "base": source_base, "source": source, "previous": previous,
                "paths": sorted((*PROFIT_CAMPAIGN_PATHS, "release/release-intent-v5.json"))}
        _profit_scope_commit_intent(case, payload, "synthetic intent-only B")
        # Deliberately invalid ignored build/identity sentinels must be irrelevant.
        sentinel = root / "frontend/build/build-meta.json"
        sentinel.parent.mkdir(parents=True, exist_ok=True)
        sentinel.write_text("IGNORED-NOT-AN-INPUT", encoding="utf-8")
        (root / "backend/release_identity.json").write_text("IGNORED-NOT-AN-INPUT", encoding="utf-8")
        return case
    return create


def _profit_scope_cli(case, tmp_path, *, changed=None, metadata=None):
    paths = tmp_path / "deployment-claims.nul"
    claims = case["paths"] if changed is None else changed
    paths.write_bytes(b"".join(path.encode("utf-8") + b"\0" for path in claims))
    env = dict(os.environ, **profit_campaign_env(), PULL_REQUEST_BASE_SHA=case["base"],
               PULL_REQUEST_HEAD_SHA=case["head"])
    env.update(metadata or {})
    return subprocess.run(
        [sys.executable, "-B", str(case["root"] / "scripts/amasi_ai_scope_profile.py"),
         "check-profit-campaign-deployment-paths", "--paths-nul", str(paths)],
        cwd=case["root"], env=env, capture_output=True, text=True, timeout=60,
    )


@pytest.mark.parametrize("previous_schema", [1, 2])
def test_profit_deployment_real_git_accepts_exact47_without_ignored_inputs_or_writes(
    profit_campaign_git_factory, tmp_path, previous_schema,
):
    case = profit_campaign_git_factory(previous_schema=previous_schema)
    root = case["root"]
    index = (root / ".git/index").read_bytes()
    sentinel = (root / "frontend/build/build-meta.json").read_bytes()
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(result.stdout) == {"ok": True, "profile": "amasi-profit-campaign-integration-20261231", "validated_paths": 47}
    assert (root / ".git/index").read_bytes() == index
    assert (root / "frontend/build/build-meta.json").read_bytes() == sentinel
    assert (root / "backend/release_identity.json").read_text() == "IGNORED-NOT-AN-INPUT"
    assert not (root / ".git/mezan-production-release.lock").exists()
    profile = load_profile()
    assert len(profile.PROFIT_CAMPAIGN_APPROVED_PATHS) == 46
    assert "release/release-intent-v5.json" not in profile.PROFIT_CAMPAIGN_APPROVED_PATHS


def test_profit_deployment_accepts_only_tree_equivalent_actual_pr_merge(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory()
    _profit_scope_git(case["root"], "checkout", "-qb", "synthetic-pr-merge", case["base"])
    _profit_scope_git(case["root"], "merge", "--no-ff", "-qm", "synthetic PR merge", case["head"])
    assert _profit_scope_git(case["root"], "rev-parse", "HEAD") != case["head"]
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 0, result.stdout + result.stderr


@pytest.mark.parametrize("field,value", [
    ("schema_version", 1), ("schema_version", True), ("protocol_version", 4), ("protocol_version", True),
    ("branch", "main"), ("runtime_identity.branch", "other"),
    ("runtime_identity.source_git_sha", "f" * 40), ("runtime_identity.source_base_git_sha", "f" * 40),
])
def test_profit_deployment_rejects_invalid_tracked_v5_metadata(
    profit_campaign_git_factory, tmp_path, field, value,
):
    case = profit_campaign_git_factory()
    payload = json.loads(json.dumps(case["payload"]))
    if "." in field:
        parent, key = field.split(".")
        payload[parent][key] = value
    else:
        payload[field] = value
    _profit_scope_commit_intent(case, payload)
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("scope", ["backend_runtime_source", "release_control_source"])
def test_profit_deployment_reuses_real_verifier_to_reject_git_manifest_tampering(
    profit_campaign_git_factory, tmp_path, scope,
):
    case = profit_campaign_git_factory()
    payload = json.loads(json.dumps(case["payload"]))
    payload[scope]["source_root_tree_oid"] = "f" * 40
    _profit_scope_commit_intent(case, payload)
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Git-only v5 verification" in json.loads(result.stdout)["error"]


def test_profit_deployment_rejects_allowed_source_change_after_A(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory()
    target = case["root"] / "backend/mezan_mcp/ads_decision_profit.py"
    target.write_text("post-A change in an otherwise allowed source path\n", encoding="utf-8")
    _profit_scope_git(case["root"], "commit", "-qam", "source mutation after A")
    case["head"] = _profit_scope_git(case["root"], "rev-parse", "HEAD")
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Git-only v5 verification" in json.loads(result.stdout)["error"]


def test_profit_deployment_rejects_intent_touch_and_revert_in_full_history(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory(touched_then_reverted=True)
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Git-only v5 verification" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("bad", ["branch", "runtime_source", "schema_bool"])
def test_profit_deployment_rejects_invalid_prior_J_envelope(
    profit_campaign_git_factory, tmp_path, bad,
):
    case = profit_campaign_git_factory(previous_bad=bad)
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("changed_key,value", [
    ("PULL_REQUEST_HEAD_REPOSITORY", "fork/AMASI-SA"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-unified-finance-20270102-me931-extra"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-unified-finance-20270102-m891e"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-profit-campaign-integration-20270101-r3-m6c35"),
    ("PULL_REQUEST_BASE_REF", "main"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
    ("PULL_REQUEST_HEAD_SHA", "not-a-sha"),
    ("PULL_REQUEST_HEAD_REF", "codex/amasi-profit-campaign-integration-20270102-m891e"),
    ("PULL_REQUEST_HEAD_REF", "codex/charge-payload-cpu-m891e-20270102"),
])
def test_profit_deployment_rejects_false_event_metadata_despite_proof_flags(
    profit_campaign_git_factory, tmp_path, changed_key, value,
):
    case = profit_campaign_git_factory()
    result = _profit_scope_cli(case, tmp_path, metadata={changed_key: value, "REVIEWED_B": "true", "MEZAN_RELEASE_USE_REVIEWED_INTENT": "1"})
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False


@pytest.mark.parametrize("claim", ["drop_intent", "drop_source", "add_unapproved"])
def test_profit_deployment_rejects_incomplete_or_expanded_full_PR_claims(
    profit_campaign_git_factory, tmp_path, claim,
):
    case = profit_campaign_git_factory()
    changed = list(case["paths"])
    if claim == "drop_intent":
        changed.remove("release/release-intent-v5.json")
    elif claim == "drop_source":
        changed.remove("backend/mezan_mcp/ads_decision_profit.py")
    else:
        changed.append("backend/orders_db.py")
    result = _profit_scope_cli(case, tmp_path, changed=changed)
    assert result.returncode == 1
    assert json.loads(result.stdout)["ok"] is False


def test_profit_deployment_rejects_forged_head_and_stale_fetched_base(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory()
    result = _profit_scope_cli(case, tmp_path, metadata={"PULL_REQUEST_HEAD_SHA": case["source"]})
    assert result.returncode == 1
    _profit_scope_git(case["root"], "update-ref", "refs/remotes/origin/hotfix/prod-snap-meta-final", case["previous"])
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "fetched production" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("kind", ["merge_tree", "foreign_parent"])
def test_profit_deployment_rejects_non_equivalent_merge_or_foreign_checkout(
    profit_campaign_git_factory, tmp_path, kind,
):
    case = profit_campaign_git_factory()
    if kind == "merge_tree":
        _profit_scope_git(case["root"], "checkout", "-qb", "bad-pr-merge", case["base"])
        _profit_scope_git(case["root"], "merge", "--no-ff", "-qm", "synthetic PR merge", case["head"])
        (case["root"] / "backend/mezan_mcp/ads_decision_profit.py").write_text("foreign source\n", encoding="utf-8")
        _profit_scope_git(case["root"], "commit", "--amend", "-qam", "non-equivalent two-parent merge")
    else:
        _profit_scope_git(case["root"], "commit", "--allow-empty", "-qm", "same tree with foreign parent relation")
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Checkout" in json.loads(result.stdout)["error"]


def test_profit_deployment_rejects_dirty_tracked_intent_without_reading_local_proof(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory()
    (case["root"] / "release/release-intent-v5.json").write_text("{}", encoding="utf-8")
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Tracked checkout changes" in json.loads(result.stdout)["error"]


def test_profit_deployment_rejects_duplicate_tracked_JSON_fields(
    profit_campaign_git_factory, tmp_path,
):
    case = profit_campaign_git_factory()
    path = case["root"] / "release/release-intent-v5.json"
    text = path.read_text()
    path.write_text('{"schema_version": 2,' + text[1:], encoding="utf-8")
    _profit_scope_git(case["root"], "commit", "-qam", "duplicate intent field")
    case["head"] = _profit_scope_git(case["root"], "rev-parse", "HEAD")
    result = _profit_scope_cli(case, tmp_path)
    assert result.returncode == 1
    assert "Duplicate field" in json.loads(result.stdout)["error"]


@pytest.mark.parametrize("invalid_manifest", [False, True])
def test_profit_deployment_actual_workflow_routes_all47_and_forces_original_suites(
    profit_campaign_git_factory, tmp_path, invalid_manifest,
):
    case = profit_campaign_git_factory()
    if invalid_manifest:
        payload = json.loads(json.dumps(case["payload"]))
        payload["release_control_source"]["source_root_tree_oid"] = "f" * 40
        _profit_scope_commit_intent(case, payload)
    bash = (Path("C:/Program Files/Git/bin/bash.exe") if os.name == "nt"
            else Path(shutil.which("bash") or "/missing-bash"))
    assert bash.is_file(), "The complete workflow scope regression requires its CI shell."
    body = textwrap.dedent(WORKFLOW.read_text().split("        run: |\n", 1)[1].split("\n  backend-tests:", 1)[0])
    python = shlex.quote(sys.executable.replace("\\", "/"))
    script = tmp_path / "real-git-workflow.sh"
    script.write_text('python() { ' + python + ' "$@"; }\n' + body, encoding="utf-8", newline="\n")
    output = tmp_path / "real-git-output.txt"
    env = dict(os.environ, **profit_campaign_env(), PULL_REQUEST_BASE_SHA=case["base"],
               PULL_REQUEST_HEAD_SHA=case["head"], RUNNER_TEMP=tmp_path.as_posix(),
               GITHUB_OUTPUT=output.as_posix(), GITHUB_STEP_SUMMARY=(tmp_path / "summary.txt").as_posix())
    result = subprocess.run([str(bash), "--noprofile", "--norc", script.as_posix()],
                            cwd=case["root"], env=env, capture_output=True, text=True, timeout=60)
    if invalid_manifest:
        assert result.returncode != 0
        assert not output.exists() or output.read_text() == ""
    else:
        assert result.returncode == 0, result.stdout + result.stderr
        assert output.read_text() == "run_tests=true\n"
        assert "validated_paths\": 47" in result.stdout
