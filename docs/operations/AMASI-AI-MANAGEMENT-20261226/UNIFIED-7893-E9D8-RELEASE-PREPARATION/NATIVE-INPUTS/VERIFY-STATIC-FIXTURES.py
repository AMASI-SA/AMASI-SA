"""Exercise only extracted custody code with mocks; never launch the operator."""
from pathlib import Path
import argparse
import ast
import datetime
import hashlib
import json
import subprocess
import tempfile
import time
from types import SimpleNamespace

parser = argparse.ArgumentParser()
parser.add_argument('--evidence-parent', required=True)
args = parser.parse_args()
here = Path(__file__).resolve().parent
evidence = Path(tempfile.mkdtemp(prefix='native-input-fixtures-', dir=args.evidence_parent))
bootstrap = ast.parse((here / 'BOOTSTRAP.py').read_bytes())
function = next(node for node in bootstrap.body if isinstance(node, ast.FunctionDef) and node.name == 'preflight_run')
compiled = compile(ast.Module(body=[function], type_ignores=[]), str(here / 'BOOTSTRAP.py'), 'exec')
results = []
argv = ['fixture-command', 'no-real-process']

for name in ['success', 'nonzero', 'timeout', 'spawn_failure']:
    root = evidence / name
    root.mkdir()
    original_error = None
    expected_out, expected_err = b'ok\n', b''
    if name == 'timeout':
        expected_out, expected_err = b'partial\x00\xff', b'err\xff\x00'
        original_error = subprocess.TimeoutExpired(argv, 45, output=expected_out, stderr=expected_err)
    elif name == 'spawn_failure':
        expected_out, expected_err = b'', b''
        original_error = FileNotFoundError('fixture executable absent')
    elif name == 'nonzero':
        expected_out, expected_err = b'partial result', b'original error'

    def fake_run(actual_argv, **kwargs):
        assert actual_argv == argv
        assert kwargs == {'cwd': '/app', 'env': {'FIXTURE': 'ONLY'}, 'capture_output': True, 'timeout': 45}
        if original_error is not None:
            raise original_error
        return subprocess.CompletedProcess(argv, 7 if name == 'nonzero' else 0, expected_out, expected_err)

    namespace = {
        'preflight_commands': [], 'preflight_root': root, 'preflight_env': {'FIXTURE': 'ONLY'},
        'datetime': datetime, 'time': time, 'json': json, 'hashlib': hashlib,
        'subprocess': SimpleNamespace(run=fake_run, TimeoutExpired=subprocess.TimeoutExpired),
    }
    exec(compiled, namespace)
    caught = None
    try:
        returned = namespace['preflight_run'](name, argv)
    except BaseException as error:
        caught = error
    if name == 'success':
        assert caught is None and returned == 'ok'
    elif name == 'nonzero':
        assert isinstance(caught, AssertionError)
    else:
        assert caught is original_error
    rows = json.loads((root / 'PREFLIGHT-COMMANDS.json').read_bytes())
    assert len(rows) == 1
    row = rows[0]
    assert row['argv'] == argv and row['label'] == name
    assert row['elapsed_seconds'] >= 0
    assert datetime.datetime.fromisoformat(row['started_utc']).tzinfo is not None
    assert datetime.datetime.fromisoformat(row['finished_utc']).tzinfo is not None
    assert row['timed_out'] is (name == 'timeout')
    assert row['exit_code'] == (None if original_error else 7 if name == 'nonzero' else 0)
    if original_error:
        assert row['failure']['type'] == type(original_error).__name__
    if name == 'timeout':
        assert row['timeout_seconds'] == 45
    for stream, expected in [('stdout', expected_out), ('stderr', expected_err)]:
        raw = (root / row[stream]['path']).read_bytes()
        assert raw == expected and len(raw) == row[stream]['bytes']
        assert hashlib.sha256(raw).hexdigest() == row[stream]['sha256']
    results.append({'case': name, 'result': 'PASS', 'scope': 'MOCKED_PREFLIGHT_CUSTODY'})

capture = ast.parse((here / 'CAPTURE.py').read_bytes())
start = next(i for i, node in enumerate(capture.body) if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'streams' for t in node.targets))
end = next(i for i, node in enumerate(capture.body) if i > start and isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == 'stdout' for t in node.targets))
binding = compile(ast.Module(body=capture.body[start:end + 1], type_ignores=[]), str(here / 'CAPTURE.py'), 'exec')
original_streams = {'native.stdout': b'{"result":"fixture"}\n', 'native.stderr': b'fixture stderr\x00\xff'}
completion = {name: {'bytes': len(raw), 'sha256': hashlib.sha256(raw).hexdigest()} for name, raw in original_streams.items()}
for case, tamper in [('matching_streams', None), ('tampered_stdout', 'native.stdout'), ('tampered_stderr', 'native.stderr')]:
    root = evidence / case
    root.mkdir()
    for name, raw in original_streams.items():
        (root / name).write_bytes(raw + (b'changed' if name == tamper else b''))
    namespace = {'launcher': root, 'completion': completion, 'hashlib': hashlib}
    caught = None
    try:
        exec(binding, namespace)
    except AssertionError as error:
        caught = error
    assert (caught is None) is (tamper is None)
    if tamper is None:
        assert namespace['stdout'] == original_streams['native.stdout']
    results.append({'case': case, 'result': 'PASS', 'scope': 'LOCAL_STREAM_RECEIPT_BINDING'})

report = {
    'state': 'SEVEN_LOCAL_CUSTODY_FIXTURES_PASSED_NOT_NATIVE_EXECUTION',
    'cases': results, 'fixture_root': str(evidence),
    'input_files': [{'path': name, 'bytes': len((here / name).read_bytes()), 'sha256': hashlib.sha256((here / name).read_bytes()).hexdigest()} for name in ['BOOTSTRAP.py', 'CAPTURE.py']],
    'real_subprocess_or_network_or_guard_or_native_runner_calls': 0,
}
(evidence / 'REPORT.json').write_bytes((json.dumps(report, indent=2) + '\n').encode())
print(json.dumps(report))
