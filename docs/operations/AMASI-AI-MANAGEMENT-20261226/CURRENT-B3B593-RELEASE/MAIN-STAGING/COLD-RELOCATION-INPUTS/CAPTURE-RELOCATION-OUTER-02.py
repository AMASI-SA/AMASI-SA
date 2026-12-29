import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile

INPUT = Path('/tmp/amasi-relocation-input-hgqlvrcn')
PARENT = INPUT/'CAPTURE-RELOCATION-PARENT-01.py'
DECISION = INPUT/'RELOCATION-DECISION-01.json'
PARENT_SHA = 'f1ca6228e69d99f276aa5cc564dcc57264e33d9f2e6b893e77a0af52c0b020dc'
DECISION_SHA = '0c12dcf38a5306b0b25957e21bed4fe246d63d93505b0c061cd3524a8e0b7b49'

def sha(b):
    return hashlib.sha256(b).hexdigest()

def need(v, m):
    if not v:
        raise RuntimeError(m)

def pin(path, size, digest):
    need(path.parent.resolve() == INPUT and INPUT.resolve() == INPUT, 'input path alias')
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        need(stat.S_ISREG(s.st_mode) and s.st_uid == 0 and s.st_nlink == 1 and s.st_size == size, 'owned fixed input')
        b = f.read(size+1)
        need(len(b) == size and sha(b) == digest, 'frozen input bytes')
        return b

def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--run', action='store_true')
    args = parser.parse_args()
    if not args.run:
        print('INERT_OUTER_CAPTURE_NOT_AUTHORIZED')
        return 0
    need(sys.platform == 'linux' and os.geteuid() == 0 and not sys.flags.optimize and sys.dont_write_bytecode and Path.cwd() == Path('/app'), 'Linux UID0 /app unoptimized -B')
    program = pin(PARENT, 16076, PARENT_SHA)
    decision = pin(DECISION, 781, DECISION_SHA)
    root = Path(tempfile.mkdtemp(prefix='amasi-relocation-outer-', dir='/tmp'))
    need(stat.S_IMODE(root.stat().st_mode) == 0o700, 'private outer')
    tmp_fd = os.open(root.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(tmp_fd)
    finally:
        os.close(tmp_fd)
    def save(name, value):
        b = value if isinstance(value, bytes) else (json.dumps(value, indent=2)+'\n').encode()
        with (root/name).open('xb') as f:
            f.write(b); f.flush(); os.fsync(f.fileno())
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    save('PROGRAM.py', Path(__file__).read_bytes())
    save('PARENT-PROGRAM.py', program)
    save('ROOT-DECISION.json', decision)
    argv = ['python3', '-B', str(PARENT), '--run', '--decision-sha', DECISION_SHA]
    save('CONSUMED.json', {'argv': argv, 'parent_sha256': PARENT_SHA, 'decision_sha256': DECISION_SHA, 'scope': 'One parent capture; inner permanent decision marker prevents a second target. No retry/kill/cleanup/lease/publication.'})
    print('RELOCATION_OUTER_ROOT='+str(root), flush=True)
    record = {'utc': datetime.now(timezone.utc).isoformat(), 'parent_exit': None, 'timeout': False, 'error': None, 'pid': None, 'global_or_descendant_settlement_proved': False, 'relocation_accepted': False}
    with (root/'stdout').open('xb') as out, (root/'stderr').open('xb') as err:
        for stream in [out, err]:
            stream.flush(); os.fsync(stream.fileno())
        fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
        try:
            proc = subprocess.Popen(argv, cwd='/app', stdin=subprocess.DEVNULL, stdout=out, stderr=err, close_fds=True)
            record['pid'] = proc.pid
            save('PID.json', {'pid': proc.pid})
            try:
                record['parent_exit'] = proc.wait(timeout=900)
            except subprocess.TimeoutExpired:
                record['timeout'] = True
                record['state'] = 'UNKNOWN_PARENT_MAY_REMAIN_NO_KILL_NO_RETRY'
        except BaseException as e:
            record['error'] = {'type': type(e).__name__, 'message': str(e)[:2048]}
        finally:
            for stream in [out, err]:
                stream.flush(); os.fsync(stream.fileno())
    record['state'] = 'DIRECT_PARENT_OS_EXIT_OBSERVED_NOT_RELOCATION_ACCEPTANCE' if record['parent_exit'] is not None else 'UNKNOWN_PARENT_MAY_REMAIN_NO_KILL_NO_RETRY'
    save('EXIT.json', record)
    print('RELOCATION_OUTER_EXIT='+json.dumps(record), flush=True)
    return 0 if record['parent_exit'] == 0 and not record['timeout'] and record['error'] is None else 2

if __name__ == '__main__':
    raise SystemExit(main())
