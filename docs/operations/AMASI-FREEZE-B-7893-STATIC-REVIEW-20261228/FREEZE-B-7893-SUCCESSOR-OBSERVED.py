"""Freeze original candidate bytes only after current-source gate receipts close."""
from pathlib import Path
import hashlib
import json
import re
import subprocess
import sys

sys.dont_write_bytecode = True
checkout = Path(r'C:\Users\amasi\.codex\worktrees\mezan-amasi-r2-r3-r4-catalog-release-20261228\AMASI-SA')
evidence = Path(__file__).resolve().parent
candidate = Path(r'D:\CodexTaskEvidence\AMASI\INTEGRATED_7893_SOURCE_CI_20261228\r11_port_after_guard\candidate-early\candidate-source.json')
source = '7893bd5328ae004617b9ee33ba721feda57ba447'
base = '465bbdf65f34fec318e53338edc4eeaac5a3c1e9'
branch = 'codex/amasi-r2-r3-r4-catalog-release-20261228'
runtime_id = 'rg5-e41739cca2f0e8ce7c8e07043bd92a5609aba3a1c462d37f8623b3f32a36c11e'
candidate_digest = '73d043ddad98e6154a3140aaa7c2fc2935976a1c1b6855c4903600113417b437'
gates = json.loads((evidence / 'READY-TO-FREEZE-B.json').read_bytes())
assert gates['state'] == 'CURRENT_SOURCE_GATES_CLOSED_APPROVED_TO_FREEZE_B'
assert gates['source'] == source and gates['base'] == base
assert gates['original_source_workflows_success'] == 17 and gates['required_contexts_success'] == 4
assert gates['source_local_pytest_passed'] == 661 and gates['original_local_wrapper_exit'] == 1
for name in ['source_ci_original_packet', 'source_ci_independent_review', 'candidate_independent_review', 'local_independent_review']:
    assert re.fullmatch(r'[0-9a-f]{40}', gates[name]), name
raw = candidate.read_bytes()
assert len(raw) == 1792038 and hashlib.sha256(raw).hexdigest() == candidate_digest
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
assert git('rev-parse', 'HEAD^{tree}') == '288c92f896dbc1c31faac239751e6bfe6a4646a8'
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
(evidence / 'inputs/CANONICAL-SOURCE-CI-CANDIDATE-7893.json').write_bytes(raw)
(checkout / intent_path).write_bytes(raw)
assert git('diff', '--name-only').splitlines() == [intent_path]
git('diff', '--check')
git('add', '--', intent_path)
git('commit', '-m', 'release: freeze unified campaign management intent for source 7893bd5')
head = git('rev-parse', 'HEAD')
assert git('show', '-s', '--format=%P', head) == source
assert git('diff', '--name-only', source, head).splitlines() == [intent_path]
assert git('show', head + ':' + intent_path, binary=True) == raw
assert git('status', '--porcelain') == ''
git('push', 'origin', 'HEAD:refs/heads/' + branch)
assert git('ls-remote', '--exit-code', 'origin', 'refs/heads/' + branch).split()[0] == head
record = {
    'state': 'B_WIP_FOR_CURRENT_BCI_HOST_AND_NATIVE_NOT_PUBLICATION_READY',
    'source_A5': source, 'base': base, 'source_tree': '288c92f896dbc1c31faac239751e6bfe6a4646a8',
    'intent_B': head, 'intent_B_tree': git('rev-parse', 'HEAD^{tree}'), 'B_sole_parent': source,
    'B_changed_paths': [intent_path], 'candidate_bytes': len(raw), 'candidate_sha256': candidate_digest,
    'runtime_release_id': runtime_id, 'source_CI_artifact': 18030738105,
    'source_CI_run': 52248809527, 'closed_source_gates': gates,
    'original_pure_client_environment_helpers_pass': True, 'runtime_id_rederived': True,
    'full_local_NTFS_loader_claim': False, 'exact_bytes_without_JSON_rewrite': True,
    'production_Code_or_guard_mutation': False, 'new_lease_or_publish_or_activation': False,
    'owner_publication_authorization': 'NOT_REQUESTED'
}
(evidence / 'ROOT-FROZEN-B-INPUTS.json').write_bytes((json.dumps(record, indent=2) + '\n').encode())
print(json.dumps(record))
