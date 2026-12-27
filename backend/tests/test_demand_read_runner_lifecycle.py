"""Real child exit and parent-pipe lifetime, without a database or network."""
from contextlib import contextmanager
from pathlib import Path
import os
from queue import Queue
import selectors
import subprocess
import sys
from threading import Thread

import pytest


BACKEND = Path(__file__).resolve().parents[1]


@contextmanager
def watched_child(body):
    code = (
        "import sys, time\n"
        + ("import resource\nresource.setrlimit(resource.RLIMIT_CORE, (0, 0))\n" if os.name != "nt" else "")
        +
        "from demand_read_runner import watch_parent_pipe\n"
        "watch_parent_pipe()\n"
        "print('watching', flush=True)\n"
        + body
    )
    process = subprocess.Popen(
        [sys.executable, "-B", "-c", code], cwd=BACKEND,
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
    )
    startup_reader = None
    try:
        if os.name == "nt":
            # Windows selectors do not support anonymous subprocess pipes.
            # Read only the startup line; never close the parent's stdin.
            ready = Queue(maxsize=1)
            startup_reader = Thread(target=lambda: ready.put(process.stdout.readline()), daemon=True)
            startup_reader.start()
            assert ready.get(timeout=5).rstrip(b"\r\n") == b"watching"
        else:
            with selectors.DefaultSelector() as ready:
                ready.register(process.stdout, selectors.EVENT_READ)
                assert ready.select(timeout=5), "child did not start its parent watcher"
                assert process.stdout.readline() == b"watching\n"
        yield process
    finally:
        if process.poll() is None:
            process.kill()
        process.wait(timeout=5)
        if startup_reader is not None:
            startup_reader.join(timeout=5)
            assert not startup_reader.is_alive()
        for pipe in (process.stdin, process.stdout, process.stderr):
            pipe.close()


@pytest.mark.parametrize("exit_code", [0, 1])
def test_finished_child_keeps_its_exit_status_with_parent_pipe_open(exit_code):
    with watched_child(f"time.sleep(.05)\nsys.exit({exit_code})\n") as process:
        # Do not communicate(): it closes stdin and would hide a shutdown lock.
        process.wait(timeout=5)
        stderr = process.stderr.read().decode(errors="replace")
        assert process.returncode == exit_code, stderr
        assert stderr == ""


def test_parent_pipe_eof_stops_a_busy_child_but_data_does_not():
    with watched_child("while True:\n    pass\n") as process:
        process.stdin.write(b"still connected")
        process.stdin.flush()
        with pytest.raises(subprocess.TimeoutExpired):
            process.wait(timeout=.1)
        process.stdin.close()
        process.wait(timeout=5)
        stderr = process.stderr.read().decode(errors="replace")
        assert process.returncode == 2, stderr
        assert stderr == ""


@pytest.mark.parametrize("import_thread", [False, True], ids=["main", "thread"])
def test_cold_numpy_import_finishes_with_original_parent_pipe_open(import_thread):
    body = "time.sleep(.05)\n"
    if import_thread:
        body += (
            "from concurrent.futures import ThreadPoolExecutor\n"
            "with ThreadPoolExecutor(1) as pool:\n"
            "    module = pool.submit(__import__, 'numpy').result()\n"
        )
    else:
        body += "import numpy as module\n"
    body += "print('cold-import-finished', flush=True)\nsys.exit(0)\n"
    with watched_child(body) as process:
        # communicate() would close stdin and hide the original CRT lock.
        process.wait(timeout=8)
        stdout = process.stdout.read().decode(errors="replace")
        stderr = process.stderr.read().decode(errors="replace")
        assert process.returncode == 0, stderr
        assert stdout.strip() == "cold-import-finished"
        assert stderr == ""
