"""Interactive setup wizard — walks you through everything Harvey needs."""

import asyncio
import getpass
import json
import logging
import re
import shutil
from pathlib import Path

import yaml

from pydantic import ValidationError

from harvey.brain import Brain
from harvey.config import BrainConfig, sender_is_placeholder
from harvey.state import StateManager

logger = logging.getLogger("harvey.setup")

from harvey.paths import PROJECT_ROOT
ENV_FILE = PROJECT_ROOT / ".env"
ENV_EXAMPLE = PROJECT_ROOT / ".env.example"
CONFIG_FILE = PROJECT_ROOT / "harvey.yaml"
LOCAL_CONFIG_FILE = PROJECT_ROOT / "harvey.local.yaml"
PLACEHOLDER_PRODUCTS = ("", "Your Product")

# The channels.email.provider values: the .env keys each one reads, and what
# the user does next to connect it.
EMAIL_PROVIDERS = {
    "gmail": {
        "summary": "a Gmail or Google Workspace mailbox (recommended)",
        "env": ("GMAIL_CLIENT_ID", "GMAIL_CLIENT_SECRET"),
        "next": (
            "In .env, set GMAIL_CLIENT_ID and GMAIL_CLIENT_SECRET from a Google Cloud",
            "OAuth client of type 'Desktop app', with the Gmail API enabled.",
            "Then run 'harvey gmail auth' once to sign in, and 'harvey gmail test'.",
        ),
    },
    "microsoft": {
        "summary": "a Microsoft 365 or Outlook mailbox",
        "env": ("M365_CLIENT_ID", "M365_TENANT_ID"),
        "next": (
            "In .env, set M365_CLIENT_ID and M365_TENANT_ID from an Entra ID app",
            "registration (docs/microsoft365.md has the steps; no client secret).",
            "Then run 'harvey microsoft auth', signing in as the sender's mailbox,",
            "and 'harvey microsoft test'.",
        ),
    },
    "smtp": {
        "summary": "any other mailbox with SMTP and IMAP access",
        "env": ("SMTP_HOST", "SMTP_USERNAME", "SMTP_PASSWORD"),
        "next": (
            "In .env, set SMTP_HOST, SMTP_USERNAME and SMTP_PASSWORD for the sender's",
            "mailbox. Replies are read over IMAP with the same host and login; set",
            "the IMAP_* values only if they differ.",
        ),
    },
    "instantly": {
        "summary": "an Instantly account (legacy)",
        "env": ("INSTANTLY_API_KEY",),
        "next": (
            "In .env, set INSTANTLY_API_KEY from Instantly (Settings → Integrations).",
            "API access needs Instantly's Growth plan.",
        ),
    },
}


def _print_harvey(message: str):
    """Print a message as the agent."""
    print(f"\n  Agent: {message}")


def _print_step(step: int, total: int, title: str):
    """Print a step header."""
    print(f"\n{'─'*60}")
    print(f"  Step {step}/{total}: {title}")
    print(f"{'─'*60}")


def _ask(prompt: str, default: str = "", required: bool = True, secret: bool = False) -> str:
    """Ask the user a question. secret=True hides input (passwords, API keys)."""
    suffix = f" [{default}]" if default else ""
    reader = getpass.getpass if secret else input
    while True:
        try:
            answer = reader(f"\n  → {prompt}{suffix}: ").strip()
        except (EOFError, KeyboardInterrupt):
            print("\n\n  Setup cancelled.")
            raise SystemExit(1)

        if not answer and default:
            return default
        if not answer and required:
            print("    (required — please enter a value)")
            continue
        return answer


def _ask_yes_no(prompt: str, default: bool = True) -> bool:
    """Ask a yes/no question."""
    suffix = " [Y/n]" if default else " [y/N]"
    try:
        answer = input(f"\n  → {prompt}{suffix}: ").strip().lower()
    except (EOFError, KeyboardInterrupt):
        print("\n\n  Setup cancelled.")
        raise SystemExit(1)

    if not answer:
        return default
    return answer in ("y", "yes")


def _check_claude_cli() -> bool:
    """Check if Claude CLI is installed and accessible."""
    return shutil.which("claude") is not None


def _check_codex_cli() -> bool:
    """Check if Codex CLI is installed and accessible."""
    return shutil.which("codex") is not None


async def _test_claude(brain: Brain) -> bool:
    """Test that the configured brain answers (Claude or Codex)."""
    response = await brain.think(
        "Respond with exactly: HARVEY_READY",
        session_id="harvey-setup-test",
    )
    return "HARVEY_READY" in response


def _ask_brain_config() -> BrainConfig:
    """Ask which subscription Harvey thinks with. Claude is the default."""
    _print_harvey("I think with an AI subscription you already pay for:")
    print("    claude — your Claude plan, via Claude Code (default)")
    print("    codex  — your ChatGPT plan, via the Codex CLI")
    while True:
        provider = _ask("Which one? (claude/codex)", default="claude").lower()
        if provider == "codex":
            from harvey.codex import CodexError, require_supported_platform
            try:
                require_supported_platform()
            except CodexError as e:
                print(f"    ({e})")
                continue
        if provider in ("claude", "codex"):
            break
        print("    (type claude or codex)")
    if provider == "codex":
        from harvey.codex import SUGGESTED_MODEL
        print(f"    {SUGGESTED_MODEL} is the Codex model verified as text-only for this agent")
        print("    (no code-execution tools). Press Enter to use it, or type another.")
    while True:
        if provider == "codex":
            model = _ask("Model", default=SUGGESTED_MODEL, required=False)
        else:
            model = _ask("Model (leave blank for the default)", required=False)
        try:
            return BrainConfig(provider=provider, model=model)
        except ValidationError:
            print("    (that doesn't look like a model name — try again or leave blank)")


def _read_yaml(path: Path) -> dict:
    try:
        with open(path, encoding="utf-8") as f:
            data = yaml.safe_load(f)
    except (OSError, yaml.YAMLError):
        return {}
    return data if isinstance(data, dict) else {}


def _product_configured(config: dict) -> bool:
    name = (config.get("product") or {}).get("name") or ""
    return str(name).strip() not in PLACEHOLDER_PRODUCTS


def _current_provider(config: dict) -> str:
    """The email provider the wizard offers by default: the one ``config``
    names. A config that names none runs on instantly, the config loader's
    default; no config, or a name the agent does not know, gets gmail."""
    if not config:
        return "gmail"
    email = (config.get("channels") or {}).get("email") or {}
    provider = str(email.get("provider") or "instantly").strip().lower()
    return provider if provider in EMAIL_PROVIDERS else "gmail"


def _read_env() -> dict[str, str]:
    """The KEY=value pairs in ENV_FILE, or {} when it does not exist."""
    values: dict[str, str] = {}
    if ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, _, value = line.partition("=")
                values[key.strip()] = value.strip()
    return values


def _changed_scalars(old: dict, new: dict, path: tuple = ()):
    """Yield (path, value) for each scalar in ``new`` that differs from
    ``old``. Raise ValueError for any other difference."""
    if set(old) - set(new):
        raise ValueError("a key was removed")
    for key, value in new.items():
        here = path + (key,)
        if key not in old:
            raise ValueError("a key was added")
        if isinstance(value, dict) and isinstance(old[key], dict):
            yield from _changed_scalars(old[key], value, here)
        elif value != old[key]:
            if isinstance(value, (dict, list)) or isinstance(old[key], (dict, list)):
                raise ValueError("a block changed")
            yield here, value


def _set_scalar(lines: list[str], path: tuple, value) -> bool:
    """Replace the value on the line that holds ``path``, keeping any
    trailing comment. False when the line cannot be found."""
    start, parent, found = 0, -1, None
    for key in path:
        found, child = None, None
        key_re = re.compile(rf"""["']?{re.escape(str(key))}["']?:(\s|$)""")
        for i in range(start, len(lines)):
            stripped = lines[i].lstrip()
            if not stripped or stripped.startswith("#"):
                continue
            indent = len(lines[i]) - len(stripped)
            if indent <= parent:
                break
            if child is None:
                child = indent
            if indent == child and key_re.match(stripped):
                found = i
                break
        if found is None:
            return False
        start, parent = found + 1, child
    line = lines[found]
    head, rest = line[:line.index(":") + 1], line[line.index(":") + 1:]
    comment = re.match(r"\s*.*?(\s+#.*)?$", rest).group(1) or ""
    lines[found] = f"{head} {json.dumps(value, ensure_ascii=False)}{comment}"
    return True


def _edited_in_place(path: Path, data: dict) -> str | None:
    """The file at ``path`` with only its changed scalar values edited, so it
    keeps its comments (the tracked harvey.yaml explains its settings in
    them), or None when that cannot reproduce ``data`` exactly."""
    old = _read_yaml(path)
    if not old:
        return None
    try:
        changes = list(_changed_scalars(old, {k: v for k, v in data.items() if k in old}))
        lines = path.read_text(encoding="utf-8").splitlines()
        if not all(_set_scalar(lines, p, v) for p, v in changes):
            return None
        edited = "\n".join(lines) + "\n"
        added = {k: v for k, v in data.items() if k not in old}
        if added:
            edited += yaml.dump(added, default_flow_style=False, sort_keys=False)
        return edited if yaml.safe_load(edited) == data else None
    except (ValueError, yaml.YAMLError):
        return None


def _save_yaml(path: Path, data: dict):
    edited = _edited_in_place(path, data)
    if edited is None:
        edited = yaml.dump(data, default_flow_style=False, sort_keys=False)
    path.write_text(edited, encoding="utf-8")


async def _test_instantly(api_key: str) -> bool:
    """Test the Instantly API key."""
    import httpx
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.get(
                "https://api.instantly.ai/api/v2/accounts",
                headers={"Authorization": f"Bearer {api_key}"},
            )
            return resp.status_code == 200
    except Exception:
        return False


class SetupWizard:
    def __init__(self):
        self.env_vars: dict[str, str] = {}
        self.config: dict = {}
        self.config_file: Path | None = None
        self.brain_config = BrainConfig()
        # Chosen in the email step, which runs before self.config is loaded;
        # _write_config puts it in channels.email.provider.
        self.email_provider = ""

    def _config_file(self) -> Path:
        """The file the agent reads: harvey.local.yaml wins when it exists."""
        if self.config_file is None:
            self.config_file = (LOCAL_CONFIG_FILE if LOCAL_CONFIG_FILE.exists()
                                else CONFIG_FILE)
        return self.config_file

    async def run(self):
        """Run the full interactive setup."""
        print(f"""
╔══════════════════════════════════════════════════════════╗
║                                                          ║
║   SourceContacts Outbound setup                          ║
║   Let's get the agent set up.                            ║
║                                                          ║
╚══════════════════════════════════════════════════════════╝""")

        _print_harvey("This sets up the SourceContacts outbound agent.")
        _print_harvey("I'll walk you through each step.")
        _print_harvey("This takes about 5 minutes.\n")

        total_steps = 6

        # Step 1: Check prerequisites
        _print_step(1, total_steps, "Checking Prerequisites")
        await self._check_prerequisites()

        # Step 2: Choose the email provider
        _print_step(2, total_steps, "Email Provider")
        await self._setup_email_platform()

        # Step 3: LinkedIn (optional)
        _print_step(3, total_steps, "LinkedIn (Optional)")
        self._setup_linkedin()

        # Step 4: Cloudflare crawling (optional)
        _print_step(4, total_steps, "Website Crawling (Optional)")
        self._setup_cloudflare()

        # Step 5: Product and sender
        _print_step(5, total_steps, "Product and Sender")
        await self._setup_product()

        # Step 6: Configure behavior
        _print_step(6, total_steps, "Configure Behavior")
        self._setup_behavior()

        # Write everything
        self._write_env()
        self._write_config()

        # Final summary
        await self._print_summary()

    async def _check_prerequisites(self):
        """Pick the brain provider and verify its CLI is installed and working."""
        self.brain_config = _ask_brain_config()
        if self.brain_config.provider == "codex":
            await self._check_codex()
        else:
            await self._check_claude()

    async def _check_claude(self):
        # Check Claude CLI
        print("\n  Checking Claude Code CLI...", end=" ")
        if _check_claude_cli():
            print("✓ Found")
        else:
            print("✗ Not found")
            _print_harvey("I need Claude Code CLI to think. Install it from:")
            print("         https://claude.ai/download")
            print("\n         After installing, run 'claude login' to authenticate,")
            print("         then re-run this setup.")
            raise SystemExit(1)

        # Test headless mode
        print("  Testing Claude headless mode...", end=" ", flush=True)
        state = StateManager()
        await state.init_db()
        brain = Brain(state, self.brain_config)
        if await _test_claude(brain):
            print("✓ Working")
        else:
            print("✗ Failed")
            _print_harvey("Claude CLI is installed but headless mode isn't working.")
            _print_harvey("Make sure you're logged in: run 'claude login'")
            print("\n         Also verify your Max subscription is active.")
            if not _ask_yes_no("Continue anyway?", default=False):
                raise SystemExit(1)
        self._check_python_packages()

    async def _check_codex(self):
        from harvey.codex import (
            CODEX_INSTALL_HINT, CodexError, check_cli_version, check_native_auth,
        )

        print("\n  Checking Codex CLI...", end=" ")
        if _check_codex_cli():
            print("✓ Found")
        else:
            print("✗ Not found")
            _print_harvey("I need the Codex CLI to think with your ChatGPT plan:")
            print(f"         {CODEX_INSTALL_HINT}")
            print("\n         Then run 'codex login', choose 'Sign in with ChatGPT',")
            print("         and re-run this setup.")
            raise SystemExit(1)

        print("  Checking Codex CLI version...", end=" ")
        try:
            print(f"✓ {check_cli_version()}")
        except CodexError as e:
            print("✗ Not supported")
            _print_harvey(str(e))
            raise SystemExit(1)

        print("  Checking Codex ChatGPT login...", end=" ")
        try:
            check_native_auth()
            print("✓ Found")
        except CodexError as e:
            print("✗ Not ready")
            _print_harvey(str(e))
            raise SystemExit(1)

        # A real (subscription, not API-billed) call through the same
        # isolated runtime Harvey uses for every prompt.
        print("  Testing Codex (isolated, no tools)...", end=" ", flush=True)
        state = StateManager()
        await state.init_db()
        brain = Brain(state, self.brain_config)
        if await _test_claude(brain):
            print("✓ Working")
        else:
            print("✗ Failed")
            _print_harvey("Codex is installed but the test call failed. The log")
            _print_harvey("above says why (login, plan limits, or isolation).")
            if not _ask_yes_no("Continue anyway?", default=False):
                raise SystemExit(1)
        self._check_python_packages()

    def _check_python_packages(self):
        # Check Python packages
        print("  Checking Python dependencies...", end=" ")
        missing = []
        for pkg in ["httpx", "aiosqlite", "yaml", "pydantic", "bs4"]:
            try:
                __import__(pkg)
            except ImportError:
                missing.append(pkg)
        if not missing:
            print("✓ All installed")
        else:
            print(f"✗ Missing: {', '.join(missing)}")
            print("\n  Run: pip install -r requirements.txt")
            if not _ask_yes_no("Continue anyway?", default=False):
                raise SystemExit(1)

        _print_harvey("Prerequisites look good. Let's keep going.")

    async def _setup_email_platform(self):
        """Choose channels.email.provider and say how to connect it. Its
        credentials go in .env, never in the YAML config."""
        current = _current_provider(_read_yaml(self._config_file()))
        _print_harvey("I send email and read replies through one provider:")
        for name, provider in EMAIL_PROVIDERS.items():
            print(f"    {name:<9} — {provider['summary']}")
        while True:
            choice = _ask("Which one? (gmail/microsoft/smtp/instantly)",
                          default=current).lower()
            if choice in EMAIL_PROVIDERS:
                break
            print("    (type gmail, microsoft, smtp or instantly)")
        self.email_provider = choice

        if choice == "instantly":
            await self._setup_instantly()
            return
        # Empty entries show the user which keys to fill in; _write_env never
        # blanks a value .env already holds.
        for key in EMAIL_PROVIDERS[choice]["env"]:
            self.env_vars.setdefault(key, "")
        _print_harvey(f"To connect the {choice} mailbox:")
        for line in EMAIL_PROVIDERS[choice]["next"]:
            print(f"    {line}")

    async def _setup_instantly(self):
        """Ask for the Instantly API key and test it."""
        _print_harvey("Instantly sends campaigns and replies itself, so they do not")
        _print_harvey("wait in the Outbox for your approval.")

        has_instantly = _ask_yes_no("Do you have an Instantly account?")

        if has_instantly:
            api_key = _ask("Instantly API key (from Settings → Integrations; input hidden)", secret=True)
            self.env_vars["INSTANTLY_API_KEY"] = api_key

            # Test the key
            print("\n  Testing API key...", end=" ", flush=True)
            if await _test_instantly(api_key):
                print("✓ Connected")
                _print_harvey("Perfect. I can send campaigns through Instantly now.")
            else:
                print("✗ Failed")
                _print_harvey("Couldn't connect. The key might be wrong, or you might")
                _print_harvey("need the Growth plan for API access. I'll save it anyway —")
                _print_harvey("you can fix it later in .env.")
        else:
            _print_harvey("No problem. You'll need one eventually to send emails.")
            _print_harvey("Sign up at https://instantly.ai (Growth plan for API access).")
            _print_harvey("Add your API key to .env later as INSTANTLY_API_KEY.")
            self.env_vars["INSTANTLY_API_KEY"] = ""

    def _setup_linkedin(self):
        """Configure LinkedIn credentials."""
        _print_harvey("I can search LinkedIn to find prospects matching your ICP.")
        _print_harvey("I'll log into your LinkedIn account using a browser, with")
        _print_harvey("conservative rate limits and human-like pacing.")
        print("\n  ⚠  Heads up: automating LinkedIn violates their Terms of Service.")
        print("     Accounts doing this can be restricted or banned. Only use an")
        print("     account you're comfortable putting at risk, and keep the")
        print("     default rate limits. This is entirely optional.")

        use_linkedin = _ask_yes_no("Set up LinkedIn prospecting anyway?", default=False)

        if use_linkedin:
            email = _ask("LinkedIn email/username")
            password = _ask("LinkedIn password (input hidden)", secret=True)
            self.env_vars["LINKEDIN_EMAIL"] = email
            self.env_vars["LINKEDIN_PASSWORD"] = password

            _print_harvey("Got it. I'll stay well under the rate limits and behave")
            _print_harvey("like a careful human, but the ToS risk is yours to own.")
        else:
            _print_harvey("That's fine. I can still find prospects via Google")
            _print_harvey("and company websites. You can add LinkedIn later.")
            self.env_vars["LINKEDIN_EMAIL"] = ""
            self.env_vars["LINKEDIN_PASSWORD"] = ""

    def _setup_cloudflare(self):
        """Configure Cloudflare Browser Rendering for deep crawling."""
        _print_harvey("When I train on a product website, I can crawl it deeply")
        _print_harvey("using Cloudflare's Browser Rendering API. This means I can")
        _print_harvey("handle JavaScript-heavy sites and crawl hundreds of pages.")
        _print_harvey("It's $5/month for ~12,000 pages. Totally optional.")

        use_cloudflare = _ask_yes_no("Set up Cloudflare crawling?", default=False)

        if use_cloudflare:
            account_id = _ask("Cloudflare Account ID")
            api_token = _ask("Cloudflare API Token (needs Browser Rendering - Edit permission; input hidden)", secret=True)
            self.env_vars["CLOUDFLARE_ACCOUNT_ID"] = account_id
            self.env_vars["CLOUDFLARE_API_TOKEN"] = api_token
            _print_harvey("Nice. I'll use Cloudflare for deep crawling during training.")
        else:
            _print_harvey("No problem. I'll use my built-in crawler instead. It works")
            _print_harvey("great for most sites — just can't render JavaScript.")
            self.env_vars["CLOUDFLARE_ACCOUNT_ID"] = ""
            self.env_vars["CLOUDFLARE_API_TOKEN"] = ""

    async def _setup_product(self):
        """Train Harvey on the product — either via URL or manual entry —
        unless the config already describes one. Then ask for the sender."""
        existing = _read_yaml(self._config_file())
        if _product_configured(existing):
            _print_harvey(f"{self._config_file().name} already describes "
                          f"{existing['product']['name']}.")
            _print_harvey("Its product, offer and ICP stay as they are; nothing is trained.")
            self.config = existing
            self._ask_sender()
            return

        _print_harvey("Now the important part — I need to learn about what you're selling.")
        _print_harvey("I can either crawl your website and figure it out myself,")
        _print_harvey("or you can tell me the basics manually.\n")

        method = _ask(
            "Train from website URL or enter manually? (url/manual)",
            default="url",
        ).lower()

        if method in ("url", "u", "website"):
            url = _ask("Your product's website URL (e.g. https://yourcompany.com)")

            _print_harvey(f"Give me a minute — I'm going to crawl {url}")
            _print_harvey("and learn everything I can about your product.\n")

            from harvey.trainer import Trainer
            trainer = Trainer(brain_config=self.brain_config)
            # As with 'harvey train', the tracked harvey.yaml is left alone.
            self.config = await trainer.train(url, str(LOCAL_CONFIG_FILE)) or {}

            if self.config:
                self.config_file = LOCAL_CONFIG_FILE
                _print_harvey("Training complete! I've got a solid understanding")
                _print_harvey(f"of your product now. Check {LOCAL_CONFIG_FILE.name} to review")
                _print_harvey("what I learned — tweak anything that looks off.")
                _print_harvey(f"While {LOCAL_CONFIG_FILE.name} exists, it is used instead of harvey.yaml.")
                self._ask_sender()
                return

            _print_harvey("Hmm, had trouble with that URL. Let's do it manually.")

        # Manual entry
        _print_harvey("I'll ask you a few questions about your product.\n")

        company = _ask("Company name")
        product = _ask("Product/service name")
        description = _ask("One-line description (what does it do, who is it for?)")
        pricing = _ask("Pricing info", default="Contact for pricing")

        print("\n  Enter 3-5 key benefits (one per line, empty line to finish):")
        benefits = []
        while True:
            b = _ask(f"  Benefit {len(benefits) + 1}", required=False)
            if not b:
                break
            benefits.append(b)

        _print_harvey("Now let's define your ideal customer.\n")

        industries = _ask("Target industries (comma-separated)").split(",")
        industries = [i.strip() for i in industries if i.strip()]

        titles = _ask("Decision-maker titles (comma-separated)").split(",")
        titles = [t.strip() for t in titles if t.strip()]

        company_size = _ask("Target company size", default="10-200 employees")
        geography = _ask(
            "Target geography (for a city, include the state/country, "
            "e.g. 'Solon, Ohio' — an unqualified city name can silently "
            "geocode to the wrong place)",
            default="United States",
        ).split(",")
        geography = [g.strip() for g in geography if g.strip()]

        _print_harvey("Now let's talk about your offer — what happens when someone's interested?\n")

        primary_offer = _ask(
            "What's your main offer? (e.g., 'SaaS subscription at $99/mo', 'Marketing retainer')",
            required=False,
        )
        entry_offer = _ask(
            "Any low-commitment entry offer? (e.g., 'Free trial', 'Free audit', 'Sample report')",
            default="",
            required=False,
        )

        print("\n  What's the goal when someone shows interest?")
        print("    1. Book a call")
        print("    2. Start a free trial")
        print("    3. Just get a reply / start a conversation")
        goal_choice = _ask("Goal (1/2/3)", default="1")
        goal_map = {"1": "book_call", "2": "start_trial", "3": "get_reply"}
        goal = goal_map.get(goal_choice, "book_call")

        booking_method = "suggest_times"
        booking_url = ""
        meeting_duration = "15 minutes"
        meeting_owner = ""

        if goal == "book_call":
            has_calendar = _ask_yes_no("Do you have a calendar booking link (Calendly, Cal.com, etc.)?")
            if has_calendar:
                booking_url = _ask("Booking URL")
                booking_method = "calendar_link"
            else:
                print("\n  How should the agent suggest meeting times?")
                print("    1. Suggest specific times ('How about Thursday at 2pm?')")
                print("    2. Ask for their preference ('What does your calendar look like?')")
                method_choice = _ask("Method (1/2)", default="1")
                booking_method = "suggest_times" if method_choice == "1" else "ask_preference"

            meeting_duration = _ask("How long is the call?", default="15 minutes")
            meeting_owner = _ask("Who takes the meeting? (your name or role)", required=False)

        self.config = {
            "persona": {
                "name": "",
                "company": company,
                "role": "",
                "email": "",
                "linkedin": "",
                "tone": "professional, consultative, confident",
            },
            "product": {
                "name": product,
                "description": description,
                "pricing": pricing,
                "key_benefits": benefits or ["Benefit 1"],
                "objection_responses": {},
                "offer": {
                    "primary": primary_offer or "",
                    "entry": entry_offer or "",
                    "goal": goal,
                    "booking_method": booking_method,
                    "booking_url": booking_url,
                    "meeting_duration": meeting_duration,
                    "meeting_owner": meeting_owner or "",
                },
            },
            "icp": {
                "industries": industries or ["Technology"],
                "company_size": company_size,
                "titles": titles or ["VP", "Director"],
                "geography": geography,
            },
            "channels": {
                "email": {
                    "enabled": True,
                    "provider": self.email_provider or "gmail",
                    "max_daily_sends": 50,
                    "require_approval": True,
                },
                "linkedin": {
                    "enabled": bool(self.env_vars.get("LINKEDIN_EMAIL")),
                    "max_daily_connections": 20,
                    "max_daily_messages": 10,
                },
            },
            "usage": {
                "max_daily_claude_percent": 80,
                "heartbeat_interval_minutes": 15,
                "quiet_hours": {
                    "start": "22:00",
                    "end": "07:00",
                    "timezone": "America/New_York",
                },
            },
        }

        self._ask_sender()
        _print_harvey("Got it. I have everything I need about your product.")

    def _ask_sender(self):
        """Write the sender's name, email and role into self.config."""
        persona = self.config.setdefault("persona", {})
        keep = not sender_is_placeholder(persona)
        _print_harvey("Who sends the emails? Use a real person and a mailbox")
        _print_harvey("on a dedicated sending domain, not your main one.\n")
        while True:
            name = _ask("Sender's name (what prospects see)",
                        default=persona.get("name", "") if keep else "")
            email = _ask("Sender's email address",
                         default=persona.get("email", "") if keep else "")
            role = _ask("Sender's title/role",
                        default=persona.get("role", "") if keep else "Business Development")
            answer = {**persona, "name": name, "email": email, "role": role}
            if not sender_is_placeholder(answer):
                persona.update(name=name, email=email, role=role)
                return
            print("    (that still looks like a placeholder — use a real name, role and mailbox)")

    def _setup_behavior(self):
        """Configure Harvey's operational behavior."""
        _print_harvey("Last thing — a few settings for how I operate.\n")

        # The defaults are what the config already holds, so pressing Enter
        # keeps them.
        usage = self.config.get("usage") or {}
        quiet = usage.get("quiet_hours") or {}
        email = self.config.setdefault("channels", {}).setdefault("email", {})
        default_pct = usage.get("max_daily_claude_percent", 80)
        default_interval = usage.get("heartbeat_interval_minutes", 15)
        default_sends = email.get("max_daily_sends", 50)

        # Usage limit
        print("  I track my own Claude usage so I don't eat your whole daily quota.")
        usage_pct = _ask(
            "Max % of daily Claude usage I can consume",
            default=str(default_pct),
        )
        try:
            usage_pct = min(100.0, max(1.0, float(usage_pct)))
        except ValueError:
            print(f"    (didn't catch that — using {default_pct})")
            usage_pct = default_pct

        # Heartbeat interval
        print("\n  I wake up on a schedule to check for work.")
        interval = _ask(
            "How often should I check for work (minutes)?",
            default=str(default_interval),
        )
        try:
            interval = max(1, int(interval))
        except ValueError:
            print(f"    (didn't catch that — using {default_interval})")
            interval = default_interval

        # Quiet hours
        print("\n  I won't send emails or do outreach during quiet hours.")
        quiet_start = _ask("Quiet hours start (24h format)",
                           default=quiet.get("start", "22:00"))
        quiet_end = _ask("Quiet hours end (24h format)", default=quiet.get("end", "07:00"))
        timezone = _ask("Your timezone", default=quiet.get("timezone", "America/New_York"))

        # Daily send limit
        daily_sends = _ask(
            "Max emails to send per day",
            default=str(default_sends),
        )
        try:
            daily_sends = max(1, int(daily_sends))
        except ValueError:
            print(f"    (didn't catch that — using {default_sends})")
            daily_sends = default_sends
        if daily_sends > 200:
            print("\n  ⚠  200+ sends/day from a fresh domain will torch your")
            print("     deliverability. Warm up gradually (see README).")

        self.config["usage"] = {
            **usage,
            "max_daily_claude_percent": usage_pct,
            "heartbeat_interval_minutes": interval,
            "quiet_hours": {
                **quiet,
                "start": quiet_start,
                "end": quiet_end,
                "timezone": timezone,
            },
        }
        email["max_daily_sends"] = daily_sends

        _print_harvey("Perfect. All configured.")

    def _write_env(self):
        """Write the .env file, preserving any existing variables we didn't touch."""
        # Wizard answers win, but never blank out a previously-set value
        # (e.g. re-running setup and skipping the LinkedIn step).
        merged = _read_env()
        for key, value in self.env_vars.items():
            if value or key not in merged:
                merged[key] = value

        lines = [f"{key}={value}" for key, value in merged.items()]
        # UTF-8, as python-dotenv reads it.
        ENV_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            ENV_FILE.chmod(0o600)  # credentials — owner read/write only
        except OSError:
            pass
        logger.info(f"Wrote {ENV_FILE}")

    def _write_config(self):
        """Save self.config, which holds every answer, to the file the agent reads."""
        from harvey.trainer import brain_section

        if not self.config:
            return
        self.config["brain"] = brain_section(self.brain_config)
        if self.email_provider:
            email = self.config.setdefault("channels", {}).setdefault("email", {})
            # Set only on a change: adding a key the file lacks rewrites it
            # without its comments.
            if (email.get("provider") or "instantly") != self.email_provider:
                email["provider"] = self.email_provider
        path = self._config_file()
        _save_yaml(path, self.config)
        logger.info(f"Wrote {path}")

    async def _print_summary(self):
        """Print final summary and next steps."""
        print(f"""
╔══════════════════════════════════════════════════════════╗
║                                                          ║
║   Setup Complete!                                        ║
║                                                          ║
╚══════════════════════════════════════════════════════════╝
""")

        provider = _current_provider(self.config)
        provider_keys = EMAIL_PROVIDERS[provider]["env"]
        env = _read_env()

        # Show what's configured
        checks = {
            ("Codex CLI (ChatGPT plan)" if self.brain_config.provider == "codex"
             else "Claude Code CLI"): (_check_codex_cli() if self.brain_config.provider == "codex"
                                      else _check_claude_cli()),
            f"Email ({provider}): {', '.join(provider_keys)} in .env":
                all(env.get(key) for key in provider_keys),
            "LinkedIn": bool(self.env_vars.get("LINKEDIN_EMAIL")),
            "Cloudflare Crawl": bool(self.env_vars.get("CLOUDFLARE_ACCOUNT_ID")),
            "Product configured": _product_configured(self.config),
            "Sender filled in": not sender_is_placeholder(self.config.get("persona") or {}),
        }

        for name, ok in checks.items():
            status = "✓" if ok else "–"
            print(f"  {status} {name}")

        connect = "\n".join(f"    {line}" for line in EMAIL_PROVIDERS[provider]["next"])
        # Read as the config loader does: upper-cased.
        country = str(((self.config.get("compliance") or {}).get("precleared") or {})
                      .get("sender_country") or "").strip().upper()
        if country == "US":
            law = """    3. CAN-SPAM (US): include a working unsubscribe and your physical
       postal address in every email, and honour opt-outs within
       10 business days."""
        else:
            law = """    3. UK GDPR and PECR apply to B2B cold email to corporate
       subscribers. PECR treats sole traders and some partnerships
       as individuals, with stricter rules.
       - Include an unsubscribe in every email, and honour it.
       - Write a legitimate interests assessment.
       - Send from a named person, with a real postal address."""

        print(f"""
  Files written:
    - .env (your credentials)
    - {self._config_file().name} (your configuration)

  To connect the {provider} mailbox:
{connect}

  To start the agent:
    harvey run          (or: python -m harvey run)

  To re-train on a different product:
    harvey train https://newproduct.com

  To re-run this setup:
    harvey setup

  Before you send a single email:
    1. Use a dedicated sending domain (not your main domain) with
       SPF, DKIM and DMARC configured.
    2. Warm up any new sending domain for 2-4 weeks before real
       volume, then raise volume slowly.
{law}
    4. This list is not legal advice and does not make the setup
       compliant. A qualified person should sign off before any
       live send.
    See "Legal and deliverability" in the README.
""")
        _print_harvey("Ready. Run 'harvey run' to start the agent.\n")


async def run_setup():
    wizard = SetupWizard()
    await wizard.run()


def main():
    asyncio.run(run_setup())


if __name__ == "__main__":
    main()
