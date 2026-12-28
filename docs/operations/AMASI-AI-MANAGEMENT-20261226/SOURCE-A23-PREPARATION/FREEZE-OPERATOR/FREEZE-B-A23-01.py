"""Freeze original candidate bytes only after current-source gate receipts close."""
from pathlib import Path
import hashlib
import json
import re
import subprocess
import sys

sys.dont_write_bytecode = True
checkout = Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-after-stock-receipts-release-20261228\AMASI-SA')
evidence = Path(__file__).resolve().parent
if not __debug__:
    raise RuntimeError('Assertion-enabled Python is required')
if (evidence / 'FREEZE-COMMANDS.json').exists() or (evidence / 'ROOT-FROZEN-B-INPUTS.json').exists():
    raise RuntimeError('A prior freeze attempt exists; inspect retained evidence without blind rerun')
candidate = Path(r'D:\CodexTaskEvidence\AMASI\AFTER_STOCK_RECEIPTS_A23_SOURCE_CI_20261228\r11_port_after_guard\candidate-early\candidate-source.json')
source = 'a23f7b54e111e43ca751a4fa88ba265ffd0f381a'
base = 'ec1c0e62de825a292f2e156717ec5b3f61449630'
branch = 'codex/amasi-after-stock-receipts-release-20261228'
runtime_id = 'rg5-e12e0ceebe007455d889c1c5efa61e5a5946c9b315cf775d26504828fc2f2a05'
candidate_digest = '3cbfbff3efd507f2c6a504a6d755179741e15c7cc64f957ec7de941786137964'
gates = json.loads((evidence / 'READY-TO-FREEZE-B.json').read_bytes())
assert gates['state'] == 'CURRENT_SOURCE_GATES_CLOSED_APPROVED_TO_FREEZE_B'
assert gates['source'] == source and gates['base'] == base
assert gates['required_contexts_success'] == 4
assert gates['source_ci_failed_workflows'] == gates['source_ci_unresolved_workflows'] == 0
assert gates['source_ci_workflow_total'] == gates['original_source_workflows_success'] + gates['source_ci_original_skipped_workflows']
assert gates['original_source_workflows_success'] > 0
assert gates['source249_GREEN_passed'] == 16 and gates['source249_COMPAT_passed'] == 38
assert gates['source249_independent_review'] == '36efa395667c2345ee27ddfbcce0a0c049ae27ad'
assert gates['literal_current_A23_local_pytest_claim'] is False
for name in ['source_ci_original_packet', 'source_ci_independent_review', 'candidate_independent_review', 'composition_independent_review', 'source249_independent_review']:
    assert re.fullmatch(r'[0-9a-f]{40}', gates[name]), name
raw = candidate.read_bytes()
assert len(raw) == 1795097 and hashlib.sha256(raw).hexdigest() == candidate_digest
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
assert git('rev-parse', 'HEAD^{tree}') == 'ee791a9b2ad314245796f16daafe98df8c0b3f80'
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
(evidence / 'inputs/CANONICAL-SOURCE-CI-CANDIDATE-A23.json').write_bytes(raw)
(checkout / intent_path).write_bytes(raw)
assert git('diff', '--name-only').splitlines() == [intent_path]
git('diff', '--check')
git('add', '--', intent_path)
git('commit', '-m', 'release: freeze AMASI management intent for source a23f7b5')
head = git('rev-parse', 'HEAD')
assert git('show', '-s', '--format=%P', head) == source
assert git('diff', '--name-only', source, head).splitlines() == [intent_path]
assert git('show', head + ':' + intent_path, binary=True) == raw
assert git('status', '--porcelain') == ''
git('push', 'origin', 'HEAD:refs/heads/' + branch)
assert git('ls-remote', '--exit-code', 'origin', 'refs/heads/' + branch).split()[0] == head
record = {
    'state': 'B_WIP_FOR_CURRENT_BCI_HOST_AND_NATIVE_NOT_PUBLICATION_READY',
    'source_A23': source, 'base': base, 'source_tree': 'ee791a9b2ad314245796f16daafe98df8c0b3f80',
    'intent_B': head, 'intent_B_tree': git('rev-parse', 'HEAD^{tree}'), 'B_sole_parent': source,
    'B_changed_paths': [intent_path], 'candidate_bytes': len(raw), 'candidate_sha256': candidate_digest,
    'runtime_release_id': runtime_id, 'source_CI_artifact': 18063295608,
    'source_CI_run': 52325626680, 'closed_source_gates': gates,
    'original_pure_client_environment_helpers_pass': True, 'runtime_id_rederived': True,
    'full_local_NTFS_loader_claim': False, 'exact_bytes_without_JSON_rewrite': True,
    'production_Code_or_guard_mutation': False, 'new_lease_or_publish_or_activation': False,
    'owner_publication_authorization': 'NOT_REQUESTED',
    'literal_current_A23_local_pytest_claim': False,
    'source249_GREEN16_COMPAT38_qualified_inputs_only': True,
    'source_CI_job': 161831237693
}
(evidence / 'ROOT-FROZEN-B-INPUTS.json').write_bytes((json.dumps(record, indent=2) + '\n').encode())
print(json.dumps(record))
