"""Harmless UUID fixture: -B reads cache; fresh -X prefix reads source.

No /app, real guard, environment edits, cleanup, DB, network or provider calls.
Run unchanged with the target interpreter to obtain its own JSON evidence.
"""
import sys
sys.dont_write_bytecode = True
from datetime import datetime, timezone
import hashlib
import importlib._bootstrap_external
import importlib.util
import json
import os
from pathlib import Path
import platform
import subprocess
import tempfile
import uuid


def probe():
    assert sys.implementation.name == 'cpython'
    assert sys.pycache_prefix is None, 'Control requires normal source-tree cache path; no environment changes are made'
    base = Path(tempfile.mkdtemp(prefix='amasi-pfx-', dir='/tmp' if os.name == 'posix' else None))
    source = base / 'fixture_module.py'
    source.write_bytes(b'VALUE = "SOURCE"\n')
    original = source.read_bytes()
    cached = Path(importlib.util.cache_from_source(str(source)))
    cached.parent.mkdir()
    poison = 'from pathlib import Path\nimport sys\nPath(sys.argv[1]).write_bytes(b"CACHE_MARKER")\nVALUE = "CACHE"\n'
    code = compile(poison, str(source.resolve()), 'exec', dont_inherit=True, optimize=0)
    raw = importlib._bootstrap_external._code_to_timestamp_pyc(code, int(source.stat().st_mtime), len(original))
    cached.write_bytes(raw)  # Synthetic fixture bytes, never actual application cache.
    digest = hashlib.sha256(raw).hexdigest()
    runner = base / 'runner.py'
    runner.write_text('import json,sys,fixture_module\nprint(json.dumps({"value":fixture_module.VALUE,"dont_write":sys.dont_write_bytecode,"prefix":sys.pycache_prefix,"cached":fixture_module.__cached__}))\n', encoding='utf-8')
    marker_control = base / 'control-marker'
    marker_isolated = base / 'isolated-marker'
    def invoke(options, marker):
        argv = [sys.executable, '-B', *options, str(runner), str(marker)]
        done = subprocess.run(argv, cwd=base, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=20)
        assert done.returncode == 0, done.stderr.decode(errors='replace')
        return {'argv':argv, 'exit':done.returncode, 'JSON':json.loads(done.stdout),
                'stderr_sha256':hashlib.sha256(done.stderr).hexdigest()}
    control = invoke([], marker_control)
    assert control['JSON']['value'] == 'CACHE' and control['JSON']['dont_write'] is True
    assert marker_control.read_bytes() == b'CACHE_MARKER'
    prefix = base / ('never-created-' + uuid.uuid4().hex)
    assert not os.path.lexists(prefix)
    isolated = invoke(['-X', 'pycache_prefix=' + str(prefix)], marker_isolated)
    assert isolated['JSON']['value'] == 'SOURCE' and isolated['JSON']['dont_write'] is True
    assert isolated['JSON']['prefix'] == str(prefix)
    assert Path(isolated['JSON']['cached']).is_relative_to(prefix)
    assert not os.path.lexists(marker_isolated) and not os.path.lexists(prefix)
    assert source.read_bytes() == original and cached.read_bytes() == raw
    return {'outcome':'PASS_SYNTHETIC_SOURCE_ONLY_PREFIX','at_utc':datetime.now(timezone.utc).isoformat(),
            'python':sys.version,'platform':platform.platform(),'cache_tag':sys.implementation.cache_tag,
            'fixture_root':str(base),'control_B_alone':control,'isolated_B_X_prefix':isolated,
            'control_marker_created':True,'isolated_marker_absent':True,'fresh_prefix_still_nonexistent':True,
            'original_fixture_cache_sha256':digest,'original_fixture_cache_and_source_unchanged':True,
            'production_cache_or_guard_executed':False,'environment_or_service_changed':False}


if __name__ == '__main__':
    print(json.dumps(probe(), sort_keys=True))
