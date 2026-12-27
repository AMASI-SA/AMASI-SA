from pathlib import Path
import datetime
import hashlib
import json
import subprocess
import zipfile

ROOT = Path(__file__).resolve().parent
REPO = Path(r'D:\CodexTaskEvidence\AMASI\FOLLOWUP_SOURCE_20261228\source.git')
A = 'f8a04de5c3fe76fd0d7f64e81f92d30354b96d1c'
B = 'ed3a153165c37e3c2cb4b6812a8854880733bdee'
D = '3adeba0276260f7dfdff8b2f64c86d4f9107dbe8'
RG = 'rg5-4d4a9c24512e292cdb7de4f1223ae82fe70ad239622a695b44b90acee8d0d700'
EXPECTED = {
    'original-verify-proof.zip': (12038, '9d9ee94014604293f7e48af71c0f418ddac9023540cf842c4e9ff130fd2e9a65', 12),
    'native-rehearsal-audit.zip': (4377704, '249e81d70f1721ed211dcccca6347607cdd5052e7ad34f6ceb374baf2fc94dbb', 399),
}

def sha(raw):
    return hashlib.sha256(raw).hexdigest()

def git_blob(commit, path):
    return subprocess.check_output(['git', '--git-dir=' + str(REPO), 'show', commit + ':' + path])

rows = []
for name, (size, checksum, count) in EXPECTED.items():
    raw = (ROOT / name).read_bytes()
    assert len(raw) == size and sha(raw) == checksum, ('original_archive_identity', name)
    with zipfile.ZipFile(ROOT / name) as z:
        assert len(z.infolist()) == count and z.testzip() is None, ('CRC', name)
        assert all(not Path(i.filename).is_absolute() and '..' not in Path(i.filename).parts for i in z.infolist())
        manifest = json.loads(z.read('MANIFEST.json'))
        assert len(manifest) == count - 1
        for m in manifest:
            data = z.read(m['path'])
            assert len(data) == m['bytes'] and sha(data) == m['sha256'], ('manifest', m['path'])
        row = {'archive': name, 'raw_bytes': size, 'raw_sha256': checksum,
               'members': count, 'verified_manifest_rows': len(manifest), 'CRC': 'PASS'}
        rows.append(row)
        if name == 'original-verify-proof.zip':
            verify_raw = z.read('verify.stdout')
            v = json.loads(verify_raw)
            assert v['verified'] is True and v['checks'] == 3 and v['protocol_version'] == 5
            assert (v['source_git_sha'], v['deployment_git_sha'], v['release_id']) == (A, D, RG)
            assert z.read('verify.exit') == b'0\n' and json.loads(z.read('post-status.stdout')) == {'active': False}
            receipt = json.loads(z.read('verify.receipt.json'))
            assert receipt['exit'] == 0 and receipt['stdout_sha256'] == sha(verify_raw)
            assert receipt['stdout_bytes'] == len(verify_raw) and receipt['stderr_bytes'] == 0
            boots = v['boot_started_at_observations']
            assert all(datetime.datetime.fromisoformat(x.replace('Z', '+00:00')).tzinfo for x in boots)
            row.update(verified=True, consecutive_checks=3, source=A, deployment=D, release_id=RG,
                       historical_guard_inactive=True, verify_finished_utc=receipt['finished_utc'],
                       frontend_checked_requests=len(v['frontend_checked_requests']),
                       original_stdout_sha256=sha(verify_raw), aware_boot_observations=len(boots))
        else:
            raw_intent = z.read('reviewed/release-intent-v5.json')
            assert raw_intent == git_blob(B, 'release/release-intent-v5.json'), 'B_intent_bytes'
            intent = json.loads(raw_intent)
            assert json.loads(z.read('generated/backend/release_identity.json')) == intent['runtime_identity']
            raw_proof = z.read('generated/frontend/reproducible-build.json')
            expected_proof = dict(intent['frontend_reproducibility'])
            proof_file = expected_proof.pop('proof_file')
            assert json.loads(raw_proof) == expected_proof, 'reproducibility_domain_contract'
            assert len(raw_proof) == proof_file['bytes'] and sha(raw_proof) == proof_file['sha256'], 'reproducibility_file_bytes'
            assert z.read('logs/adapter-rehearsal.exit') == b'0\n'
            build = intent['frontend_build']
            expected_files = {}
            for item in [*build['assets'], *build['public_files'], *build['entrypoints'], build['index'], build['build_meta']]:
                assert item['path'] not in expected_files or expected_files[item['path']] == item
                expected_files[item['path']] = item
            actual_files = {i.filename.removeprefix('generated/frontend/build/') for i in z.infolist()
                            if i.filename.startswith('generated/frontend/build/')}
            nonpublic = {'_headers', '_headers.json'}
            assert actual_files == set(expected_files) | nonpublic, 'complete_build_file_set'
            for path, m in expected_files.items():
                data = z.read('generated/frontend/build/' + path)
                assert len(data) == m['bytes'] and sha(data) == m['sha256'], ('governed_frontend_file', path)
            for path in nonpublic:
                assert z.read('generated/frontend/build/' + path) == git_blob(A, 'frontend/public/' + path), ('nonpublic_source_file', path)
            metadata_script = git_blob(A, 'frontend/scripts/write-build-meta.cjs').decode('utf-8')
            runtime_script = git_blob(A, 'frontend/scripts/start-governed-runtime.cjs').decode('utf-8')
            assert 'NON_PUBLIC_BUILD_FILES = new Set(["_headers", "_headers.json"])' in metadata_script
            assert 'nonPublicFiles = new Set(["_headers", "_headers.json"])' in runtime_script
            row.update(original_B_intent_bytes_exact=True, original_B_intent_sha256=sha(raw_intent),
                       runtime_identity_exact=True, reproducibility_contract_and_file_exact=True,
                       complete_public_frontend_files_matched_to_B_intent=len(expected_files),
                       nonpublic_headers_exact_source_A=2, adapter_exit=0)

report = {
    'schema': 'amasi-original-raw-acquired-v1',
    'recorded_utc': datetime.datetime.now(datetime.timezone.utc).isoformat(),
    'archives': rows,
    'scope': 'Historical PR2589 original bytes; no new verify, prepare, abort, app edit or publish',
    'UI_success_qualification': 'Newer green Deployment finished observed historically; literal Deployment Succeeded was not observed',
    'production_changed_by_acquisition': False,
    'local_verifier_corrections_retained': [
        'Initial raw-proof JSON equality incorrectly included the wrapper proof_file field. Corrected by checking raw domain fields and exact bytes/hash separately.',
        'Initial public frontend file-set equality omitted two nonpublic header outputs. Existing original source explicitly excludes them; both outputs now match original source-A bytes exactly.'
    ],
    'original_files_changed_or_product_failure_waived': False,
}
(ROOT / 'ROOT-RAW-VERIFICATION.json').write_bytes((json.dumps(report, indent=2) + '\n').encode('utf-8'))
print(json.dumps({'PASS': True, 'archives': rows, 'current_shared_app_or_guard_operation': False}))
