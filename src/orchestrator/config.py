"""User configuration from `config.json` (gitignored) and the process environment.

`config.json` is structured JSON (schema `aao-config-v1`, template `example_config.json`,
walkthrough `spec/config.md`). `Settings` flattens it into the `AAO_*` names the code reads
(`hosts.devbox.ssh` -> `AAO_HOST_devbox_SSH`, `web.headed` -> `AAO_WEB_HEADED`), so an
environment variable of the same name still overrides one value for a single run.
Names are case-insensitive after the prefix. Secrets never go in config.json: an API-key
account names the environment variable that holds its key (`secret_env`).
"""

import json
import os
import shutil
import socket
from dataclasses import dataclass, field
from pathlib import Path

from orchestrator.state import CONFIG_PATH, ROOT

MODES = ("native", "docker", "herdr", "herdr-agent", "ssh", "herdr-remote")
TIERS = ("paid", "free", "api")
SCHEMA = "aao-config-v1"
EXAMPLE_PATH = ROOT / "example_config.json"

# (section, key) in config.json -> flat setting name. Lists become comma lists, booleans 1/0.
FLAT_KEYS = {
    ("local", "label"): "AAO_LOCAL_LABEL",
    ("local", "clis"): "AAO_LOCAL_CLIS",
    ("agents", "permission_mode"): "AAO_PERMISSION_MODE",
    ("agents", "trust_folders"): "AAO_TRUST_FOLDERS",
    ("quotas", "screen_agents"): "AAO_QUOTA_SCREEN_AGENTS",
    ("quotas", "web_targets"): "AAO_QUOTA_WEB_TARGETS",
    ("quotas", "copilot"): "AAO_QUOTA_COPILOT",
    ("quotas", "zai"): "AAO_QUOTA_ZAI",
    ("web", "profile_dir"): "AAO_WEB_PROFILE_DIR",
    ("web", "browser"): "AAO_WEB_BROWSER",
    ("web", "headed"): "AAO_WEB_HEADED",
    ("web", "keep_open"): "AAO_WEB_KEEP_OPEN",
    ("dispatch", "workers"): "AAO_DISPATCH_WORKERS",
    ("e2e", "modes"): "AAO_E2E_MODES",
    ("e2e", "clis"): "AAO_E2E_CLIS",
    ("e2e", "accounts"): "AAO_E2E_ACCOUNTS",
    ("e2e", "web"): "AAO_E2E_WEB",
    ("e2e", "timeout"): "AAO_E2E_TIMEOUT",
    ("e2e", "agent_cwd"): "AAO_E2E_AGENT_CWD",
}
TOP_KEYS = {"state_dir": "AAO_STATE_DIR"}
NONE_WHEN_EMPTY = {"AAO_QUOTA_SCREEN_AGENTS", "AAO_QUOTA_WEB_TARGETS"}   # [] means "read none"
JSON_VALUES = {"AAO_DISPATCH_WORKERS"}
HOST_FIELDS = {"ssh": "SSH", "herdr": "HERDR", "os": "OS", "clis": "CLIS"}
ACCOUNT_FIELDS = {"agent": "AGENT", "plan": "PLAN", "tier": "TIER", "home": "HOME", "secret_env": "SECRET_ENV",
                  "hosts": "HOSTS", "priority": "PRIORITY", "monthly_usd": "MONTHLY_USD"}
SECTIONS = {"schema", "local", "hosts", "accounts", "agents", "quotas", "web", "dispatch", "e2e"} | set(TOP_KEYS)


def _flat_value(name, value):
    if value is None:
        return None
    if name in JSON_VALUES:
        return value if isinstance(value, str) else json.dumps(value)
    if isinstance(value, bool):
        return "1" if value else "0"
    if isinstance(value, (list, tuple)):
        return ",".join(str(v) for v in value) if value else ("none" if name in NONE_WHEN_EMPTY else None)
    return str(value)


def flatten(cfg):
    """config.json document -> {AAO_* name: string value}."""
    flat = {}

    def put(name, value):
        text = _flat_value(name, value)
        if text not in (None, ""):
            flat[name] = text

    for (section, key), name in FLAT_KEYS.items():
        put(name, (cfg.get(section) or {}).get(key))
    for key, name in TOP_KEYS.items():
        put(name, cfg.get(key))
    for cli, model in ((cfg.get("e2e") or {}).get("models") or {}).items():
        put(f"AAO_E2E_MODEL_{cli}", model)
    hosts_cfg = cfg.get("hosts") or {}
    put("AAO_HOSTS", list(hosts_cfg))
    for label, host in hosts_cfg.items():
        for key, suffix in HOST_FIELDS.items():
            put(f"AAO_HOST_{label}_{suffix}", (host or {}).get(key))
    accounts_cfg = cfg.get("accounts") or {}
    put("AAO_ACCOUNTS", list(accounts_cfg))
    for aid, account in accounts_cfg.items():
        for key, suffix in ACCOUNT_FIELDS.items():
            put(f"AAO_ACCOUNT_{aid}_{suffix}", (account or {}).get(key))
    return flat


def read_config(path=None):
    """The parsed config.json, or {} when it does not exist. Invalid JSON raises ValueError."""
    path = Path(path or CONFIG_PATH)
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    try:
        data = json.loads(text)
    except ValueError as exc:
        raise ValueError(f"{path}: not valid JSON ({exc})") from exc
    if not isinstance(data, dict):
        raise ValueError(f"{path}: must be a JSON object")
    return data


def config_exists(path=None):
    return Path(path or CONFIG_PATH).is_file()


class Settings:
    def __init__(self, env=None, config=None):
        """`env` given (tests): only those values. Otherwise config.json, then the process environment.

        `config` is a path or an already-parsed config.json document.
        """
        if env is not None and config is None:
            merged = {}
        else:
            merged = flatten(config if isinstance(config, dict) else read_config(config))
        merged.update(os.environ if env is None else env)
        self._raw = {k.upper(): v for k, v in merged.items()}

    def get(self, key, default=None):
        value = self._raw.get(key.upper())
        return default if value in (None, "") else value

    def list(self, key, default=()):
        value = self.get(key)
        return [v.strip() for v in value.split(",") if v.strip()] if value else list(default)

    def int(self, key, default):
        try:
            return int(self.get(key, default))
        except (TypeError, ValueError):
            return default


@dataclass
class Host:
    label: str
    ssh: str | None
    herdr: str | None
    clis: list
    os: str = "linux"


@dataclass
class Account:
    id: str
    agent: str
    plan: str = ""
    tier: str = "paid"
    home: str | None = None          # credential dir (CLAUDE_CONFIG_DIR, CODEX_HOME, ...) or Hermes profile name
    secret_env: str | None = None    # for API-key accounts: name of the env var that holds the key
    hosts: list = field(default_factory=lambda: ["local"])
    priority: int = 100
    monthly_usd: float | None = None

    @property
    def expanded_home(self):
        return os.path.expanduser(self.home) if self.home else None


def catalog():
    return {a["id"]: a for a in json.loads((ROOT / "agents.json").read_text(encoding="utf-8"))["agents"]}


def hosts(settings=None):
    s = settings or Settings()
    found = []
    for label in s.list("AAO_HOSTS"):
        key = f"AAO_HOST_{label}_"
        found.append(Host(label=label, ssh=s.get(key + "SSH", label), herdr=s.get(key + "HERDR"),
                          clis=s.list(key + "CLIS"), os=s.get(key + "OS", "linux")))
    return found


def local_clis(settings=None):
    s = settings or Settings()
    configured = s.list("AAO_LOCAL_CLIS")
    if configured:
        return configured
    return [aid for aid, a in catalog().items() if a.get("headless") and shutil.which(a["binary"])]


def accounts(settings=None):
    s = settings or Settings()
    found = []
    for aid in s.list("AAO_ACCOUNTS"):
        key = f"AAO_ACCOUNT_{aid}_"
        agent = s.get(key + "AGENT")
        if not agent:
            continue
        monthly = s.get(key + "MONTHLY_USD")
        found.append(Account(id=aid, agent=agent, plan=s.get(key + "PLAN", ""), tier=s.get(key + "TIER", "paid"),
                             home=s.get(key + "HOME"), secret_env=s.get(key + "SECRET_ENV"),
                             hosts=s.list(key + "HOSTS", ["local"]), priority=s.int(key + "PRIORITY", 100),
                             monthly_usd=float(monthly) if monthly else None))
    return found


def validate_document(cfg):
    """Structural problems in a config.json document (unknown sections or fields, wrong types)."""
    problems = []
    if cfg.get("schema") not in (None, SCHEMA):
        problems.append(f"schema must be {SCHEMA!r}, not {cfg.get('schema')!r}")
    for section in cfg:
        if section not in SECTIONS:
            problems.append(f"unknown section {section!r}")
    known_fields = {}
    for section, key in FLAT_KEYS:
        known_fields.setdefault(section, set()).add(key)
    known_fields["e2e"].add("models")
    for section, keys in known_fields.items():
        value = cfg.get(section)
        if value is None:
            continue
        if not isinstance(value, dict):
            problems.append(f"{section}: must be an object")
            continue
        for key in value:
            if key not in keys:
                problems.append(f"{section}.{key}: unknown setting")
    for section, fields in (("hosts", HOST_FIELDS), ("accounts", ACCOUNT_FIELDS)):
        entries = cfg.get(section)
        if entries is None:
            continue
        if not isinstance(entries, dict):
            problems.append(f"{section}: must be an object keyed by label")
            continue
        for label, entry in entries.items():
            if not isinstance(entry, dict):
                problems.append(f"{section}.{label}: must be an object")
                continue
            for key in entry:
                if key not in fields:
                    problems.append(f"{section}.{label}.{key}: unknown field (use {', '.join(fields)})")
    return problems


def validate(settings=None):
    """Return a list of human-readable config problems."""
    problems = []
    if settings is None:
        try:
            document = read_config()
        except ValueError as exc:
            return [str(exc)]
        problems.extend(validate_document(document))
        settings = Settings(config=document)
    s = settings
    known = catalog()
    host_labels = {"local"} | {h.label for h in hosts(s)}
    for h in hosts(s):
        for cli in h.clis:
            if cli not in known:
                problems.append(f"host {h.label}: unknown cli {cli!r}")
    for a in accounts(s):
        if a.agent not in known:
            problems.append(f"account {a.id}: unknown agent {a.agent!r}")
            continue
        if a.tier not in TIERS:
            problems.append(f"account {a.id}: TIER must be one of {TIERS}")
        mechanism = known[a.agent].get("account")
        if mechanism is None and (a.home or a.secret_env):
            problems.append(f"account {a.id}: {a.agent} has no known way to switch accounts; only its default login is usable")
        if mechanism and mechanism.get("value_is_secret") and a.home:
            problems.append(f"account {a.id}: {a.agent} accounts use an API key; set SECRET_ENV to the name of the "
                            "variable holding it, never the key itself")
        for host in a.hosts:
            if host not in host_labels:
                problems.append(f"account {a.id}: unknown host {host!r}")
    for mode in s.list("AAO_E2E_MODES"):
        if mode not in MODES:
            problems.append(f"AAO_E2E_MODES: unknown mode {mode!r} (use {', '.join(MODES)})")
    return problems


# ------------------------------------------------------------ create / migrate

def read_dotenv(path):
    """KEY=value lines of an old `.env` file (for `aao config migrate`)."""
    values = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except OSError:
        return values
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        value = value.split(" #", 1)[0].strip().strip('"').strip("'")
        values[key.strip()] = value
    return values


def _split(value):
    return [v.strip() for v in value.split(",") if v.strip()]


def _bool(value):
    return value.strip().lower() not in ("0", "false", "no", "off")


def _typed(name, value):
    """A flat string value -> the JSON type config.json uses for that setting."""
    if name in JSON_VALUES:
        return json.loads(value)
    if name in NONE_WHEN_EMPTY:
        return [] if value.strip().lower() == "none" else _split(value)
    if name in ("AAO_TRUST_FOLDERS", "AAO_QUOTA_COPILOT", "AAO_QUOTA_ZAI", "AAO_WEB_HEADED", "AAO_WEB_KEEP_OPEN"):
        return _bool(value)
    if name in ("AAO_LOCAL_CLIS", "AAO_E2E_MODES", "AAO_E2E_CLIS", "AAO_E2E_WEB"):
        return _split(value)
    if name == "AAO_E2E_TIMEOUT":
        return int(value)
    return value


def from_flat(values):
    """Flat AAO_* settings (an old .env) -> (config.json document, keys that were not converted)."""
    raw = {k.upper(): (k, v) for k, v in values.items() if v not in (None, "")}
    used = set()

    def take(name):
        if name.upper() in raw:
            used.add(name.upper())
            return raw[name.upper()][1]
        return None

    cfg = {"schema": SCHEMA}
    for (section, key), name in FLAT_KEYS.items():
        value = take(name)
        if value is not None:
            cfg.setdefault(section, {})[key] = _typed(name, value)
    for key, name in TOP_KEYS.items():
        value = take(name)
        if value is not None:
            cfg[key] = value
    models = {}
    for upper, (original, value) in raw.items():
        if upper.startswith("AAO_E2E_MODEL_"):
            models[original[len("AAO_E2E_MODEL_"):]] = value
            used.add(upper)
    if models:
        cfg.setdefault("e2e", {})["models"] = models
    hosts_cfg = {}
    for label in _split(take("AAO_HOSTS") or ""):
        entry = {}
        for key, suffix in HOST_FIELDS.items():
            value = take(f"AAO_HOST_{label}_{suffix}")
            if value is not None:
                entry[key] = _split(value) if key == "clis" else value
        hosts_cfg[label] = entry
    cfg["hosts"] = hosts_cfg
    accounts_cfg = {}
    for aid in _split(take("AAO_ACCOUNTS") or ""):
        entry = {}
        for key, suffix in ACCOUNT_FIELDS.items():
            value = take(f"AAO_ACCOUNT_{aid}_{suffix}")
            if value is None:
                continue
            if key == "hosts":
                value = _split(value)
            elif key == "priority":
                value = int(value)
            elif key == "monthly_usd":
                value = float(value)
                value = int(value) if value.is_integer() else value
            entry[key] = value
        accounts_cfg[aid] = entry
    cfg["accounts"] = accounts_cfg
    skipped = sorted(original for upper, (original, _) in raw.items() if upper not in used)
    return cfg, skipped


def starter():
    """A first config.json for this computer: its name, the CLIs on PATH, and herdr's saved machines."""
    from orchestrator import machines

    remote, _ = machines.herdr_machines()
    hosts_cfg = {}
    for m in remote:
        label = m.get("label")
        if label:
            hosts_cfg[label] = {"ssh": m.get("target") or label, "herdr": label, "os": "linux", "clis": []}
    return {
        "schema": SCHEMA,
        "local": {"label": socket.gethostname(), "clis": local_clis(Settings(env={}))},
        "hosts": hosts_cfg,
        "accounts": {},
        "agents": {"permission_mode": "auto", "trust_folders": True},
        "web": {"profile_dir": "~/.aao/browser-profiles", "browser": "chrome", "headed": True},
    }


ORDER = ("schema", "local", "hosts", "accounts", "agents", "quotas", "web", "dispatch", "e2e", "state_dir")


def write_config(cfg, path=None):
    path = Path(path or CONFIG_PATH)
    ordered = {k: cfg[k] for k in ORDER if k in cfg} | {k: v for k, v in cfg.items() if k not in ORDER}
    path.write_text(json.dumps(ordered, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return path
