from pathlib import Path
import datetime
import hashlib
import json
import subprocess
import sys
import zipfile

BASE = Path(__file__).resolve().parent
CHECKOUT = BASE / 'working-tree'
INPUT = BASE / 'inputs' / 'source50b'
ORIGINAL = Path(r'D:\CodexTaskEvidence\AMASI\EXECUTIVE_FINANCIAL_TEAM_CI_20261228\metadata_capture_ff\ci\candidate-early')
A = '50b116bceb435efd3903dae2b2359ed262599ff4'
J = 'a373cd90900d804b16808aeb08518ad7617d712c'
ZIP_SHA = '2514d7849f5342d043e8e3c8da0a64eebb95f8d25184421ed2c73d323657b340'
JSON_SHA = '1e48583fdf74d5f600d1a3dfdf6488d65f040462c4d90bbebe686a2dc9c51174'

def digest(raw):
    return hashlib.sha256(raw).hexdigest()

def git(*args):
    return subprocess.check_output(['git', *args], cwd=CHECKOUT)

assert git('rev-parse', 'HEAD').decode().strip() == A
assert not git('status', '--porcelain=v1').strip()
old_intent = (CHECKOUT / 'release/release-intent-v5.json').read_bytes()
raw_zip = (ORIGINAL / 'original-artifact-18002494119.zip').read_bytes()
assert len(raw_zip) == 510375 and digest(raw_zip) == ZIP_SHA
with zipfile.ZipFile(ORIGINAL / 'original-artifact-18002494119.zip') as z:
    assert z.testzip() is None and z.namelist() == ['release-intent-v5.json']
    raw_json = z.read('release-intent-v5.json')
assert len(raw_json) == 1788847 and digest(raw_json) == JSON_SHA
assert raw_json == (ORIGINAL / 'release-intent-v5.json').read_bytes()
INPUT.mkdir(parents=True, exist_ok=True)
(INPUT / 'original-artifact-18002494119.zip').write_bytes(raw_zip)
candidate = INPUT / 'release-intent-v5.json'
candidate.write_bytes(raw_json)

sys.path[:0] = [str(CHECKOUT / 'backend'), str(CHECKOUT)]
from scripts.emergent_deployment_adapter import load_candidate_release_intent

payload = load_candidate_release_intent(candidate, source_git_sha=A, source_base_git_sha=J)
assert payload['source_git_sha'] == A and payload['source_base_git_sha'] == J
assert payload['schema_version'] == 2 and payload['protocol_version'] == 5
assert payload['branch'] == 'hotfix/prod-snap-meta-final'
assert payload['runtime_identity']['source_git_sha'] == A
assert old_intent == (CHECKOUT / 'release/release-intent-v5.json').read_bytes()
assert not git('status', '--porcelain=v1').strip()
report = {
    'schema': 'amasi-source50b-candidate-input-canonical-v1',
    'recorded_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'scope': 'Input validation only; source review and full CI acceptance are separate',
    'source': A, 'source_base': J,
    'source_tree': git('rev-parse', A + '^{tree}').decode().strip(),
    'server_artifact_provenance_independently_checked': {
        'method': 'GitHub workflow-run artifacts collection GET',
        'run_id': 52179659964, 'artifact_id': 18002494119,
        'name': 'release-v5-reviewed-intent-candidate', 'head_sha': A,
        'expired': False, 'size_in_bytes': 510375, 'digest': 'sha256:' + ZIP_SHA,
    },
    'zip_sha256': ZIP_SHA, 'zip_bytes': len(raw_zip), 'CRC': 'PASS',
    'original_JSON_sha256': JSON_SHA, 'original_JSON_bytes': len(raw_json),
    'canonical_load_candidate_release_intent': 'PASS',
    'backend_source_files': payload['backend_runtime_source']['file_count'],
    'control_source_files': payload['release_control_source']['file_count'],
    'frontend_source_files': payload['frontend_source']['file_count'],
    'critical_hash_count': len(payload['critical_file_hashes']),
    'derived_release_id': payload['runtime_identity']['release_id'],
    'old_tracked_intent_sha256_unchanged': digest(old_intent),
    'worktree_clean': True, 'candidate_original_bytes_preserved': True,
    'new_A_or_B_accepted': False, 'new_intent_written': False,
    'new_B_created': False, 'native_Host_B_rehearsal_claimed': False,
    'shared_app_lease_publication_or_config_write': False,
    'financial_provider_ad_or_paid_write': False,
}
(INPUT / 'ROOT-CANONICAL-INPUT-VERIFICATION.json').write_bytes(
    (json.dumps(report, indent=2) + '\n').encode('utf-8'))
print(json.dumps(report))
