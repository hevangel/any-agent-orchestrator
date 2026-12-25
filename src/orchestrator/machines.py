"""Machines the orchestrator can run agents on, in three classes.

local  this computer: resources via the probe in-process, agents via `herdr agent list`.
ssh    machines saved in herdr (`herdr machine list --json`) and the `hosts` in config.json:
       resources by piping the stdlib probe over SSH; agents via
       `herdr --machine <label> agent list` only when the machine supports herdr
       (`herdr_supported`: saved in herdr, or the host sets `herdr`).
cloud  agents hosted by an AI lab (Codex cloud, Claude Code cloud, Kiro cloud sessions), read by
       the `cloud` collector for the Agents tab. No CPU/RAM to measure: we track their sessions.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

from orchestrator import cloud_limits, probe

PROBE_SOURCE = Path(probe.__file__).read_text(encoding="utf-8")
SSH_OPTIONS = ["-o", "BatchMode=yes", "-o", "ConnectTimeout=8"]


def _run(args, timeout=30, stdin=None, env=None, cwd=None):
    """Run a command; return (ok, stdout, error)."""
    exe = shutil.which(args[0], path=(env or os.environ).get("PATH"))
    if exe is None:
        return False, "", f"{args[0]} not installed"
    try:
        # The resolved path matters on Windows, where npm installs agents as .cmd shims.
        done = subprocess.run([exe, *args[1:]], input=stdin, capture_output=True, text=True, timeout=timeout,
                              encoding="utf-8", errors="replace", env=env, cwd=cwd,
                              stdin=None if stdin is not None else subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        return False, "", f"timed out after {timeout}s"
    except OSError as exc:
        return False, "", str(exc)
    if done.returncode != 0:
        return False, done.stdout, (done.stderr or done.stdout).strip()[-500:]
    return True, done.stdout, None


def _json(text):
    try:
        return json.loads(text)
    except (TypeError, ValueError):
        return None


# ------------------------------------------------------------- herdr agents

def summarize_herdr_agents(payload):
    agents = ((payload or {}).get("result") or {}).get("agents") or []
    counts = {}
    rows = []
    for agent in agents:
        status = agent.get("agent_status") or "unknown"
        counts[status] = counts.get(status, 0) + 1
        rows.append({
            "agent": agent.get("agent"),
            "status": status,
            "cwd": agent.get("cwd"),
            "title": agent.get("terminal_title_stripped") or agent.get("terminal_title"),
            "pane_id": agent.get("pane_id"),
            "name": agent.get("name") or agent.get("agent_name"),
            "workspace_id": agent.get("workspace_id"),
        })
    return {"counts": counts, "agents": rows}


def herdr_agents(machine_label=None):
    args = ["herdr"] + (["--machine", machine_label] if machine_label else []) + ["agent", "list"]
    ok, out, err = _run(args, timeout=20)
    if not ok:
        return {"error": err, "counts": {}, "agents": []}
    return summarize_herdr_agents(_json(out))


def herdr_machines():
    ok, out, err = _run(["herdr", "machine", "list", "--json"], timeout=15)
    if not ok:
        return [], err
    return [m for m in (_json(out) or []) if m.get("enabled", True)], None


def env_machines():
    """config.json `hosts`: probed over SSH, herdr only when the host sets `herdr`."""
    from orchestrator.config import hosts

    return [{"id": f"env:{h.label}", "label": h.label, "target": h.ssh or h.label,
             "herdr_label": h.herdr} for h in hosts()]


def ssh_machines():
    """Every SSH machine to probe: herdr's saved machines first, then config.json hosts not already covered.

    A host is covered when its SSH target (or label) matches a herdr machine, so it is probed once.
    """
    remote, error = herdr_machines()
    machines = [{"id": m.get("id") or m.get("label"), "label": m.get("label"), "target": m.get("target"),
                 "herdr_label": m.get("label"), "herdr_supported": True} for m in remote]
    seen = {m.get("target") for m in machines} | {m.get("label") for m in machines}
    for env in env_machines():
        if env["target"] in seen or env["label"] in seen:
            continue
        env["herdr_supported"] = bool(env["herdr_label"])
        machines.append(env)
    return machines, error


# ------------------------------------------------------------- local / ssh

def collect_local():
    from orchestrator.config import Settings

    return {"id": "local", "label": Settings().get("AAO_LOCAL_LABEL") or probe.socket.gethostname(),
            "class": "local", "status": "online", "herdr_supported": True, "host": probe.collect(),
            "herdr": herdr_agents()}


def collect_ssh(machine):
    label, target = machine.get("label"), machine.get("target") or machine.get("label")
    supported = bool(machine.get("herdr_supported", True))
    result = {"id": machine.get("id") or label, "label": label, "class": "ssh", "target": target,
              "herdr_supported": supported}
    host = None
    error = None
    for python in ("python3", "python"):
        ok, out, err = _run(["ssh", *SSH_OPTIONS, target, python, "-"], timeout=40, stdin=PROBE_SOURCE)
        if ok and _json(out):
            host = _json(out)
            break
        error = err
    result["status"] = "online" if host else "unreachable"
    result["host"] = host
    result["error"] = None if host else error
    herdr_label = machine.get("herdr_label") or label
    result["herdr"] = herdr_agents(herdr_label) if host and supported else {"counts": {}, "agents": []}
    return result


# -------------------------------------------------------------------- cloud

def _task(provider, id_, title, state, url=None, repo=None, updated=None, pr=None):
    return {"provider": provider, "id": id_, "title": title, "state": (state or "unknown").lower(),
            "url": url, "repo": repo, "updated_at": updated, "pr": pr}


def normalize_codex(payload):
    items = payload.get("tasks") if isinstance(payload, dict) else payload
    tasks = []
    for t in items or []:
        status = t.get("status")
        if isinstance(status, dict):
            status = status.get("state") or status.get("type")
        env = t.get("environment") or t.get("env")
        tasks.append(_task("codex", t.get("id"), t.get("title"), status, t.get("url"),
                           env.get("label") if isinstance(env, dict) else env,
                           t.get("updated_at") or t.get("updatedAt")))
        cloud_limits.apply_limit(tasks[-1], t)
    return tasks


KIRO_WEB = os.environ.get("AAO_KIRO_WEB") or "https://app.kiro.dev"   # EU: https://eu-central-1.app.kiro.dev


def normalize_kiro(payload):
    """`kiro-cli chat --list-sessions --format json`: one envelope per directory; cloud sessions are
    account-wide and marked executionTarget "cloud-sandbox"."""
    tasks = []
    for envelope in payload if isinstance(payload, list) else [payload or {}]:
        for s in (envelope or {}).get("sessions") or []:
            if s.get("executionTarget") != "cloud-sandbox":
                continue
            # Kiro Web opens a session at app.kiro.dev/session/<sessionId> (EU profiles: eu-central-1.app.kiro.dev)
            url = f"{KIRO_WEB}/session/{s['sessionId']}" if s.get("sessionId") else None
            status = s.get("status")
            if isinstance(status, dict):
                status = status.get("state") or status.get("type")
            tasks.append(_task("kiro", s.get("sessionId"), s.get("title"), status, url,
                               repo=", ".join(s["repos"]) if isinstance(s.get("repos"), list) else s.get("repo"),
                               updated=s.get("updatedAt")))
            cloud_limits.apply_limit(tasks[-1], s)
    tasks.sort(key=lambda t: t["updated_at"] or "", reverse=True)
    return tasks


def normalize_claude_web(listing):
    """`web_code.sessions()` (the claude.ai/code sidebar): keep the sessions that run in the cloud."""
    tasks, seen = [], set()
    for section in (listing or {}).get("sections") or []:
        for item in section.get("items") or []:
            # a pinned session is listed under Pinned and again under Recents
            if item.get("type") != "code" or item.get("runs_on") != "cloud" or item.get("id") in seen:
                continue
            seen.add(item.get("id"))
            url = item.get("url") or (f"https://claude.ai/code/{item['id']}" if item.get("id") else None)
            tasks.append(_task("claude", item.get("id"), item.get("title"), item.get("status") or "unknown", url,
                               repo=item.get("repo"), pr=item.get("pr")))
    return tasks


def normalize_codex_web(listing):
    """`web_codex` "threads" (the Codex sidebar on chatgpt.com): keep the threads that run in the cloud."""
    tasks = []
    for t in (listing or {}).get("threads") or []:
        if t.get("runsOn") != "cloud" or not t.get("id"):
            continue
        tasks.append(_task("codex", t["id"], t.get("title"), "active" if t.get("active") else "idle", t.get("url"), repo=t.get("repo")))
    return tasks


CODEX_CLOUD_FILE = "codex_cloud.json"   # in STATE_DIR, written by refresh_codex_cloud()


def cloud_codex(limit=20):
    """Two kinds of Codex cloud work: legacy Codex Cloud tasks (`codex cloud list`) and the newer cloud
    threads of the Codex app and chatgpt.com, which that command does not return. The CLI cannot list
    the threads, so they come from the last on-demand read of the chatgpt.com Codex sidebar."""
    from orchestrator.state import STATE_DIR, read_json

    ok, out, err = _run(["codex", "cloud", "list", "--json", "--limit", str(limit)], timeout=40)
    tasks = normalize_codex(_json(out)) if ok else []
    cached = read_json(STATE_DIR / CODEX_CLOUD_FILE)
    seen = {t["id"] for t in tasks}
    tasks += [t for t in (cached or {}).get("tasks") or [] if t.get("id") not in seen]
    if ok or cached:
        return tasks[:limit], None
    return [], err


def cloud_kiro(limit=30):
    ok, out, err = _run(["kiro-cli", "chat", "--list-sessions", "--format", "json"], timeout=40)
    if not ok:
        return [], err
    return normalize_kiro(_json(out))[:limit], None


CLAUDE_CLOUD_FILE = "claude_cloud.json"   # in STATE_DIR, written by refresh_claude_cloud()


def cloud_claude(limit=30):
    """The claude CLI cannot list cloud sessions (only send to one or teleport it), so the list is the
    last on-demand read of the claude.ai/code sidebar (dashboard button or `aao code sessions`)."""
    from orchestrator.state import STATE_DIR, read_json

    cached = read_json(STATE_DIR / CLAUDE_CLOUD_FILE)
    if not cached:
        return [], "not read yet: the claude CLI cannot list cloud sessions; use Read claude with your saved login"
    return (cached.get("tasks") or [])[:limit], None


def refresh_claude_cloud():
    """Read the claude.ai/code sidebar through the saved browser login and cache its cloud sessions."""
    from datetime import datetime, timezone

    from orchestrator import web_code, web_questions
    from orchestrator.state import STATE_DIR, write_json

    listing = web_code.sessions(background=True)
    if not listing.get("ok") or not isinstance(listing.get("sections"), list):
        return {"ok": False, "error": listing.get("error") or listing.get("reason") or "could not read claude.ai/code"}
    tasks = normalize_claude_web(listing)
    cloud_limits.inspect_sessions("claude", tasks)
    web_questions.cache_provider("claude", tasks)
    write_json(STATE_DIR / CLAUDE_CLOUD_FILE, {"read_at": datetime.now(timezone.utc).isoformat(), "tasks": tasks})
    return {"ok": True, "tasks": tasks}


def refresh_codex_cloud(listing=None):
    """Read the chatgpt.com Codex sidebar through the saved browser login (or take a listing already
    read, e.g. by `aao codex threads`) and cache its cloud threads."""
    from datetime import datetime, timezone

    from orchestrator.state import STATE_DIR, write_json

    manual = listing is None
    if manual:
        from orchestrator import web_codex

        listing = web_codex.run("threads", timeout_s=120, background=True)
    if not listing.get("ok"):
        return {"ok": False, "error": listing.get("reason") or listing.get("error") or "could not read chatgpt.com Codex"}
    if not any(t.get("runsOn") for t in listing.get("threads") or []):
        return {"ok": False, "error": "No Codex thread environments visible. Cloud list unverified."}
    tasks = normalize_codex_web(listing)
    if manual:
        from orchestrator import web_questions

        cloud_limits.inspect_sessions("codex", tasks)
        web_questions.cache_provider("codex", tasks)
    write_json(STATE_DIR / CODEX_CLOUD_FILE, {"read_at": datetime.now(timezone.utc).isoformat(), "tasks": tasks})
    return {"ok": True, "tasks": tasks}


ANTIGRAVITY_CLOUD_FILE = "antigravity_cloud.json"


def refresh_antigravity_cloud():
    from datetime import datetime, timezone

    from orchestrator import web_antigravity, web_questions
    from orchestrator.state import STATE_DIR, write_json

    listing = web_antigravity.sessions()
    if not listing.get("ok"):
        return {"ok": False, "error": listing.get("error") or listing.get("reason") or "Sidebar unavailable"}
    tasks = {}
    for row in listing["rows"]:
        key = row.get("id") or ""
        # Remote Control machine IDs begin with rc~. Only UUIDs identify hosted conversations.
        if web_antigravity.CONVERSATION.fullmatch(key):
            url = web_antigravity._conversation_url("c/" + key)
            tasks[key] = _task("antigravity", key, row.get("title"), row.get("state") or "unknown", url, repo=row.get("repo"))
    cloud_limits.inspect_sessions("antigravity", tasks.values())
    web_questions.cache_provider("antigravity", tasks.values())
    data = {"read_at": datetime.now(timezone.utc).isoformat(), "tasks": list(tasks.values())}
    write_json(STATE_DIR / ANTIGRAVITY_CLOUD_FILE, data)
    return {"ok": True, **data}


def cloud_antigravity():
    from orchestrator.state import STATE_DIR, read_json

    cache = read_json(STATE_DIR / ANTIGRAVITY_CLOUD_FILE)
    return (cache["tasks"], None) if cache else ([], "Read Antigravity to load cloud conversations")


def refresh_cloud_web():
    """Read saved browser profiles independently, keeping previous data on failure."""
    errors = []
    for label, read in (("Codex", refresh_codex_cloud), ("Claude", refresh_claude_cloud),
                        ("Antigravity", refresh_antigravity_cloud)):
        try:
            result = read()
            if not result.get("ok"):
                errors.append(f"{label}: {result.get('error')}")
        except Exception as exc:
            errors.append(f"{label}: {exc}")
    return {"ok": not errors, "error": " · ".join(errors)}


CLOUD_PROVIDERS = {
    # id: (label, collector, how to start / follow up)
    "codex": ("Codex cloud", cloud_codex,
              "new: codex cloud exec --env <ENV_ID> '<task>' · read: codex cloud status|diff <id> · apply: codex cloud apply <id> · "
              "cloud threads: aao codex threads|new --work-in Cloud --prompt '<task>'|send <thread> --prompt '<msg>'"),
    "claude": ("Claude Code cloud", cloud_claude,
               "new: claude --cloud '<task>' · follow up: claude -p '<msg>' --cloud <id> · pull down: claude --teleport <id>"),
    "kiro": ("Kiro cloud sessions", cloud_kiro,
             "new: kiro-cli chat --v3 --no-interactive --cloud --repo owner/repo '<task>' · "
             "follow up: kiro-cli chat --v3 --no-interactive --resume-id <id> '<msg>' · open: kiro-cli --resume-id <id>"),
    "antigravity": ("Antigravity cloud", cloud_antigravity,
                    "aao web ask antigravity --chat <uuid> --prompt <text>"),
}


def collect_cloud(enabled=None):
    from concurrent.futures import ThreadPoolExecutor

    from orchestrator.state import STATE_DIR, read_json

    web_files = {"antigravity": ANTIGRAVITY_CLOUD_FILE, "claude": CLAUDE_CLOUD_FILE, "codex": CODEX_CLOUD_FILE}
    chosen = [(p, v) for p, v in CLOUD_PROVIDERS.items() if enabled is None or p in enabled]
    with ThreadPoolExecutor(max_workers=max(1, len(chosen))) as pool:
        answers = list(pool.map(lambda item: item[1][1](), chosen))
    machines = []
    for (provider, (label, _, dispatch)), (tasks, error) in zip(chosen, answers):
        cache = read_json(STATE_DIR / web_files[provider]) if provider in web_files else None
        counts = {}
        for task in tasks:
            counts[task["state"]] = counts.get(task["state"], 0) + 1
        machines.append({"id": f"cloud:{provider}", "label": label, "class": "cloud", "provider": provider,
                         "web_read_at": (cache or {}).get("read_at"), "dispatch": dispatch, "tasks": tasks, "error": error, "counts": counts,
                         "status": "online" if error is None else "unavailable"})
    return machines


def collect_all(include_cloud=False, cloud_providers=None):
    from concurrent.futures import ThreadPoolExecutor

    remote, error = ssh_machines()
    with ThreadPoolExecutor(max_workers=8) as pool:
        local = pool.submit(collect_local)
        ssh = [pool.submit(collect_ssh, m) for m in remote]
        cloud = pool.submit(collect_cloud, cloud_providers) if include_cloud else None
        machines = [local.result()] + [f.result() for f in ssh] + (cloud.result() if cloud else [])
    return {"schema": "machines-v1", "machines": machines, "herdr_error": error}
