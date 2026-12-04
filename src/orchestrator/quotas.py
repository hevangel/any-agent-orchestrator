"""Subscription quota windows (5-hour, weekly, ...) for every signed-in agent account.

Sources, best first:
  Agent status screens   each CLI's own /usage or /status through herdr (agents.json quota_screen):
                         Claude, Codex, Cursor, Kiro, Antigravity
  Agent quota commands   a CLI subcommand printing JSON (agents.json quota_command): Grok `grok usage --json`
  Copilot entitlement    GitHub's copilot_internal/user document read with the gh token: Copilot
  Z.ai Coding Plan API   Z.ai's monitor/usage/quota/limit endpoint read with the local Z.ai API key: Z.ai
  quota-cli usage --json Grok and others without a quota screen; replaced by a readable screen
  Codex session logs     rate_limits recorded in ~/.codex/sessions when no Codex screen was read
  Web usage pages        the site's own usage panel in the saved browser profile: Muse (web_muse.quota)
"""

import glob
import json
import os
import shutil
from datetime import datetime, timezone

from orchestrator.machines import _json, _run

ALIASES = {"antigravity": "agy", "antigravity-cli": "agy", "claude-code": "claude", "anthropic": "claude",
           "github copilot": "copilot", "opencode go": "opencode", "z.ai": "zcode", "zai": "zcode"}
# Providers never shown on the Quotas tab, whichever source reports them.
EXCLUDED = {"deepseek", "devin"}
LABEL_SECONDS = {"5h": 18000, "5-hour": 18000, "wk": 604800, "weekly": 604800, "week": 604800,
                 "mo": 2592000, "month": 2592000, "daily": 86400, "day": 86400}


def provider_id(name):
    key = (name or "").strip().lower()
    return ALIASES.get(key, key)


def _iso(epoch):
    if epoch is None:
        return None
    return datetime.fromtimestamp(epoch, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _window(name, used_pct, resets_at, seconds=None, scope=None):
    used = None if used_pct is None else max(0.0, min(100.0, float(used_pct)))
    return {"name": name, "seconds": seconds if seconds is not None else LABEL_SECONDS.get((name or "").lower()),
            "scope": scope, "used_pct": used, "remaining_pct": None if used is None else round(100 - used, 1),
            "resets_at": resets_at}


def from_quota_cli(records):
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    accounts = []
    for rec in records or []:
        windows = []
        for w in rec.get("windows") or []:
            remaining = w.get("remainingPercent")
            windows.append(_window(w.get("label"), None if remaining is None else 100 - remaining, _iso(w.get("resetAt"))))
        accounts.append({"provider": provider_id(rec.get("provider")), "account": rec.get("accountLabel"), "plan": None,
                         "status": "live" if windows else "unavailable", "error": rec.get("note"),
                         "retrieved_at": now, "windows": windows, "balance": None, "source": "quota-cli"})
    return accounts


def from_codex_logs(home=None):
    """Latest rate_limits event in the newest Codex session file."""
    home = home or os.path.expanduser("~")
    files = sorted(glob.glob(os.path.join(home, ".codex", "sessions", "**", "rollout-*.jsonl"), recursive=True),
                   key=os.path.getmtime, reverse=True)[:5]
    for path in files:
        latest = None
        with open(path, encoding="utf-8", errors="replace") as handle:
            for line in handle:
                if '"rate_limits"' in line:
                    latest = line
        if not latest:
            continue
        entry = json.loads(latest)
        limits = (entry.get("payload") or {}).get("rate_limits") or {}
        windows = []
        for key in ("primary", "secondary"):
            w = limits.get(key)
            if isinstance(w, dict):
                minutes = w.get("window_minutes")
                name = {300: "5-hour", 10080: "weekly"}.get(minutes, f"{minutes}m")
                windows.append(_window(name, w.get("used_percent"), _iso(w.get("resets_at")),
                                       minutes * 60 if minutes else None))
        if windows:
            return [{"provider": "codex", "account": None, "plan": limits.get("plan_type"), "status": "live",
                     "error": None, "retrieved_at": entry.get("timestamp"), "windows": windows,
                     "balance": None, "source": "codex-logs"}]
    return []


def collect():
    accounts, errors = [], {}
    # Windows SSL monitors can point this variable at a named pipe, crashing
    # OpenSSL in external Python collectors just as they do in our own HTTP client.
    tool_env = {k: v for k, v in os.environ.items() if k.upper() != "SSLKEYLOGFILE"}
    ok, out, err = _run(["quota-cli", "usage", "--json"], timeout=90, env=tool_env)
    if out.strip():
        accounts += from_quota_cli(_json(out))
    if not ok:
        errors["quota-cli"] = err
    accounts = collect_screen_accounts(accounts, errors)
    accounts = collect_command_accounts(accounts, errors)
    accounts = collect_copilot_accounts(accounts, errors, tool_env)
    accounts = collect_zai_accounts(accounts, errors, tool_env)
    accounts = collect_web_accounts(accounts, errors)
    if not any(a["provider"] == "codex" and not a.get("aao_account") and a.get("windows") for a in accounts):
        try:
            fallback = from_codex_logs()
            if fallback:
                accounts = [a for a in accounts if a["provider"] != "codex" or a.get("aao_account")] + fallback
        except (OSError, ValueError) as exc:
            errors["codex-logs"] = str(exc)
    accounts = [a for a in accounts if a["provider"] not in EXCLUDED]
    attach_plan_prices(accounts, errors)
    return {"schema": "quotas-v1", "accounts": accounts, "errors": errors,
            "collected_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}


def attach_plan_prices(accounts, errors=None, settings=None):
    """Each account's subscription price from data/plan_prices.json (written by
    `aao prices plans update`), matched by the plan the quota screen reports or, failing that, the
    config.json account plan of that agent. The dashboard divides it into a weekly value to show what the
    unused share of each window is worth. Accounts whose plan has no entry show no value."""
    from orchestrator import plan_prices
    from orchestrator.config import accounts as load_accounts

    plans = {}
    try:
        for account in load_accounts(settings):
            if account.plan:
                plans.setdefault(provider_id(account.agent), account.plan)
    except (OSError, ValueError) as exc:
        if errors is not None:
            errors["plan-prices"] = f"config.json accounts: {exc}"
    table = plan_prices.load()
    problems = plan_prices.validate(table)
    if problems and errors is not None:
        errors["plan-prices"] = "data/plan_prices.json: " + "; ".join(problems[:3])
    return plan_prices.attach(accounts, table, plans)


def collect_screen_accounts(accounts, errors):
    """Read each installed agent's built-in quota screen; a readable screen replaces quota-cli rows."""
    from orchestrator.config import Settings, catalog
    from orchestrator.config import accounts as load_accounts
    from orchestrator.quota_screens import read_quota

    known = catalog()
    enabled = Settings().list("AAO_QUOTA_SCREEN_AGENTS", [k for k, m in known.items() if m.get("quota_screen")])
    if enabled == ["none"]:
        return accounts
    configured = load_accounts()
    for cli in enabled:
        if known.get(cli, {}).get("quota_command") and not known[cli].get("quota_screen"):
            continue  # read by collect_command_accounts
        if cli not in known or not known[cli].get("quota_screen"):
            errors[f"{cli}-screen"] = "no supported quota_screen in agents.json"
            continue
        if not shutil.which(known[cli]["binary"]):
            continue
        candidates = [None] + [a for a in configured if a.agent == cli and a.home and "local" in a.hosts and a.tier != "api"]
        for account in candidates:
            aid = account.id if account else None
            existing = [a for a in accounts if a["provider"] == provider_id(cli) and a.get("aao_account") == aid]
            result = read_quota(cli, account)
            if result["accounts"]:
                accounts = [a for a in accounts if a not in existing] + result["accounts"]
            if result["error"]:
                errors[f"{cli}-screen" + (f":{aid}" if aid else "")] = result["error"]
    return accounts


GROK_PERIODS = {"weekly": ("weekly", 604800), "monthly": ("monthly", 2592000), "daily": ("daily", 86400)}


def from_grok_usage(doc, now=None):
    """Row from `grok usage --json`: {status, plan, period, usedPercent, resetsAt, payAsYouGo}.

    A team-metered or API-key login reports a status other than "ok" and no percentage: no window."""
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = doc if isinstance(doc, dict) else {}
    windows = []
    used = doc.get("usedPercent")
    if doc.get("status") == "ok" and isinstance(used, (int, float)) and 0 <= used <= 100:
        period = (doc.get("period") or "").lower()
        name, seconds = GROK_PERIODS.get(period, (period or "plan", None))
        resets = doc.get("resetsAt")
        if resets:
            try:
                resets = datetime.fromisoformat(resets.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
            except ValueError:
                resets = None
        windows.append(_window(name, used, resets, seconds))
    status = doc.get("status") or "unknown"
    return {"provider": "grok", "account": None, "plan": doc.get("plan"), "status": "live" if windows else "unavailable",
            "error": None if windows else f"grok usage reported {status}", "retrieved_at": now, "windows": windows,
            "balance": None, "source": "grok-usage"}


COMMAND_PARSERS = {"grok": from_grok_usage}


def command_executable(spec, binary):
    """The program a quota command runs: the vendor's own install folder first (`search_paths`, e.g.
    ~/.grok/bin, where the official Grok installer puts grok.exe even before PATH picks it up), then PATH."""
    folders = [os.path.expanduser(p) for p in spec.get("search_paths") or []]
    found = shutil.which(binary, path=os.pathsep.join(folders)) if folders else None
    return found or shutil.which(binary)


def collect_command_accounts(accounts, errors):
    """Agents whose quota is printed as JSON by a CLI subcommand (agents.json `quota_command`, e.g.
    `grok usage --json`). Runs on this computer for the default login and each local account home,
    never sends a prompt; a readable row replaces quota-cli's row for the same provider and account."""
    from orchestrator.accounts import launch_spec
    from orchestrator.config import Settings, catalog
    from orchestrator.config import accounts as load_accounts

    known = catalog()
    default = [k for k, m in known.items() if m.get("quota_screen") or m.get("quota_command")]
    enabled = Settings().list("AAO_QUOTA_SCREEN_AGENTS", default)
    tool_env = {k: v for k, v in os.environ.items() if k.upper() != "SSLKEYLOGFILE"}
    for cli in enabled:
        spec = (known.get(cli) or {}).get("quota_command")
        exe = command_executable(spec, known[cli]["binary"]) if spec and cli in known else None
        if not spec or spec.get("parser") not in COMMAND_PARSERS or not exe:
            continue
        configured = [a for a in load_accounts() if a.agent == cli and a.home and "local" in a.hosts and a.tier != "api"]
        for account in [None, *configured]:
            aid = account.id if account else None
            env, _ = launch_spec(account, known[cli]) if account else ({}, [])
            ok, out, err = _run([exe, *spec["argv"][1:]], timeout=60, env={**tool_env, **env})
            doc = _json(out)
            if doc is None:
                errors[f"{cli}-command" + (f":{aid}" if aid else "")] = err or f"{' '.join(spec['argv'])}: no JSON"
                continue
            row = COMMAND_PARSERS[spec["parser"]](doc)
            row["provider"] = provider_id(cli)
            if account:
                row["aao_account"] = aid
                row["plan"] = row["plan"] or account.plan
            if row["windows"]:
                accounts = [a for a in accounts if not (a["provider"] == row["provider"] and a.get("aao_account") == aid)]
            elif row["error"]:
                errors[f"{cli}-command" + (f":{aid}" if aid else "")] = row["error"]
            if row["windows"] or not any(a["provider"] == row["provider"] for a in accounts):
                accounts = accounts + [row]
    return accounts


COPILOT_USER = "https://api.github.com/copilot_internal/user"
COPILOT_QUOTAS = {"premium_interactions": "Premium requests", "chat": "Chat", "completions": "Completions"}
COPILOT_SKUS = {"free_limited_copilot": "Free", "copilot_pro": "Pro", "copilot_pro_plus": "Pro+",
                "copilot_for_business": "Business", "copilot_enterprise": "Enterprise"}


def from_copilot_user(data, now=None):
    """Monthly windows from GitHub's Copilot entitlement document (the one the IDEs and the
    Copilot CLI read). Unlimited quotas and quotas the plan does not include are skipped."""
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    reset = data.get("quota_reset_date_utc") or (f"{data['quota_reset_date']}T00:00:00Z" if data.get("quota_reset_date") else None)
    if reset:
        reset = datetime.fromisoformat(reset.replace("Z", "+00:00")).astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    windows = []
    snapshots = data.get("quota_snapshots") or {}
    for key, scope in COPILOT_QUOTAS.items():
        snap = snapshots.get(key)
        if not isinstance(snap, dict) or snap.get("unlimited") or not snap.get("entitlement"):
            continue
        remaining = snap.get("percent_remaining")
        if remaining is None:
            continue
        window = _window("monthly", 100 - float(remaining), reset, seconds=2592000, scope=scope)
        limit, left = snap.get("entitlement"), snap.get("remaining", snap.get("quota_remaining"))
        window.update(limit=limit, remaining=left, used=None if left is None else limit - left,
                      reset_text="resets " + (data.get("quota_reset_date") or "monthly"))
        windows.append(window)
    sku = data.get("access_type_sku")
    return {"provider": "copilot", "account": data.get("login"), "plan": COPILOT_SKUS.get(sku, sku or data.get("copilot_plan")),
            "status": "live" if windows else "unavailable",
            "error": None if windows else "no limited Copilot quota on this plan",
            "retrieved_at": now, "windows": windows, "balance": None, "source": "copilot-api"}


def _github_token(env=None):
    ok, out, _ = _run(["gh", "auth", "token"], timeout=20, env=env) if shutil.which("gh") else (False, "", "")
    token = out.strip() if ok else ""
    return token or os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")


def collect_copilot_accounts(accounts, errors, env=None):
    """GitHub Copilot monthly quotas, read with the signed-in gh token (AAO_QUOTA_COPILOT=0 disables).
    A read replaces quota-cli's Copilot row; a failure leaves it in place."""
    from orchestrator.config import Settings
    from orchestrator.state import http_get_json

    if Settings().get("AAO_QUOTA_COPILOT", "1") == "0":
        return accounts
    token = _github_token(env)
    if not token:
        return accounts
    try:
        data = http_get_json(COPILOT_USER, {"Authorization": f"token {token}", "Accept": "application/json",
                                            "X-GitHub-Api-Version": "2025-04-01"}, timeout=20)
        row = from_copilot_user(data)
    except Exception as exc:  # network, 401/404 (no Copilot), or a changed document
        errors["copilot-api"] = str(exc)
        return accounts
    if row["windows"]:
        accounts = [a for a in accounts if a["provider"] != "copilot" or a.get("aao_account")] + [row]
    elif not any(a["provider"] == "copilot" for a in accounts):
        accounts = accounts + [row]
    return accounts


ZAI_QUOTA_URL = "https://api.z.ai/api/monitor/usage/quota/limit"
ZAI_UNIT_SECONDS = {3: 3600, 5: 2592000, 6: 604800}


def _zai_window_name_seconds(limit_type, unit, number):
    if isinstance(number, (int, float)) and not isinstance(number, bool) and number > 0:
        if unit == 3:
            return f"{number:g}-hour", int(3600 * number)
        if unit == 6:
            return ("weekly" if number == 1 else f"{number:g}-week"), int(604800 * number)
        if unit == 5:
            return ("monthly" if number == 1 else f"{number:g}-month"), int(2592000 * number)
    return f"{limit_type or 'quota'} (unit {unit}, number {number})", None


def from_zai_quota(data, now=None):
    """Windows from Z.ai's Coding Plan quota endpoint (GET /api/monitor/usage/quota/limit).

    `TOKENS_LIMIT` entries carry the 5-hour (unit 3) and weekly (unit 6) token quotas; `TIME_LIMIT`
    carries the monthly MCP / web-tool quota (unit 5) with call counts (`usage`, `currentValue`,
    `remaining`). An account without an active Coding Plan returns `success: false` naming the
    missing coding plan and yields no windows.
    """
    now = now or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    if isinstance(data, dict) and data.get("success") is False and "coding plan" in str(data.get("msg") or "").lower():
        return {"provider": "zcode", "account": None, "plan": None, "status": "unavailable",
                "error": "no active Z.ai Coding Plan", "retrieved_at": now, "windows": [],
                "balance": None, "source": "zai-api"}
    if not isinstance(data, dict) or data.get("code") != 200 or data.get("success") is not True:
        msg = data.get("msg") if isinstance(data, dict) else None
        raise ValueError(msg or "Z.ai quota API returned an unsuccessful response")
    body = data.get("data") or {}
    if not isinstance(body, dict) or not isinstance(body.get("limits"), list):
        raise ValueError("Invalid Z.ai quota response: missing limits")
    level = body.get("level")
    plan = level.strip().capitalize() if isinstance(level, str) and level.strip().islower() else (
        level.strip() if isinstance(level, str) and level.strip() else None)
    windows = []
    for item in body["limits"]:
        if not isinstance(item, dict):
            continue
        limit_type = item.get("type") or ""
        name, seconds = _zai_window_name_seconds(limit_type, item.get("unit"), item.get("number"))
        scope = "MCP" if limit_type == "TIME_LIMIT" else None
        usage = item.get("usage")
        current = item.get("currentValue")
        remaining = item.get("remaining")
        pct = item.get("percentage")
        has_counts = (isinstance(usage, (int, float)) and not isinstance(usage, bool) and usage > 0
                      and isinstance(current, (int, float)) and not isinstance(current, bool))
        if has_counts:
            used_pct = round(current / usage * 100, 2)
        elif isinstance(pct, (int, float)) and not isinstance(pct, bool):
            used_pct = float(pct)
        else:
            used_pct = None
        reset_ms = item.get("nextResetTime")
        resets_at = (_iso(reset_ms / 1000.0)
                     if isinstance(reset_ms, (int, float)) and not isinstance(reset_ms, bool) and reset_ms > 0
                     else None)
        window = _window(name, used_pct, resets_at, seconds=seconds, scope=scope)
        if isinstance(usage, (int, float)) and not isinstance(usage, bool) and usage > 0:
            window["limit"] = usage
            if isinstance(current, (int, float)) and not isinstance(current, bool):
                window["used"] = current
            if isinstance(remaining, (int, float)) and not isinstance(remaining, bool):
                window["remaining"] = remaining
        windows.append(window)
    windows.sort(key=lambda w: (w["scope"] is not None, w["seconds"] if w["seconds"] is not None else float("inf")))
    return {"provider": "zcode", "account": None, "plan": plan, "status": "live" if windows else "unavailable",
            "error": None if windows else "no Z.ai quota windows in response", "retrieved_at": now,
            "windows": windows, "balance": None, "source": "zai-api"}


def _zai_api_key(env=None, home=None):
    """Read an existing Z.ai API key from env (`ZAI_API_KEY` / `GLM_API_KEY`) or local CLI auth files."""
    source_env = os.environ if env is None else env
    for var in ("ZAI_API_KEY", "GLM_API_KEY"):
        val = (source_env.get(var) or "").strip()
        if val:
            return val
    home = home or os.path.expanduser("~")
    candidates = [
        (os.path.join(home, ".zai", "auth.json"), ("apiKey", "api_key", "key")),
        (os.path.join(home, ".config", "openusage", "zai.json"), ("apiKey", "api_key", "key")),
        (os.path.join(home, ".config", "zai", "key.json"), ("apiKey", "api_key", "key")),
        (os.path.join(home, ".local", "share", "opencode", "auth.json"), None),
    ]
    for path, keys in candidates:
        if not os.path.isfile(path):
            continue
        try:
            with open(path, encoding="utf-8") as handle:
                doc = json.load(handle)
        except (OSError, ValueError):
            continue
        if not isinstance(doc, dict):
            continue
        if keys:
            for k in keys:
                val = doc.get(k)
                if isinstance(val, str) and val.strip():
                    return val.strip()
        else:
            for section in ("zai-coding-plan", "zai"):
                entry = doc.get(section)
                if isinstance(entry, dict):
                    val = entry.get("key") or entry.get("apiKey")
                    if isinstance(val, str) and val.strip():
                        return val.strip()
    return None


def collect_zai_accounts(accounts, errors, env=None):
    """Z.ai Coding Plan quotas, read with the local Z.ai API key (AAO_QUOTA_ZAI=0 disables).
    Checks the default local key (`ZAI_API_KEY`, `~/.zai/auth.json`, ...) and any configured local
    `zcode` account with `secret_env`. A readable row replaces quota-cli's row; a failure leaves it."""
    from orchestrator.config import Settings
    from orchestrator.config import accounts as load_accounts
    from orchestrator.state import http_get_json

    if Settings().get("AAO_QUOTA_ZAI", "1") == "0":
        return accounts
    source_env = os.environ if env is None else env
    targets = []
    default_key = _zai_api_key(source_env)
    if default_key:
        targets.append((None, default_key))
    for acct in load_accounts():
        if acct.agent == "zcode" and acct.secret_env and "local" in acct.hosts:
            key = (source_env.get(acct.secret_env) or "").strip()
            if key:
                targets.append((acct, key))
    for account, key in targets:
        aid = account.id if account else None
        try:
            data = http_get_json(ZAI_QUOTA_URL, {"Authorization": f"Bearer {key}",
                                                 "Accept": "application/json"}, timeout=20)
            row = from_zai_quota(data)
        except Exception as exc:  # network, 401/403, or changed document
            errors["zai-api" + (f":{aid}" if aid else "")] = str(exc)
            continue
        if account:
            row["aao_account"] = aid
            row["plan"] = row["plan"] or account.plan
        if row["windows"]:
            accounts = [a for a in accounts if not (a["provider"] == "zcode" and a.get("aao_account") == aid)] + [row]
        elif not any(a["provider"] == "zcode" and a.get("aao_account") == aid for a in accounts):
            accounts = accounts + [row]
    return accounts


WEB_READERS = {"muse": ("orchestrator.web_muse", "quota", "has_profile"),
               # Flow and Gemini share the Google login's browser, so they are read one after the other.
               "flow": ("orchestrator.web_quota_google", "flow_quota", "has_profile"),
               "gemini": ("orchestrator.web_quota_google", "gemini_quota", "has_profile")}


def collect_web_accounts(accounts, errors):
    """Web subscriptions read from the site's own usage page in the saved browser profile
    (AAO_QUOTA_WEB_TARGETS, default muse,flow,gemini; `none` disables). Targets never logged in are skipped."""
    import importlib

    from orchestrator.config import Settings

    for target in Settings().list("AAO_QUOTA_WEB_TARGETS", list(WEB_READERS)):
        if target == "none":
            break
        if target not in WEB_READERS:
            errors[f"{target}-web"] = "no web quota reader"
            continue
        module, read, signed_in = WEB_READERS[target]
        driver = importlib.import_module(module)
        if not getattr(driver, signed_in)():
            continue
        try:
            row = getattr(driver, read)()
        except Exception as exc:  # a broken page must not stop the other collectors
            row = {"provider": target, "error": str(exc), "windows": []}
        if row.get("windows"):
            accounts = [a for a in accounts if a["provider"] != row["provider"]] + [row]
        if row.get("error"):
            errors[f"{target}-web"] = row["error"]
    return accounts


def project(history, account_key, window_name, resets_at, now_epoch):
    """Linear run-out projection from snapshots of the same window period.

    history: list of (epoch, used_pct) for this account/window/resets_at.
    Returns seconds until 100% at the current burn rate, or None.
    """
    points = sorted(history)
    if len(points) < 2:
        return None
    (t0, u0), (t1, u1) = points[0], points[-1]
    if t1 <= t0 or u1 <= u0:
        return None
    rate = (u1 - u0) / (t1 - t0)
    return max(0.0, (100 - u1) / rate)
