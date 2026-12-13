"""The dashboard's Start button runs `harvey run` without a terminal.

It must start the heartbeat when setup is complete, refuse with a message
that names what is missing when it is not, judge the config the spawned agent
reads, and never start a second heartbeat beside one started anywhere else.
Stop asks the heartbeat to stop through a file and never signals a process to
find out whether it runs. `harvey run` itself must exit rather than wait for
keyboard input when it has no terminal, and must not start while another
heartbeat holds the lock. No test here spawns the agent or sends anything.
"""

import asyncio
import io
import os
import runpy
import signal
import subprocess
import sys

import pytest
import yaml
from fastapi.testclient import TestClient

import harvey.agent_lock as agent_lock
import harvey.cli as cli
import harvey.config as config_module
import harvey.dashboard as dash
import harvey.main as main_module
import harvey.paths as paths_module
import harvey.setup as setup_mod

REAL_SENDER = {"company": "SourceContacts", "name": "Alex Smith",
               "email": "alex@send.sourcecontacts.co.uk", "role": "Founder"}
PLACEHOLDER_SENDER = {"company": "SourceContacts", "name": "Your Name",
                      "email": "you@your-sending-domain.example",
                      "role": "Your role at SourceContacts"}


class FakeProcess:
    """What subprocess.Popen returns here. It ends once the stop file
    appears, unless ``ignores_stop`` is set."""
    pid = 424242

    def __init__(self):
        self.returncode = None
        self.ignores_stop = False
        self.killed = False

    def poll(self):
        if (self.returncode is None and not self.ignores_stop
                and agent_lock.STOP_FILE.exists()):
            self.returncode = 0
        return self.returncode

    def kill(self):
        self.killed = True
        self.returncode = -9


def _write_config(root, persona):
    (root / "harvey.yaml").write_text(yaml.safe_dump({"persona": persona}),
                                      encoding="utf-8")


def _fail(*args, **kwargs):
    raise AssertionError("this must not be called")


async def _fail_async(*args, **kwargs):
    raise AssertionError("this path must not run")


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A throwaway project folder with a .env file, used by both the
    dashboard and `harvey run`. The working folder is the project, as it is
    for the agent the dashboard starts."""
    root = tmp_path / "project"
    root.mkdir()
    (root / ".env").write_text("", encoding="utf-8")
    monkeypatch.chdir(root)
    monkeypatch.setattr(paths_module, "PROJECT_ROOT", root)
    monkeypatch.setattr(config_module, "PROJECT_ROOT", root)
    monkeypatch.setattr(dash, "PROJECT_ROOT", root)
    monkeypatch.setattr(dash, "DB_PATH", root / "data" / "harvey.db")
    monkeypatch.setattr(dash, "LOG_FILE", root / "data" / "harvey.log")
    monkeypatch.setattr(dash, "STOP_WAIT_SECONDS", 0.5)
    monkeypatch.setattr(dash, "_harvey_process", None)
    monkeypatch.setattr(dash, "_harvey_started_at", None)
    monkeypatch.setattr(agent_lock, "LOCK_FILE", root / "data" / "harvey.lock")
    monkeypatch.setattr(agent_lock, "STOP_FILE", root / "data" / "harvey.stop")
    return root


@pytest.fixture
def popen(monkeypatch):
    """Record what the dashboard would spawn instead of spawning it."""
    calls = []

    def fake_popen(args, **kwargs):
        calls.append((args, kwargs))
        return FakeProcess()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    return calls


@pytest.fixture
def client(project):
    with TestClient(dash.app) as c:
        yield c


@pytest.fixture
def no_signals(monkeypatch):
    """Fail on any os.kill: on Windows it ends the process it is given."""
    monkeypatch.setattr(dash.os, "kill", _fail)


@pytest.fixture
def terminal_agent(project):
    """A heartbeat started outside the dashboard: this test process holds
    the lock, as `harvey run` in a terminal would."""
    handle = agent_lock.acquire()
    assert handle is not None
    yield os.getpid()
    agent_lock.release(handle)


# ── The dashboard's Start button ──


def test_start_spawns_harvey_run_with_no_terminal(project, popen, client):
    _write_config(project, REAL_SENDER)

    assert client.post("/api/harvey/start").json() == {
        "success": True, "pid": FakeProcess.pid}

    [(args, kwargs)] = popen
    assert args == [sys.executable, "-m", "harvey", "run"]
    assert kwargs["stdin"] is subprocess.DEVNULL
    assert kwargs["cwd"] == str(project)
    assert (project / "data" / "harvey.log").is_file()
    status = client.get("/api/harvey/status").json()
    assert status["running"] is True and status["pid"] == FakeProcess.pid


def test_the_spawned_command_reaches_the_heartbeat_entry_point(project, popen, client, monkeypatch):
    _write_config(project, REAL_SENDER)
    client.post("/api/harvey/start")
    [(args, _)] = popen
    assert args[1:3] == ["-m", "harvey"]

    called = []
    monkeypatch.setattr(main_module, "main", lambda: called.append(True))
    monkeypatch.setattr(sys, "argv", ["harvey", *args[3:]])
    runpy.run_module("harvey", run_name="__main__")
    assert called == [True]


@pytest.mark.parametrize("setup, expected", [
    (lambda root: _write_config(root, PLACEHOLDER_SENDER), "placeholder"),
    (lambda root: _write_config(root, {**REAL_SENDER, "company": ""}), "persona.company"),
    (lambda root: (_write_config(root, REAL_SENDER), (root / ".env").unlink()), ".env"),
])
def test_start_refuses_while_setup_is_unfinished(project, popen, client, setup, expected):
    setup(project)

    data = client.post("/api/harvey/start").json()

    assert data["success"] is False
    assert expected in data["message"]
    assert "harvey setup" in data["message"]
    assert data["missing"] and all(m in data["message"] for m in data["missing"])
    assert popen == []
    assert not (project / "data").exists()
    assert client.get("/api/harvey/status").json()["running"] is False


def test_start_judges_the_config_the_agent_reads_not_the_launch_folder(
        project, popen, client, tmp_path, monkeypatch):
    """The dashboard was started from another folder that holds its own
    harvey.yaml. The agent runs in the project folder and reads the
    project's config, so that is the one Start checks and names."""
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)

    _write_config(elsewhere, PLACEHOLDER_SENDER)
    _write_config(project, REAL_SENDER)
    assert client.post("/api/harvey/start").json()["success"] is True
    assert len(popen) == 1

    client.post("/api/harvey/stop")
    _write_config(elsewhere, REAL_SENDER)
    _write_config(project, PLACEHOLDER_SENDER)
    data = client.post("/api/harvey/start").json()
    assert data["success"] is False
    assert str(project / "harvey.yaml") in data["message"]
    assert str(elsewhere) not in data["message"]
    assert len(popen) == 1


def test_second_start_is_refused_while_the_agent_runs(project, popen, client):
    _write_config(project, REAL_SENDER)
    assert client.post("/api/harvey/start").json()["success"] is True

    assert client.post("/api/harvey/start").json() == {
        "success": False, "message": "The agent is already running."}
    assert len(popen) == 1


def test_start_is_refused_while_harvey_run_from_a_terminal_runs(project, popen, monkeypatch):
    """`harvey run` holds the lock for as long as its heartbeat runs, so the
    dashboard sees it, says it runs, and starts no second heartbeat."""
    _write_config(project, REAL_SENDER)
    seen = {}

    async def heartbeat_running():
        with TestClient(dash.app) as c:
            seen["status"] = c.get("/api/harvey/status").json()
            seen["start"] = c.post("/api/harvey/start").json()

    monkeypatch.setattr(main_module, "_run_with_signals", heartbeat_running)
    main_module.main()

    assert seen["status"]["running"] is True
    assert seen["status"]["pid"] == os.getpid()
    assert seen["start"] == {"success": False, "message": "The agent is already running."}
    assert popen == []


def test_status_after_a_dashboard_restart_reads_the_lock_and_sends_no_signal(
        project, popen, client, terminal_agent, no_signals, monkeypatch):
    """After a restart the dashboard has no process object. It learns that
    the agent runs from the lock, not from os.kill(pid, 0)."""
    monkeypatch.setattr(dash, "_harvey_process", None)

    status = client.get("/api/harvey/status").json()
    assert status == {"running": True, "pid": terminal_agent, "started_at": None}
    assert client.post("/api/harvey/start").json()["success"] is False


def test_a_lock_file_left_by_an_agent_that_ended_reads_as_stopped(
        project, popen, client, no_signals):
    agent_lock.LOCK_FILE.parent.mkdir(parents=True)
    agent_lock.LOCK_FILE.write_text("999999", encoding="utf-8")

    assert client.get("/api/harvey/status").json()["running"] is False
    _write_config(project, REAL_SENDER)
    assert client.post("/api/harvey/start").json()["success"] is True


# ── The dashboard's Stop button ──


def test_stop_asks_the_agent_to_stop_and_waits_for_it(project, popen, client, no_signals):
    _write_config(project, REAL_SENDER)
    client.post("/api/harvey/start")
    process = dash._harvey_process

    assert client.post("/api/harvey/stop").json() == {"success": True}
    assert agent_lock.STOP_FILE.exists()
    assert process.killed is False
    assert client.get("/api/harvey/status").json()["running"] is False


def test_stop_ends_a_started_agent_that_has_not_stopped_in_time(
        project, popen, client, no_signals):
    _write_config(project, REAL_SENDER)
    client.post("/api/harvey/start")
    process = dash._harvey_process
    process.ignores_stop = True

    assert client.post("/api/harvey/stop").json() == {"success": True}
    assert process.killed is True
    assert client.get("/api/harvey/status").json()["running"] is False


def test_stop_asks_an_agent_started_elsewhere_and_ends_nothing(
        project, popen, client, terminal_agent, no_signals):
    data = client.post("/api/harvey/stop").json()

    assert data["success"] is False
    assert "asked to stop" in data["message"]
    assert agent_lock.STOP_FILE.exists()
    assert client.get("/api/harvey/status").json()["running"] is True


def test_stop_when_nothing_runs(project, client, no_signals):
    assert client.post("/api/harvey/stop").json() == {
        "success": False, "message": "The agent is not running."}
    assert not agent_lock.STOP_FILE.exists()


# ── `harvey run` ──


def test_harvey_run_with_no_terminal_exits_instead_of_opening_the_wizard(
        project, monkeypatch, capsys):
    _write_config(project, PLACEHOLDER_SENDER)
    monkeypatch.setattr(sys, "argv", ["harvey", "run"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr("builtins.input", _fail)
    monkeypatch.setattr(setup_mod, "run_setup", _fail_async)
    monkeypatch.setattr(main_module, "_run_with_signals", _fail_async)

    with pytest.raises(SystemExit) as exc:
        cli.main()

    assert exc.value.code not in (0, None)
    err = capsys.readouterr().err
    assert "setup is not finished" in err
    assert "placeholder" in err
    assert "harvey setup" in err


def test_harvey_run_with_no_terminal_starts_the_heartbeat_once_set_up(project, monkeypatch):
    _write_config(project, REAL_SENDER)
    monkeypatch.setattr(sys, "argv", ["harvey", "run"])
    monkeypatch.setattr(sys, "stdin", io.StringIO(""))
    monkeypatch.setattr(setup_mod, "run_setup", _fail_async)
    started = []

    async def fake_heartbeat():
        started.append(True)

    monkeypatch.setattr(main_module, "_run_with_signals", fake_heartbeat)

    cli.main()

    assert started == [True]


def test_harvey_run_in_a_terminal_still_opens_the_wizard(project, monkeypatch):
    _write_config(project, PLACEHOLDER_SENDER)
    monkeypatch.setattr(sys, "argv", ["harvey", "run"])

    class Terminal(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.setattr(sys, "stdin", Terminal(""))
    monkeypatch.setattr(main_module, "_run_with_signals", _fail_async)
    opened = []

    async def fake_wizard():
        opened.append(True)

    monkeypatch.setattr(setup_mod, "run_setup", fake_wizard)

    cli.main()

    assert opened == [True]


def test_harvey_run_does_not_start_beside_another_heartbeat(
        project, terminal_agent, monkeypatch, capsys):
    _write_config(project, REAL_SENDER)
    monkeypatch.setattr(main_module, "_run_with_signals", _fail_async)

    with pytest.raises(SystemExit) as exc:
        main_module.main()

    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "already running" in err
    assert f"PID {terminal_agent}" in err


def test_harvey_run_holds_the_lock_while_it_runs_and_clears_an_old_stop_request(
        project, monkeypatch):
    _write_config(project, REAL_SENDER)
    agent_lock.STOP_FILE.parent.mkdir(parents=True)
    agent_lock.STOP_FILE.touch()
    seen = {}

    async def heartbeat_running():
        seen["holder"] = agent_lock.holder()
        seen["stop_file"] = agent_lock.STOP_FILE.exists()

    monkeypatch.setattr(main_module, "_run_with_signals", heartbeat_running)
    main_module.main()

    assert seen == {"holder": os.getpid(), "stop_file": False}
    assert agent_lock.holder() is None


def test_the_heartbeat_stops_when_the_dashboard_asks(project, monkeypatch):
    monkeypatch.setattr(main_module, "STOP_POLL_SECONDS", 0.01)
    # Where the event loop cannot take signal handlers (Windows), the
    # fallback must not leave a process-wide handler behind.
    monkeypatch.setattr(signal, "signal", lambda *args: None)
    agent_lock.STOP_FILE.parent.mkdir(parents=True)

    async def heartbeat(stop_event):
        await stop_event.wait()

    monkeypatch.setattr(main_module, "heartbeat", heartbeat)

    async def run():
        task = asyncio.ensure_future(main_module._run_with_signals())
        await asyncio.sleep(0.05)
        assert not task.done()
        agent_lock.STOP_FILE.touch()
        await asyncio.wait_for(task, timeout=5)

    asyncio.run(run())
