"""First run on the SourceContacts configuration: the setup wizard keeps the
product in harvey.yaml, writes the sender and keeps the conservative limits;
`harvey run` treats the placeholder sender as unconfigured; the ICP matches
the documented buyers; and user-facing errors name the agent, not Harvey."""

import copy
from types import SimpleNamespace

import pytest
import yaml

import harvey.codex as hc
import harvey.config as config_module
import harvey.paths as paths_module
import harvey.setup as setup_mod
import harvey.trainer as trainer_mod
from harvey.agents.scout import Scout
from harvey.config import (
    ConfigError, load_config, project_config_file, sender_is_placeholder,
)
from harvey.main import _needs_setup
from harvey.paths import PROJECT_ROOT

TRACKED = PROJECT_ROOT / "harvey.yaml"
SENDER = {"name": "Alex Smith", "email": "alex@send.sourcecontacts.co.uk",
          "role": "Founder"}


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A throwaway repository folder holding a copy of the tracked harvey.yaml."""
    (tmp_path / "harvey.yaml").write_text(TRACKED.read_text())
    monkeypatch.setattr(setup_mod, "CONFIG_FILE", tmp_path / "harvey.yaml")
    monkeypatch.setattr(setup_mod, "LOCAL_CONFIG_FILE", tmp_path / "harvey.local.yaml")
    monkeypatch.setattr(setup_mod, "ENV_FILE", tmp_path / ".env")
    return tmp_path


def _answers(monkeypatch, answers):
    """Answer input() prompts in order. A blank answer takes the default."""
    answers = iter(answers)
    monkeypatch.setattr("builtins.input", lambda prompt="": next(answers))


class _NoTraining:
    def __init__(self, *args, **kwargs):
        raise AssertionError("the wizard must not train over a configured product")


# ── Setup wizard ──


@pytest.mark.asyncio
async def test_wizard_keeps_the_product_and_limits_and_writes_the_sender(repo, monkeypatch):
    before = yaml.safe_load((repo / "harvey.yaml").read_text())

    async def nothing(self):
        return None

    monkeypatch.setattr(setup_mod.SetupWizard, "_check_prerequisites", nothing)
    monkeypatch.setattr(setup_mod.SetupWizard, "_setup_email_platform", nothing)
    monkeypatch.setattr(trainer_mod, "Trainer", _NoTraining)
    _answers(monkeypatch, [
        "", "",                                   # no LinkedIn, no Cloudflare
        SENDER["name"], SENDER["email"], SENDER["role"],
        "", "", "", "", "", "",                   # Enter on every behaviour default
    ])

    await setup_mod.SetupWizard().run()

    text = (repo / "harvey.yaml").read_text()
    after = yaml.safe_load(text)
    assert after["persona"] == {**before["persona"], **SENDER}
    assert after["product"] == before["product"]
    assert after["icp"] == before["icp"]
    assert after["channels"] == before["channels"]
    assert after["usage"] == before["usage"]
    assert after["usage"]["quiet_hours"] == {
        "start": "19:00", "end": "08:00", "timezone": "Europe/London"}
    assert after["channels"]["email"]["max_daily_sends"] == 20
    assert after["brain"] == {"provider": "claude"}
    # Only the changed values were edited, so the file keeps its comments.
    assert "# gmail (recommended) | microsoft | smtp | instantly" in text
    assert "# fill in: who at SourceContacts takes the call" in text
    assert not (repo / "harvey.local.yaml").exists()
    assert load_config(str(repo / "harvey.yaml")).persona.email == SENDER["email"]


def test_placeholder_sender_answers_are_asked_again(repo, monkeypatch):
    wizard = setup_mod.SetupWizard()
    wizard.config = yaml.safe_load((repo / "harvey.yaml").read_text())
    _answers(monkeypatch, [
        "Your Name", "you@your-sending-domain.example", "",
        SENDER["name"], SENDER["email"], "",
    ])
    wizard._ask_sender()
    assert wizard.config["persona"]["name"] == SENDER["name"]
    assert wizard.config["persona"]["email"] == SENDER["email"]
    assert wizard.config["persona"]["role"] == "Business Development"


def test_rerunning_setup_keeps_a_filled_in_sender_on_enter(repo, monkeypatch):
    wizard = setup_mod.SetupWizard()
    config = yaml.safe_load((repo / "harvey.yaml").read_text())
    config["persona"].update(SENDER)
    wizard.config = config
    _answers(monkeypatch, ["", "", ""])
    wizard._ask_sender()
    assert {k: wizard.config["persona"][k] for k in SENDER} == SENDER


@pytest.mark.asyncio
async def test_training_from_a_url_writes_harvey_local_yaml(repo, monkeypatch):
    """With no product configured, the default answer trains from a URL. It
    writes harvey.local.yaml, as 'harvey train' does, never the tracked file."""
    template = yaml.safe_load((repo / "harvey.yaml").read_text())
    template["product"]["name"] = "Your Product"
    (repo / "harvey.yaml").write_text(yaml.safe_dump(template))
    tracked_before = (repo / "harvey.yaml").read_text()
    trained = copy.deepcopy(template)
    trained["product"]["name"] = "Widgets"
    trained["persona"].update(name="Your Name", email="you@widgets.co.uk")
    seen = {}

    class FakeTrainer:
        def __init__(self, brain_config=None):
            pass

        async def train(self, url, output_path):
            seen["output_path"] = output_path
            with open(output_path, "w") as f:
                yaml.safe_dump(trained, f)
            return copy.deepcopy(trained)

    monkeypatch.setattr(trainer_mod, "Trainer", FakeTrainer)
    _answers(monkeypatch, ["", "https://widgets.co.uk",
                           SENDER["name"], SENDER["email"], SENDER["role"]])
    wizard = setup_mod.SetupWizard()
    await wizard._setup_product()
    wizard._write_config()

    local = repo / "harvey.local.yaml"
    assert seen["output_path"] == str(local)
    assert (repo / "harvey.yaml").read_text() == tracked_before
    written = yaml.safe_load(local.read_text())
    assert written["product"]["name"] == "Widgets"
    assert {k: written["persona"][k] for k in SENDER} == SENDER


def test_save_yaml_rewrites_when_a_block_changes(tmp_path):
    path = tmp_path / "harvey.yaml"
    path.write_text("# note\nicp:\n  titles:\n    - Owner\n")
    setup_mod._save_yaml(path, {"icp": {"titles": ["Owner", "Founder"]}})
    assert yaml.safe_load(path.read_text()) == {"icp": {"titles": ["Owner", "Founder"]}}


# ── First run guard and the placeholder sender ──


@pytest.mark.parametrize("persona, placeholder", [
    (SENDER, False),
    ({"name": "Alex Smith", "email": "alex@münchen-dach.de", "role": "Founder"}, False),
    ({**SENDER, "name": "Your Name"}, True),
    ({**SENDER, "name": ""}, True),
    ({**SENDER, "email": "you@your-sending-domain.example"}, True),
    ({**SENDER, "email": "you@acme.co.uk"}, True),
    ({**SENDER, "email": "alex@example.com"}, True),
    ({**SENDER, "email": "alex"}, True),
    ({**SENDER, "role": "Your role at SourceContacts"}, True),
])
def test_sender_is_placeholder(persona, placeholder):
    assert sender_is_placeholder(persona) is placeholder


def test_tracked_harvey_yaml_ships_with_the_placeholder_sender():
    assert sender_is_placeholder(yaml.safe_load(TRACKED.read_text())["persona"])


@pytest.mark.parametrize("sender, needed", [(None, True), (SENDER, False)])
def test_harvey_run_goes_to_setup_while_the_sender_is_a_placeholder(
        tmp_path, monkeypatch, sender, needed):
    config = yaml.safe_load(TRACKED.read_text())
    if sender:
        config["persona"].update(sender)
    (tmp_path / "harvey.yaml").write_text(yaml.safe_dump(config))
    (tmp_path / ".env").write_text("")
    monkeypatch.setattr(paths_module, "PROJECT_ROOT", tmp_path)
    monkeypatch.setattr(config_module, "_find_config_file",
                        lambda: str(tmp_path / "harvey.yaml"))
    assert _needs_setup() is needed


def test_project_config_file_ignores_the_launch_folder(tmp_path, monkeypatch):
    repo, elsewhere = tmp_path / "repo", tmp_path / "elsewhere"
    repo.mkdir()
    elsewhere.mkdir()
    (repo / "harvey.yaml").write_text("{}")
    (elsewhere / "harvey.local.yaml").write_text("{}")
    (elsewhere / "harvey.yaml").write_text("{}")
    monkeypatch.setattr(config_module, "PROJECT_ROOT", repo)
    monkeypatch.chdir(elsewhere)
    assert project_config_file() == repo / "harvey.yaml"
    (repo / "harvey.local.yaml").write_text("{}")
    assert project_config_file() == repo / "harvey.local.yaml"


# ── ICP ──


@pytest.mark.parametrize("title, matches", [
    ("Founder & CEO", True),
    ("Co-Founder", True),
    ("Chief Revenue Officer", True),
    ("Head of Sales", True),
    ("VP of Sales", True),
    ("VP Sales", True),
    ("RevOps Lead", True),
    ("Head of RevOps", True),
    ("Revenue Operations Manager", True),
    ("Head of Revenue Operations", True),
    ("Head of Cross-Border Partnerships", False),
    ("Software Engineer", False),
])
def test_icp_titles_cover_the_documented_buyers(title, matches):
    """The documented buyers are Founder/CEO, CRO, Head of Sales and RevOps
    lead. The Scout drops any contact whose title does not match."""
    scout = SimpleNamespace(config=load_config(str(TRACKED)))
    assert Scout._title_matches_icp(scout, title) is matches


def test_icp_company_size_is_the_documented_team_size():
    assert load_config(str(TRACKED)).icp.company_size == "5-100 employees"


# ── User-facing messages ──


def test_user_facing_errors_name_the_agent(tmp_path, monkeypatch):
    empty = tmp_path / "harvey.yaml"
    empty.write_text("")
    with pytest.raises(ConfigError) as err:
        load_config(str(empty))
    messages = [str(err.value)]

    monkeypatch.setattr(hc, "find_codex", lambda: None)
    for call in (lambda: hc.CodexClient()._resolve_codex(),
                 lambda: hc.require_supported_version("0.0.1"),
                 lambda: hc.check_native_auth(tmp_path)):
        with pytest.raises(hc.CodexError) as err:
            call()
        messages.append(str(err.value))

    monkeypatch.setattr(hc, "_PLATFORM", "win32")
    with pytest.raises(hc.CodexError) as err:
        hc.require_supported_platform()
    messages.append(str(err.value))

    for message in messages:
        assert "Harvey" not in message, message
    assert "restart the agent" in messages[1]
