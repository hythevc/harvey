"""data/harvey.lock lets one heartbeat run at a time. The lock is held for
the life of the process, another process can read the PID in it, and it is
gone once the holder ends, with no file to clean up."""

import os
import subprocess
import sys

import pytest

import harvey.agent_lock as agent_lock
from harvey.paths import PROJECT_ROOT

# Holds the lock at the path in argv[1] until its stdin closes.
HOLDER = """
import sys
from pathlib import Path
import harvey.agent_lock as agent_lock
agent_lock.LOCK_FILE = Path(sys.argv[1])
handle = agent_lock.acquire()
print("locked" if handle else "refused", flush=True)
sys.stdin.read()
"""


@pytest.fixture
def lock_file(tmp_path, monkeypatch):
    path = tmp_path / "data" / "harvey.lock"
    monkeypatch.setattr(agent_lock, "LOCK_FILE", path)
    return path


def test_no_lock_file_means_no_heartbeat(lock_file):
    assert agent_lock.holder() is None


def test_the_holder_writes_its_pid_and_a_second_acquire_is_refused(lock_file):
    handle = agent_lock.acquire()
    try:
        assert handle is not None
        assert agent_lock.holder() == os.getpid()
        assert agent_lock.acquire() is None
        assert agent_lock.holder() == os.getpid()
    finally:
        agent_lock.release(handle)

    assert agent_lock.holder() is None
    again = agent_lock.acquire()
    assert again is not None
    agent_lock.release(again)


def test_a_pid_left_in_an_unlocked_file_is_ignored_and_replaced(lock_file):
    lock_file.parent.mkdir(parents=True)
    lock_file.write_text("999999999", encoding="utf-8")
    assert agent_lock.holder() is None

    handle = agent_lock.acquire()
    try:
        assert agent_lock.holder() == os.getpid()
    finally:
        agent_lock.release(handle)


def test_a_refused_acquire_leaves_the_holders_pid_in_place(lock_file):
    handle = agent_lock.acquire()
    try:
        assert agent_lock.acquire() is None
        assert agent_lock.holder() == os.getpid()
    finally:
        agent_lock.release(handle)


def test_a_lock_held_by_another_process(lock_file):
    """flock on macOS and Linux, msvcrt.locking on Windows."""
    child = subprocess.Popen(
        [sys.executable, "-c", HOLDER, str(lock_file)],
        cwd=str(PROJECT_ROOT),
        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
        text=True, encoding="utf-8",
    )
    try:
        line = child.stdout.readline().strip()
        assert line == "locked", child.stderr.read()
        assert agent_lock.holder() == child.pid
        assert agent_lock.acquire() is None
    finally:
        child.stdin.close()
        child.wait(timeout=30)
        child.stdout.close()
        child.stderr.close()

    assert agent_lock.holder() is None
    handle = agent_lock.acquire()
    assert handle is not None
    agent_lock.release(handle)
