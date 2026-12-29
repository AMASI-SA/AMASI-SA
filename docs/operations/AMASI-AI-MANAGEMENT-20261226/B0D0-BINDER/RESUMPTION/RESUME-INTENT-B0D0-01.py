"""Resume the unexecuted intent write after verified no-write sparse import failure."""
from pathlib import Path
import hashlib
import json
import re
import subprocess
import sys

sys.dont_write_bytecode = True
checkout = Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-b0d-intent-freeze\AMASI-SA')
evidence = Path(__file__).resolve().parent
if not __debug__:
    raise RuntimeError('Assertion-enabled Python is required')
if (evidence / 'FREEZE-COMMANDS.json').exists() or (evidence / 'ROOT-FROZEN-B-INPUTS.json').exists():
    raise RuntimeError('A prior freeze attempt exists; inspect retained evidence without blind rerun')
candidate = Path(r'D:\CodexTaskEvidence\AMASI\UNIFIED_B0D0_CI_20261229\metadata_capture_ff\candidate-early\candidate-source.json')
source = 'b0d0f8e57cbf71ea7f3e5a8204b8767d7eb2f182'
base = '0c42a172cc85eda26e1781b50dbaebfd19d5176d'
branch = 'codex/amasi-b0d-intent-freeze'
runtime_id = 'rg5-aaa12e7b07837829e465e6ac0b8bbb4cef19bfcccd135a8474141e7cea5a286c'
candidate_digest = 'e30a67d96eb0eae266be8794c5e8e8527db3bee107603b2141011959ad440c21'
prior = Path(r'D:\CodexTaskEvidence\AMASI\B0D0_INTENT_FREEZE_PREPARATION_20261229\root')
resume_ready = json.loads((evidence / 'RESUMPTION-READY-01.json').read_bytes())
assert resume_ready['state'] == 'VERIFIED_NO_WRITE_IMPORT_RECOVERY_READY_FOR_ROOT_RESUMPTION'
assert resume_ready['source'] == source and resume_ready['base'] == base
assert resume_ready['original_program_consumed_no_rerun'] is True
assert resume_ready['original_outcome_sha256'] == '28751cdf6b8731f2fefbe60637cb5550d99e9ed45f174e3fbc7052ea4cf14dd8'
assert resume_ready['original_journal_sha256'] == 'cd6ded0343dd53491fa5e1704ff15a09a8ef5fc6b1029e5847872bade12aa3a5'
assert resume_ready['pure_helper_smoke_sha256'] == '00e73c9fa78c5fb134f1c0eeb5c3524a896270709b5439142ddcf9079eb11704'
assert hashlib.sha256((prior / 'ATTEMPT01-OUTCOME.json').read_bytes()).hexdigest() == resume_ready['original_outcome_sha256']
assert hashlib.sha256((prior / 'FREEZE-COMMANDS.json').read_bytes()).hexdigest() == resume_ready['original_journal_sha256']
prior_commands = json.loads((prior / 'FREEZE-COMMANDS.json').read_bytes())
assert len(prior_commands) == 11 and all(row['exit_code'] == 0 for row in prior_commands)
assert json.loads((prior / 'ATTEMPT01-OUTCOME.json').read_bytes())['intent_write_commit_push_or_B_reached'] is False
assert not (prior / 'ROOT-FROZEN-B-INPUTS.json').exists()
assert not (prior / 'inputs/CANONICAL-SOURCE-CI-CANDIDATE-B0D0.json').exists()
smoke_path = Path(r'D:\CodexTaskEvidence\AMASI\B0D0_BINDER_IMPORT_RECOVERY_20261229\root\RESULT.json')
assert hashlib.sha256(smoke_path.read_bytes()).hexdigest() == resume_ready['pure_helper_smoke_sha256']
smoke_receipt = json.loads(smoke_path.read_bytes())
assert smoke_receipt['source'] == source and smoke_receipt['source_clean_before_after'] is True
assert smoke_receipt['pure_origin_and_RG_assertions_pass'] is True
assert smoke_receipt['audited_network_process_or_write_denials'] == []
assert len(smoke_receipt['actual_source_module_witnesses']) == 3
for witness in smoke_receipt['actual_source_module_witnesses']:
    target = checkout / witness['path']
    assert not target.is_symlink() and target.is_file()
    assert hashlib.sha256(target.read_bytes()).hexdigest() == witness['sha256']
assert hashlib.sha256((evidence / 'SOURCE-GATES-CLOSED-RECEIPT.json').read_bytes()).hexdigest() == 'f9727fa94467e0d578bb903b9c87075815ea4ea98c8a32b44c3ad84a6bec58ce'

gates = json.loads((evidence / 'SOURCE-GATES-CLOSED-RECEIPT.json').read_bytes())
assert gates['state'] == 'CURRENT_SOURCE_GATES_CLOSED_APPROVED_TO_FREEZE_B'
assert gates['source'] == source and gates['base'] == base
assert gates['required_contexts_success'] == 4
assert gates['source_ci_failed_workflows'] == gates['source_ci_unresolved_workflows'] == 0
assert gates['source_ci_workflow_total'] == gates['original_source_workflows_success'] + gates['source_ci_original_skipped_workflows']
assert gates['original_source_workflows_success'] > 0
assert gates['source_ci_workflow_total'] == 23
assert gates['G47_parent_testcases'] == 404 and gates['G47_failure_error_skipped'] == 0
assert gates['G47_financial_native16'] == 16 and gates['G47_protocol29'] == 29
assert gates['G47_required_nine_exact_once'] is True and gates['G47_original_parallel_exact_once_pass'] is True
assert gates['MZ2_native_financial16'] == 16
assert gates['candidate_independent_review_sha256'] == '26da7777aa82e76b41fdc05a3cf3f7f31943d26fe5dafa7e850cf6ec284ab8a0'
assert gates['composition_independent_review_sha256'] == '60481874433afe6d01258cd66457a193b3d7a9500607e5e1d56dc6d4aed3b49f'
assert gates['repair_semantic_review_sha256'] == '603842a70e462b0795a751af55d6cd8aa4f05d1b6c9e18ffb41033ec3ca8ecc5'
assert gates['literal_current_source_local_pytest_claim'] is False
for name in ['source_ci_original_packet_sha256', 'source_ci_independent_review_sha256', 'candidate_independent_review_sha256', 'composition_independent_review_sha256', 'repair_semantic_review_sha256']:
    assert re.fullmatch(r'[0-9a-f]{64}', gates[name]), name
raw = candidate.read_bytes()
assert len(raw) == 1796716 and hashlib.sha256(raw).hexdigest() == candidate_digest
payload = json.loads(raw)
assert type(payload['protocol_version']) is int and payload['protocol_version'] == 5
assert payload['schema_version'] == 2 and payload['kind'] == 'mezan_emergent_release_intent_v1'
for key, expected in [('source_git_sha', source), ('source_base_git_sha', base), ('branch', 'hotfix/prod-snap-meta-final')]:
    assert payload[key] == expected and payload['runtime_identity'][key] == expected, key

commands = []
def git(*args, binary=False):
    result = subprocess.run(['git', '-c', 'core.autocrlf=false', '-c', 'core.longpaths=true', '-C', str(checkout), *args], capture_output=True)
    index = len(commands) + 1
    row = {'argv': list(args), 'exit_code': result.returncode}
    for name, data in [('stdout', result.stdout), ('stderr', result.stderr)]:
        filename = f'freeze-{index:02d}.{name}'
        (evidence / filename).write_bytes(data)
        row[name] = {'path': filename, 'bytes': len(data), 'sha256': hashlib.sha256(data).hexdigest()}
    commands.append(row)
    (evidence / 'FREEZE-COMMANDS.json').write_bytes((json.dumps(commands, indent=2) + '\n').encode())
    assert result.returncode == 0, 'Original Git failure streams retained'
    return result.stdout if binary else result.stdout.decode().strip()

assert git('rev-parse', 'HEAD') == source
assert git('rev-parse', 'HEAD^{tree}') == '6535c08a3c98ec72c896b7c0c178732ef4673188'
assert git('show', '-s', '--format=%P', source) == base
assert git('branch', '--show-current') == branch
assert git('status', '--porcelain') == ''
git('fetch', '--no-tags', 'origin', 'refs/heads/hotfix/prod-snap-meta-final:refs/remotes/origin/hotfix/prod-snap-meta-final')
assert git('rev-parse', 'origin/hotfix/prod-snap-meta-final') == git('rev-parse', 'FETCH_HEAD') == base
assert git('ls-remote', '--exit-code', 'origin', 'refs/heads/hotfix/prod-snap-meta-final').split()[0] == base
intent_path = 'release/release-intent-v5.json'
assert git('rev-parse', source + ':' + intent_path) == git('rev-parse', base + ':' + intent_path)

# Invoke repository helpers only after the checkout and fresh origin are bound.
# Python -B prevents writes; it is not a source-only import assertion.
sys.path.insert(0, str(checkout))
sys.path.insert(0, str(checkout / 'backend'))
from release_protocol_v5 import deterministic_release_id
from scripts.emergent_deployment_adapter import _reviewed_client_environment, _assert_client_environment_binding

reviewed = _reviewed_client_environment(payload['client_environment'])
_assert_client_environment_binding(reviewed=reviewed, frontend_build=payload['frontend_build'])
assert deterministic_release_id(payload['runtime_identity']) == payload['runtime_identity']['release_id'] == runtime_id

(evidence / 'inputs').mkdir(exist_ok=True)
(evidence / 'inputs/CANONICAL-SOURCE-CI-CANDIDATE-B0D0.json').write_bytes(raw)
(checkout / intent_path).write_bytes(raw)
assert git('diff', '--name-only').splitlines() == [intent_path]
git('diff', '--check')
git('add', '--', intent_path)
git('commit', '-m', 'release: freeze AMASI management intent for source b0d0f8e')
head = git('rev-parse', 'HEAD')
assert git('show', '-s', '--format=%P', head) == source
assert git('diff', '--name-only', source, head).splitlines() == [intent_path]
assert git('show', head + ':' + intent_path, binary=True) == raw
assert git('status', '--porcelain') == ''
git('push', 'origin', 'HEAD:refs/heads/' + branch)
assert git('ls-remote', '--exit-code', 'origin', 'refs/heads/' + branch).split()[0] == head
record = {
    'state': 'B_WIP_FOR_CURRENT_BCI_HOST_AND_NATIVE_NOT_PUBLICATION_READY',
    'original_binder_attempt01_exit1_retained_not_rerun': True,
    'distinct_resumption_after_exact_sparse_dependency_smoke': True,
    'resumption_ready': resume_ready,
    'source_A': source, 'base': base, 'source_tree': '6535c08a3c98ec72c896b7c0c178732ef4673188',
    'intent_B': head, 'intent_B_tree': git('rev-parse', 'HEAD^{tree}'), 'B_sole_parent': source,
    'B_changed_paths': [intent_path], 'candidate_bytes': len(raw), 'candidate_sha256': candidate_digest,
    'runtime_release_id': runtime_id, 'source_CI_artifact': 18111413498,
    'source_CI_run': 52443927259, 'closed_source_gates': gates,
    'original_pure_client_environment_helpers_pass': True, 'runtime_id_rederived': True,
    'full_local_NTFS_loader_claim': False, 'exact_bytes_without_JSON_rewrite': True,
    'production_Code_or_guard_mutation': False, 'new_lease_or_publish_or_activation': False,
    'owner_publication_authorization': 'NOT_REQUESTED',
    'literal_current_source_local_pytest_claim': False,
    'native_financial16_and_G47_protocol29_current_CI': True,
    'source_CI_job': 162233516384
}
(evidence / 'ROOT-FROZEN-B-INPUTS.json').write_bytes((json.dumps(record, indent=2) + '\n').encode())
print(json.dumps(record))
