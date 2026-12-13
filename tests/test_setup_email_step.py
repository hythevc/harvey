"""The setup wizard's email step and closing checklist: the provider choice
is written to channels.email.provider with the file's comments kept, the
default is the provider the config already names, approval is never turned
off, secrets stay out of the YAML, and the checklist uses UK wording unless
the sender is in the US."""

import re

import pytest
import yaml

import harvey.setup as setup_mod
import harvey.trainer as trainer_mod
from harvey.paths import PROJECT_ROOT

TRACKED = PROJECT_ROOT / "harvey.yaml"
SENDER = ["Alex Smith", "alex@send.sourcecontacts.co.uk", "Founder"]
BEHAVIOUR_DEFAULTS = [""] * 6
PROVIDER_COMMENT = "# gmail (recommended) | microsoft | smtp | instantly"
SECRET = "sk-test-not-a-real-key-4821"


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """A throwaway repository folder holding a copy of the tracked harvey.yaml."""
    (tmp_path / "harvey.yaml").write_text(
        TRACKED.read_text(encoding="utf-8"), encoding="utf-8")
    monkeypatch.setattr(setup_mod, "CONFIG_FILE", tmp_path / "harvey.yaml")
    monkeypatch.setattr(setup_mod, "LOCAL_CONFIG_FILE", tmp_path / "harvey.local.yaml")
    monkeypatch.setattr(setup_mod, "ENV_FILE", tmp_path / ".env")
    return tmp_path


@pytest.fixture
def offline(monkeypatch):
    """No brain check, no training and no Instantly call."""
    async def nothing(self):
        return None

    class NoTraining:
        def __init__(self, *args, **kwargs):
            raise AssertionError("the wizard must not train over a configured product")

    async def no_network(api_key):
        return False

    monkeypatch.setattr(setup_mod.SetupWizard, "_check_prerequisites", nothing)
    monkeypatch.setattr(trainer_mod, "Trainer", NoTraining)
    monkeypatch.setattr(setup_mod, "_test_instantly", no_network)


def _answers(monkeypatch, answers, secrets=()):
    """Answer input() prompts in order, and getpass() prompts from
    ``secrets``. Returns the input() prompts seen."""
    answers, secrets, prompts = iter(answers), iter(secrets), []

    def fake_input(prompt=""):
        prompts.append(prompt)
        return next(answers)

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr(setup_mod.getpass, "getpass", lambda prompt="": next(secrets))
    return prompts


def _edit(path, old, new):
    text = path.read_text(encoding="utf-8")
    assert old in text
    path.write_text(text.replace(old, new), encoding="utf-8")


def _email_answers(provider):
    """input() answers for the email step: the provider, and for instantly
    'yes, I have an account' (the key itself goes through getpass)."""
    return [provider] + (["y"] if provider == "instantly" else [])


async def _run_wizard(monkeypatch, email_answers, secrets=()):
    prompts = _answers(monkeypatch, [
        *email_answers,
        "", "",                       # no LinkedIn, no Cloudflare
        *SENDER,
        *BEHAVIOUR_DEFAULTS,
    ], secrets)
    await setup_mod.SetupWizard().run()
    return prompts


# ── The provider choice ──


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gmail", "microsoft", "smtp", "instantly"])
async def test_each_provider_is_written_and_the_comments_survive(
        repo, offline, monkeypatch, provider):
    before = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))
    secrets = [SECRET] if provider == "instantly" else []

    await _run_wizard(monkeypatch, _email_answers(provider), secrets)

    text = (repo / "harvey.yaml").read_text(encoding="utf-8")
    after = yaml.safe_load(text)
    assert after["channels"]["email"] == {**before["channels"]["email"], "provider": provider}
    assert re.search(rf'provider: "{provider}"\s+{re.escape(PROVIDER_COMMENT)}', text)
    assert "# native providers: emails wait in the Outbox" in text
    assert "# fill in: who at SourceContacts takes the call" in text
    assert not (repo / "harvey.local.yaml").exists()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["gmail", "microsoft", "smtp"])
async def test_native_providers_list_their_env_keys_in_env(repo, offline, monkeypatch, provider):
    await _run_wizard(monkeypatch, [provider])
    env = setup_mod._read_env()
    for key in setup_mod.EMAIL_PROVIDERS[provider]["env"]:
        assert env[key] == ""
    assert "INSTANTLY_API_KEY" not in env


@pytest.mark.asyncio
@pytest.mark.parametrize("existing", ["gmail", "microsoft", "smtp", "instantly"])
async def test_the_default_is_the_provider_in_the_config(repo, monkeypatch, existing):
    _edit(repo / "harvey.yaml", 'provider: "gmail"', f'provider: "{existing}"')
    prompts = _answers(monkeypatch, [""] + (["n"] if existing == "instantly" else []))
    wizard = setup_mod.SetupWizard()

    await wizard._setup_email_platform()

    assert wizard.email_provider == existing
    assert prompts[0].rstrip().endswith(f"[{existing}]:")


@pytest.mark.asyncio
async def test_enter_keeps_gmail_and_the_email_settings(repo, offline, monkeypatch):
    before = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))
    await _run_wizard(monkeypatch, [""])
    after = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))
    assert after["channels"] == before["channels"]


@pytest.mark.parametrize("config, expected", [
    ({}, "gmail"),
    ({"persona": {"name": "Alex"}}, "instantly"),
    ({"channels": {"email": {"enabled": True}}}, "instantly"),
    ({"channels": {"email": {"provider": "Microsoft"}}}, "microsoft"),
    ({"channels": {"email": {"provider": "woodpecker"}}}, "gmail"),
])
def test_current_provider(config, expected):
    """A config that names no provider runs on instantly, as the config
    loader defaults it; with no config at all the suggestion is gmail."""
    assert setup_mod._current_provider(config) == expected


@pytest.mark.asyncio
async def test_an_unknown_answer_is_asked_again(repo, monkeypatch):
    _answers(monkeypatch, ["outlook", "smtp"])
    wizard = setup_mod.SetupWizard()
    await wizard._setup_email_platform()
    assert wizard.email_provider == "smtp"


# ── Approval and secrets ──


@pytest.mark.asyncio
@pytest.mark.parametrize("approval", ["true", "false"])
@pytest.mark.parametrize("provider", ["microsoft", "instantly"])
async def test_require_approval_is_not_changed(repo, offline, monkeypatch, approval, provider):
    _edit(repo / "harvey.yaml", "require_approval: true", f"require_approval: {approval}")
    secrets = [SECRET] if provider == "instantly" else []

    await _run_wizard(monkeypatch, _email_answers(provider), secrets)

    after = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))
    assert after["channels"]["email"]["require_approval"] is (approval == "true")


@pytest.mark.asyncio
async def test_the_instantly_key_goes_to_env_and_not_to_harvey_yaml(repo, offline, monkeypatch):
    before = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))

    await _run_wizard(monkeypatch, _email_answers("instantly"), [SECRET])

    text = (repo / "harvey.yaml").read_text(encoding="utf-8")
    assert SECRET not in text
    assert set(yaml.safe_load(text)["channels"]["email"]) == set(before["channels"]["email"])
    assert setup_mod._read_env()["INSTANTLY_API_KEY"] == SECRET


@pytest.mark.asyncio
async def test_secrets_already_in_env_stay_there_and_out_of_harvey_yaml(
        repo, offline, monkeypatch, capsys):
    (repo / ".env").write_text(
        f"GMAIL_CLIENT_ID=client-id-123\nGMAIL_CLIENT_SECRET={SECRET}\n", encoding="utf-8")

    await _run_wizard(monkeypatch, ["gmail"])

    assert SECRET not in (repo / "harvey.yaml").read_text(encoding="utf-8")
    env = setup_mod._read_env()
    assert env["GMAIL_CLIENT_ID"] == "client-id-123"
    assert env["GMAIL_CLIENT_SECRET"] == SECRET
    assert "✓ Email (gmail): GMAIL_CLIENT_ID, GMAIL_CLIENT_SECRET in .env" in capsys.readouterr().out


# ── Closing checklist ──


UK_WORDING = (
    "UK GDPR and PECR apply to B2B cold email to corporate",
    "Include an unsubscribe in every email, and honour it.",
    "legitimate interests assessment",
    "Send from a named person, with a real postal address.",
    "A qualified person should sign off before any",
    "Warm up any new sending domain",
)


async def _closing_text(repo, capsys, sender_country=None):
    config = yaml.safe_load((repo / "harvey.yaml").read_text(encoding="utf-8"))
    if sender_country is None:
        del config["compliance"]
    else:
        config["compliance"]["precleared"]["sender_country"] = sender_country
    wizard = setup_mod.SetupWizard()
    wizard.config = config
    await wizard._print_summary()
    return capsys.readouterr().out


@pytest.mark.asyncio
@pytest.mark.parametrize("sender_country", ["GB", "gb", None])
async def test_closing_text_uses_uk_wording(repo, capsys, sender_country):
    out = await _closing_text(repo, capsys, sender_country)
    for phrase in UK_WORDING:
        assert phrase in out
    assert "CAN-SPAM" not in out
    assert "Instantly" not in out
    assert "harvey gmail auth" in out
    assert "compliant" in out and "not legal advice" in out


@pytest.mark.asyncio
async def test_closing_text_names_the_run_subcommand_for_both_commands(repo, capsys):
    out = await _closing_text(repo, capsys, "GB")
    # `python -m harvey` with no subcommand prints the help and exits.
    assert "harvey run          (or: python -m harvey run)" in out
    assert "python -m harvey)" not in out


@pytest.mark.asyncio
@pytest.mark.parametrize("sender_country", ["US", "us"])
async def test_closing_text_keeps_a_can_spam_line_for_a_us_sender(repo, capsys, sender_country):
    out = await _closing_text(repo, capsys, sender_country)
    assert "CAN-SPAM (US)" in out
    assert "physical" in out and "postal address" in out
    assert "UK GDPR" not in out
    assert "PECR" not in out
    assert "A qualified person should sign off before any" in out
    assert "Warm up any new sending domain" in out
