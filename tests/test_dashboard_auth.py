"""The dashboard's password: opt-in Basic auth, required off this machine."""

import base64

import pytest
import uvicorn
from fastapi.testclient import TestClient

import harvey.dashboard as dash


def _basic(username: str, password: str) -> dict[str, str]:
    token = base64.b64encode(f"{username}:{password}".encode()).decode()
    return {"Authorization": f"Basic {token}"}


@pytest.fixture
def client():
    with TestClient(dash.app) as c:
        yield c


@pytest.fixture
def password(monkeypatch):
    monkeypatch.setenv("DASHBOARD_PASSWORD", "correct horse")
    monkeypatch.delenv("DASHBOARD_USERNAME", raising=False)
    return "correct horse"


def test_without_a_password_the_dashboard_is_open(client, monkeypatch):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    assert client.get("/").status_code == 200


def test_with_a_password_every_route_asks_to_sign_in(client, password):
    for path in ("/", "/api/setup-status", "/web/app.js"):
        response = client.get(path)
        assert response.status_code == 401
        assert response.headers["www-authenticate"].startswith("Basic ")
    assert client.post("/api/harvey/start").status_code == 401


def test_the_right_username_and_password_get_in(client, password):
    assert client.get("/", headers=_basic("admin", password)).status_code == 200


def test_the_username_can_be_changed(client, password, monkeypatch):
    monkeypatch.setenv("DASHBOARD_USERNAME", "testuser")
    assert client.get("/", headers=_basic("admin", password)).status_code == 401
    assert client.get("/", headers=_basic("testuser", password)).status_code == 200


@pytest.mark.parametrize(
    "header",
    [
        _basic("admin", "wrong")["Authorization"],
        _basic("someone", "correct horse")["Authorization"],
        "Basic not-base64!",
        "Basic " + base64.b64encode(b"no-colon").decode(),
        "Basic " + base64.b64encode(b"\xff\xfe:x").decode(),
        "Bearer correct horse",
        "",
    ],
)
def test_anything_else_is_refused(client, password, header):
    assert client.get("/", headers={"Authorization": header}).status_code == 401


def test_it_will_not_listen_beyond_this_machine_without_a_password(monkeypatch, capsys):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    monkeypatch.setattr(uvicorn, "run", lambda *a, **k: pytest.fail("server started"))
    with pytest.raises(SystemExit) as exit_info:
        dash.start_dashboard(host="0.0.0.0", port=5555)
    assert exit_info.value.code == 2
    assert "DASHBOARD_PASSWORD" in capsys.readouterr().out


@pytest.mark.parametrize("host", ["127.0.0.1", "localhost", "::1"])
def test_on_this_machine_it_starts_without_a_password(monkeypatch, host):
    monkeypatch.delenv("DASHBOARD_PASSWORD", raising=False)
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, **k: started.append(host))
    dash.start_dashboard(host=host, port=5555)
    assert started == [host]


def test_with_a_password_it_listens_beyond_this_machine(monkeypatch, password):
    started = []
    monkeypatch.setattr(uvicorn, "run", lambda app, host, port, **k: started.append(host))
    dash.start_dashboard(host="0.0.0.0", port=8080)
    assert started == ["0.0.0.0"]


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "cross-site"},
        {"Sec-Fetch-Site": "same-site"},
        {"Sec-Fetch-Site": "cross-site", "Origin": "http://testserver"},
        {"Origin": "https://evil.example"},
        {"Origin": "null"},
    ],
)
def test_a_write_sent_from_another_site_is_refused(client, password, headers):
    response = client.post("/api/settings/env", json={}, headers={**_basic("admin", password), **headers})
    assert response.status_code == 403


@pytest.mark.parametrize(
    "headers",
    [
        {"Sec-Fetch-Site": "same-origin"},
        {"Sec-Fetch-Site": "same-origin", "Origin": "https://dashboard.example"},
        {"Origin": "http://testserver"},
        {},
    ],
)
def test_the_dashboards_own_page_and_scripts_can_write(client, password, headers):
    response = client.post("/api/settings/env", json={}, headers={**_basic("admin", password), **headers})
    assert response.status_code == 200


def test_a_link_from_another_site_still_opens_the_dashboard(client, password):
    headers = {**_basic("admin", password), "Sec-Fetch-Site": "cross-site"}
    assert client.get("/", headers=headers).status_code == 200


def test_no_other_site_can_frame_the_dashboard(client, password):
    signed_in = _basic("admin", password)
    responses = [
        client.get("/", headers=signed_in),
        client.get("/"),
        client.post("/api/settings/env", json={}, headers={**signed_in, "Sec-Fetch-Site": "cross-site"}),
    ]
    assert [r.status_code for r in responses] == [200, 401, 403]
    for response in responses:
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["content-security-policy"] == "frame-ancestors 'none'"


@pytest.fixture
def env_file(tmp_path, monkeypatch):
    path = tmp_path / ".env"
    monkeypatch.setattr(dash, "ENV_FILE", path)
    # Saving settings writes into os.environ; setenv makes the test restore these keys.
    for key in ("IMAP_HOST", "REOON_API_KEY"):
        monkeypatch.setenv(key, "")
    return path


@pytest.mark.parametrize("separator", ["\n", "\r", "\v", "\f", "\x1c", "\x85", " ", " "])
def test_a_settings_value_with_a_line_break_is_refused(client, password, env_file, separator):
    value = f"imap.example.org{separator}DASHBOARD_PASSWORD="
    response = client.post("/api/settings/env", json={"IMAP_HOST": value},
                           headers=_basic("admin", password))
    assert response.json() == {"success": False,
                               "message": "IMAP_HOST contains a line break or control character."}
    assert not env_file.exists()
    assert dash._dashboard_password() == password


def test_a_line_separator_already_in_env_does_not_open_the_dashboard(client, password, env_file):
    env_file.write_text("IMAP_HOST=imap.example.org DASHBOARD_PASSWORD=\n", encoding="utf-8")
    response = client.post("/api/settings/env", json={"REOON_API_KEY": "abc"},
                           headers=_basic("admin", password))
    assert response.status_code == 200
    assert "\nDASHBOARD_PASSWORD=" not in env_file.read_text(encoding="utf-8")
    assert client.get("/api/settings").status_code == 401


def test_saving_settings_sets_only_the_saved_keys(client, password, env_file):
    env_file.write_text("DASHBOARD_PASSWORD=\n", encoding="utf-8")
    response = client.post("/api/settings/env", json={"REOON_API_KEY": "  abc  "},
                           headers=_basic("admin", password))
    assert response.status_code == 200
    assert "REOON_API_KEY=abc" in env_file.read_text(encoding="utf-8").split("\n")
    assert dash.os.environ["REOON_API_KEY"] == "abc"
    assert client.get("/api/settings").status_code == 401
