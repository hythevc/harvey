"""harvey.yaml and .env are read and written as UTF-8 everywhere.

On Windows with Python 3.11 and 3.12, a text file opened without an encoding
uses cp1252. The fixture below makes every such call use cp1252 here too, so
any reader or writer that leaves the encoding out fails on any platform.
"""

import builtins
from pathlib import Path

import pytest
import yaml
from fastapi.testclient import TestClient

import harvey.dashboard as dash
import harvey.paths as paths_module
import harvey.setup as setup_mod
from harvey.config import ConfigError, load_brain_config, load_config
from harvey.main import setup_problems

TRACKED = paths_module.PROJECT_ROOT / "harvey.yaml"
# "â" is a cp1252 character; "Ł" is encoded in UTF-8 with a byte cp1252 lacks.
NAME = "Siân Łukasiewicz"


@pytest.fixture
def cp1252_default(monkeypatch):
    real_open = builtins.open
    real_read, real_write = Path.read_text, Path.write_text

    def open_(file, mode="r", buffering=-1, encoding=None, *args, **kwargs):
        if "b" not in mode and encoding is None:
            encoding = "cp1252"
        return real_open(file, mode, buffering, encoding, *args, **kwargs)

    def read_text(self, encoding=None, *args, **kwargs):
        return real_read(self, encoding or "cp1252", *args, **kwargs)

    def write_text(self, data, encoding=None, *args, **kwargs):
        return real_write(self, data, encoding or "cp1252", *args, **kwargs)

    monkeypatch.setattr(builtins, "open", open_)
    monkeypatch.setattr(Path, "read_text", read_text)
    monkeypatch.setattr(Path, "write_text", write_text)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A throwaway project folder with a .env and a copy of harvey.yaml."""
    (tmp_path / ".env").write_bytes(b"")
    (tmp_path / "harvey.yaml").write_bytes(TRACKED.read_bytes())
    monkeypatch.setattr(paths_module, "PROJECT_ROOT", tmp_path)
    return tmp_path


def test_a_non_ascii_sender_saved_by_the_wizard_is_read_back_everywhere(repo, cp1252_default):
    path = repo / "harvey.yaml"
    config = setup_mod._read_yaml(path)
    config["persona"].update(name=NAME, email="sian@send.sourcecontacts.co.uk",
                             role="Founder")

    setup_mod._save_yaml(path, config)

    assert NAME.encode("utf-8") in path.read_bytes()
    assert setup_problems(path) == []
    assert load_config(str(path)).persona.name == NAME
    assert setup_mod._read_yaml(path)["persona"]["name"] == NAME
    load_brain_config(str(path))


def test_the_dashboard_reads_harvey_yaml_and_env_as_utf8(repo, cp1252_default, monkeypatch):
    config = yaml.safe_load(TRACKED.read_bytes().decode("utf-8"))
    config["persona"].update(name=NAME, email="sian@send.sourcecontacts.co.uk",
                             role="Founder")
    config["channels"]["email"]["provider"] = "smtp"
    path = repo / "harvey.yaml"
    path.write_bytes(yaml.safe_dump(config, allow_unicode=True).encode("utf-8"))
    (repo / ".env").write_bytes(f"SMTP_USERNAME={NAME}\n".encode("utf-8"))
    monkeypatch.setattr(dash, "PROJECT_ROOT", repo)
    monkeypatch.setattr(dash, "ENV_FILE", repo / ".env")
    monkeypatch.setattr(dash, "DB_PATH", repo / "data" / "harvey.db")
    monkeypatch.setattr(dash, "_resolve_config_file", lambda: path)
    monkeypatch.setattr(dash, "load_dotenv", lambda *args, **kwargs: None)

    with TestClient(dash.app) as client:
        checks = {c["id"]: c for c in client.get("/api/setup-status").json()["checks"]}
    assert checks["config"]["done"] is True
    assert dash._current_provider() == "smtp"
    assert dash._read_env_file()["SMTP_USERNAME"] == NAME

    dash._write_env_file({"IMAP_USERNAME": NAME})
    assert f"IMAP_USERNAME={NAME}".encode("utf-8") in (repo / ".env").read_bytes()


def test_a_config_saved_in_another_encoding_gives_a_config_error(repo):
    path = repo / "harvey.yaml"
    path.write_bytes(b"persona:\n  name: Si\xe2n Jones\n")

    with pytest.raises(ConfigError, match="UTF-8"):
        load_config(str(path))
    with pytest.raises(ConfigError):
        load_brain_config(str(path))
    assert "could not be read" in setup_problems(path)[0]
