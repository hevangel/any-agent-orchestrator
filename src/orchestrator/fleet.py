"""Live herdr agent control, interactive launching, and scheduled prompts into running agents."""

from __future__ import annotations

from functools import wraps
from pathlib import Path
import json
import os
import re
import uuid
from datetime import datetime, timedelta, timezone

from orchestrator import accounts, config, drivers, machines, projects
from orchestrator.state import STATE_DIR, read_json, write_json

SCHEDULES_FILE = STATE_DIR / "schedules.json"
SCHEDULES_SCHEMA = "aao-schedules-v1"


def _now():
    return datetime.now(timezone.utc)


def _machine_arg(machine):
    return None if machine in (None, "", "local") else machine


# ------------------------------------------------------------- live herdr agents

def list_agents(machine=None):
    """Query live running herdr agents on one machine or across local + all SSH machines."""
    from concurrent.futures import ThreadPoolExecutor

    targets = [machine] if machine else ["local", *[m["label"] for m in machines.herdr_machines()[0] if m.get("label")]]
    # Each remote answers in 1-3 s over SSH; ask them all at once so the slowest one sets the wait.
    with ThreadPoolExecutor(max_workers=max(1, min(16, len(targets)))) as pool:
        answers = list(pool.map(lambda label: drivers._herdr(_machine_arg(label), "agent", "list", timeout=20), targets))
    rows = []
    errors = {}
    for label, (ok, data, err) in zip(targets, answers):
        if not ok:
            errors[label] = err or "herdr agent list failed"
            continue
        agents = ((data or {}).get("result") or {}).get("agents") or []
        for a in agents:
            # Agents herdr never sees working (agents.json busy_markers: Grok) are read from their screen.
            status = drivers.screen_status(a.get("agent"), a.get("agent_status") or "unknown",
                                           _machine_arg(label), a.get("pane_id"))
            rows.append({
                "machine": label,
                "name": a.get("name") or a.get("agent_name") or a.get("pane_id"),
                "agent": a.get("agent"),
                "status": status,
                "pane_id": a.get("pane_id"),
                "workspace_id": a.get("workspace_id"),
                "cwd": a.get("cwd"),
                "title": a.get("terminal_title_stripped") or a.get("terminal_title"),
            })
    return {"agents": rows, "errors": errors, "collected_at": _now().isoformat()}


AGENT_COLUMNS = {"status": "Status", "machine": "Machine", "name": "Name", "agent": "Agent",
                 "cwd": "Dir/Repo", "title": "Title"}


def sorted_agents(rows, column=None, descending=False):
    """Natural ordering by displayed value, keeping missing values last in either direction."""
    if not column:
        return rows

    def value(row):
        if column == "name":
            return row.get("session") or row.get("name") or row.get("pane_id") or ""
        return row.get(column) or ""

    def key(row):
        return tuple(int(part) if part.isdecimal() else part.casefold() for part in re.split(r"(\d+)", value(row)))

    return sorted((row for row in rows if value(row)), key=key, reverse=descending) + [r for r in rows if not value(r)]


def running_agents(machine=None):
    """The unified control list, retaining provider-qualified targets for cloud rows."""
    from orchestrator import cloud_control

    result = list_agents(machine) if machine != "cloud" else {"agents": [], "errors": {}}
    if machine in (None, "", "cloud"):
        result["agents"] = [*result["agents"], *cloud_control.rows()]
    return result


def read_agent_log(target, machine=None, lines=120, source="recent-unwrapped"):
    """Read recent output from a running herdr agent (falling back to pane read)."""
    if machine == "cloud":
        from orchestrator import cloud_control

        return cloud_control.action(target, "read")
    m_arg = _machine_arg(machine)
    ok, data, err = drivers._herdr(m_arg, "agent", "read", target, "--source", source, "--lines", str(lines), timeout=20)
    if not ok:
        ok, data, err = drivers._herdr(m_arg, "pane", "read", target, "--source", source, "--lines", str(lines), timeout=20)
    return {"ok": ok, "text": drivers._text(data) if data else "", "error": err}


def send_agent_input(target, text, machine=None, keys=False):
    """Send prompt text or keystrokes to a running herdr agent."""
    if machine == "cloud":
        from orchestrator import cloud_control

        if keys:
            return {"ok": False, "error": "Cloud sessions accept text prompts only"}
        return cloud_control.action(target, "send", text)
    m_arg = _machine_arg(machine)
    if keys:
        parts = text.split() if isinstance(text, str) else list(text)
        ok, _, err = drivers._herdr(m_arg, "agent", "send-keys", target, *parts, timeout=20)
        if not ok:
            ok, _, err = drivers._herdr(m_arg, "pane", "send-keys", target, *parts, timeout=20)
        return {"ok": ok, "error": err}
    # No --wait: herdr types and submits the prompt before any wait starts, so a wait that times out
    # (the agent is still busy, or slow to show "working") is not a failed send. Typing the text again
    # after such an error left a second copy in the agent's input box.
    ok, _, err = drivers._herdr(m_arg, "agent", "prompt", target, text, timeout=20)
    if not ok and "agent_not_found" in (err or ""):
        # a plain pane herdr does not see as an agent: type the text and submit it
        ok, _, err = drivers._herdr(m_arg, "pane", "send-text", target, text, timeout=20)
        if ok:
            ok, _, err = drivers._herdr(m_arg, "pane", "send-keys", target, "Enter", timeout=20)
    return {"ok": ok, "error": err}


def send_agents_input(targets, text, keys=False):
    """Send prompt text or keystrokes to multiple running herdr agents."""
    results = []
    for item in targets or []:
        if isinstance(item, str):
            machine, _, target = item.partition(":") if ":" in item else (None, "", item)
        else:
            target = item.get("target") or ""
            machine = item.get("machine")
        res = send_agent_input(target, text, machine=machine, keys=keys)
        results.append({"machine": machine or "local", "target": target, **res})
    return {"ok": bool(results) and all(r["ok"] for r in results), "results": results}


def stop_agent(target, machine=None, kill=False, workspace_id=None):
    """Stop or kill a running herdr agent (and optionally close its workspace)."""
    if machine == "cloud":
        from orchestrator import cloud_control

        return cloud_control.action(target, "kill" if kill else "stop")
    m_arg = _machine_arg(machine)
    action = "kill" if kill else "stop"
    ok, _, err = drivers._herdr(m_arg, "agent", action, target, timeout=20)
    if not ok and kill:
        ok, _, err = drivers._herdr(m_arg, "agent", "stop", target, timeout=20)
    if workspace_id and (kill or not ok):
        ws_ok, _, ws_err = drivers._herdr(m_arg, "workspace", "close", workspace_id, timeout=20)
        ok = ok or ws_ok
        if not ok:
            err = ws_err or err
    return {"ok": ok, "error": err}


# ------------------------------------------------------------- launch into herdr

def launch_options():
    """Return available machines, herdr-capable agents, repos/checkouts, and accounts."""
    ssh_machines, _ = machines.herdr_machines()
    machine_list = ["local", *[m["label"] for m in ssh_machines if m.get("label")]]
    agent_list = [
        {"id": a["id"], "name": a.get("name") or a["id"], "herdr_kind": a["herdr_kind"]}
        for a in config.catalog().values() if a.get("herdr_kind")
    ]
    locs = projects.load_locations()
    repos = []
    seen = set()
    for doc in projects.load_all():
        repo_tree = projects.attach_locations(doc, locs)
        for rel_path, node in projects.iter_repos(repo_tree):
            name = node.get("name")
            if not name or name in seen:
                continue
            seen.add(name)
            repos.append({
                "project_id": doc.get("id"),
                "repo": name,
                "path_in_parent": rel_path or ".",
                "locations": node.get("locations") or [],
            })
    accts = [{"id": a.id, "agent": a.agent, "tier": a.tier, "hosts": a.hosts} for a in accounts.load_accounts()]
    return {"machines": machine_list, "agents": agent_list, "repos": repos, "accounts": accts}


def resolve_repo_cwd(repo, machine="local"):
    """Pick the best checkout path for `repo` on `machine` from workspace/project-location.json."""
    if not repo:
        return None
    locs = projects.load_locations().get("repos", {}).get(repo, {})
    entries = locs.get("locations") or []
    preferred_id = locs.get("preferred")
    target_machine = machine or "local"
    matching = [e for e in entries if e.get("machine") == target_machine and e.get("path")]
    for e in matching:
        if preferred_id and e.get("id") == preferred_id:
            return e["path"]
    if matching:
        return matching[0]["path"]
    for e in entries:
        if e.get("path"):
            return e["path"]
    return None


def launch_agent(agent, machine="local", cwd=None, repo=None, worktree_branch=None, account=None,
                 prompt=None, issue=None, permission=None, model=None, name=None):
    """Create a herdr workspace (and optional git worktree), start `agent`, and send initial prompt."""
    cloud = machine == "cloud"
    cloud_args = []
    if cloud:
        from orchestrator import cloud_control

        if cwd or worktree_branch or account or model:
            raise ValueError("Local checkout options, account and model overrides do not apply to cloud launch")
        prompt = ((f"Work on GitHub issue {issue}.\n\n" if issue else "") + (prompt or "")).strip()
        if not prompt:
            raise ValueError("Cloud launch requires an initial prompt")
        if agent not in ("kiro", "claude"):
            return cloud_control.launch(agent, prompt, repo)
        if repo and not re.fullmatch(r"[\w.-]+/[\w.-]+", repo):
            raise ValueError("Cloud repository must be owner/name")
        if agent == "claude":
            cwd = resolve_repo_cwd(repo, "local") if repo else None
            if repo and (not cwd or not os.path.isdir(cwd)):
                raise ValueError("Claude cloud requires a local checkout of the selected repository")
            cloud_args = ["--cloud", prompt]
        else:
            cloud_args = ["chat", "--v3", "--cloud", *(["--repo", repo] if repo else [])]
        machine = "local"
    meta = config.catalog().get(agent)
    if not meta or not meta.get("herdr_kind"):
        raise ValueError(f"{agent} has no herdr_kind in agents.json")
    host = machine or "local"
    m_arg = _machine_arg(host)
    resolved_cwd = cwd if cloud else cwd or resolve_repo_cwd(repo, host)

    selected = None
    if account == "auto":
        selected, _ = accounts.choose(agent, host)
    elif account:
        selected = next((a for a in accounts.load_accounts() if a.id == account), None)
        if selected is None:
            raise ValueError(f"unknown account {account!r}")
    env, extra = accounts.launch_spec(selected, meta) if selected else ({}, [])

    label = name or f"aao-{agent}-{uuid.uuid4().hex[:6]}"
    ws_args = ["workspace", "create", "--no-focus", "--label", label]
    if resolved_cwd:
        ws_args += ["--cwd", resolved_cwd]
    for k, v in env.items():
        ws_args += ["--env", f"{k}={v}"]
    ok, created, err = drivers._herdr(m_arg, *ws_args, timeout=30)
    if not ok or not created:
        raise RuntimeError(err or "herdr workspace create failed")
    created_res = created.get("result") if isinstance(created.get("result"), dict) else created
    ws_id = (created_res.get("workspace") or {}).get("workspace_id")
    pane = (created_res.get("root_pane") or {}).get("pane_id")

    if worktree_branch:
        ok, wt, err = drivers._herdr(m_arg, "worktree", "create", "--workspace", ws_id,
                                     "--branch", worktree_branch, "--no-focus", timeout=30)
        if not ok or not wt:
            raise RuntimeError(err or "herdr worktree create failed")
        wt_res = wt.get("result") if isinstance(wt.get("result"), dict) else wt
        pane = (wt_res.get("root_pane") or {}).get("pane_id") or pane
        ws_id = (wt_res.get("workspace") or {}).get("workspace_id") or ws_id

    if not pane:
        raise RuntimeError("herdr workspace response has no root_pane")

    cli_args = cloud_args or extra + drivers.permission_args(agent, permission) + drivers.model_args(agent, model)
    trust = config.Settings().get("AAO_TRUST_FOLDERS", "1") != "0"
    launched_name, err, _, _ = drivers.start_interactive(agent, m_arg, pane, cli_args, name=label, trust_folders=trust)
    if err:
        raise RuntimeError(err)

    full_prompt = "" if cloud and agent == "claude" else (prompt or "").strip()
    if issue and not cloud:
        issue_prefix = f"Work on GitHub issue {issue}."
        full_prompt = f"{issue_prefix}\n\n{full_prompt}".strip()
    if full_prompt:
        ok, _, err = drivers._herdr(m_arg, "agent", "prompt", launched_name, full_prompt, timeout=20)
        if not ok:
            raise RuntimeError(err or "failed to send initial prompt")

    return {
        "ok": True,
        "machine": "cloud" if cloud else host,
        "agent": agent,
        "agent_name": launched_name,
        "workspace_id": ws_id,
        "pane_id": pane,
        "cwd": resolved_cwd,
        "repo": repo,
        "worktree_branch": worktree_branch,
        "account": selected.id if selected else None,
    }


# ------------------------------------------------------------- cloud sessions in herdr

CLOUD_WORKSPACE = "aao-cloud-agents"   # herdr workspace that holds one tab per opened cloud session


def cloud_open_command(provider, session_id, url=None, trust_folders=True):
    """The interactive command (agents.json CLI id, args) that attaches to an existing cloud session."""
    if provider == "kiro":
        # --resume-id detects a cloud session ID by itself; --trust-workspace answers Kiro's
        # "Trust this workspace?" for this launch only (agents.json permission flag)
        return "kiro", ["chat", "--resume-id", session_id, *(["--trust-workspace"] if trust_folders else [])]
    if provider == "claude":
        return "claude", ["--cloud", url or session_id]       # attach by session ID or claude.ai/code URL
    if provider == "codex":
        return "codex", ["cloud"]   # Codex has no attach for one task: open its cloud task browser
    raise ValueError(f"unknown cloud provider {provider!r}")


def _herdr_result(data):
    return data.get("result") if isinstance((data or {}).get("result"), dict) else (data or {})


def _readable_herdr_error(err):
    """Herdr CLI failures are JSON on stderr; show the message, not the envelope."""
    if not err:
        return err
    try:
        data = json.loads(err)
    except (TypeError, ValueError):
        return err
    if isinstance(data, dict):
        nested = data.get("error")
        if isinstance(nested, dict) and nested.get("message"):
            return nested["message"]
        if data.get("message"):
            return data["message"]
    return err


def cloud_agent_name(provider, session_id):
    """Stable herdr agent name for one Kiro or Claude cloud session."""
    if provider == "codex" or not session_id:
        return None
    return f"cloud-{provider}-{re.sub(r'[^A-Za-z0-9]', '', session_id)[-8:]}"


def _live_named_agent(name):
    if not name:
        return None
    ok, data, err = drivers._herdr(None, "agent", "list", timeout=20)
    if not ok:
        raise RuntimeError(_readable_herdr_error(err) or "herdr agent list failed")
    for agent in _herdr_result(data).get("agents") or []:
        if (agent.get("name") or agent.get("agent_name")) == name:
            return agent
    return None


def _workspace_label(workspace_id, listed=None):
    workspaces = listed
    if workspaces is None:
        ok, data, _ = drivers._herdr(None, "workspace", "list", timeout=20)
        workspaces = _herdr_result(data).get("workspaces") or [] if ok else []
    match = next((w for w in workspaces if w.get("workspace_id") == workspace_id), None)
    return (match or {}).get("label") or workspace_id or CLOUD_WORKSPACE


def _close_created_tab(tab_id):
    if tab_id:
        drivers._herdr(None, "tab", "close", tab_id, timeout=20)


def _reused_cloud_session(agent, command, listed=None):
    ws_id = agent.get("workspace_id")
    return {"ok": True, "reused": True, "workspace": _workspace_label(ws_id, listed),
            "workspace_id": ws_id, "pane_id": agent.get("pane_id"),
            "agent_name": agent.get("name") or agent.get("agent_name"), "command": command}


def open_cloud_session(provider, session_id, title=None, url=None):
    """Open a cloud session in a tab of the local herdr workspace "aao-cloud-agents" (created if missing).

    A second open of the same Kiro or Claude session reuses the live named agent instead of
    creating another tab. The older herdr workspace labelled "cloud" is left alone.
    """
    if not session_id and provider != "codex":
        raise ValueError("a session id is required")
    trust = config.Settings().get("AAO_TRUST_FOLDERS", "1") != "0"
    console = provider in ("antigravity", "codex") and bool(session_id)
    if console:
        from orchestrator import cloud_control
        from orchestrator.state import ROOT

        target = f"{provider}:{session_id}"
        cloud_control.split_target(target)
        command = f"uv run --project {_quote(str(ROOT))} aao agents console {target}"
    else:
        cli, args = cloud_open_command(provider, session_id, url, trust_folders=trust)
        binary = config.catalog()[cli]["binary"]
        command = " ".join([binary, *(_quote(a) for a in args)])
    name = None if console else cloud_agent_name(provider, session_id)
    existing = _live_named_agent(name)
    if existing:
        return _reused_cloud_session(existing, command)
    label = (title or session_id or provider)[:40]
    # A cloud session runs remotely, so the local folder only matters for trust prompts: use home.
    home = os.path.expanduser("~")
    ok, listed, err = drivers._herdr(None, "workspace", "list", timeout=20)
    if not ok:
        raise RuntimeError(_readable_herdr_error(err) or "herdr workspace list failed")
    workspaces = _herdr_result(listed).get("workspaces") or []
    workspace = next((w for w in workspaces if w.get("label") == CLOUD_WORKSPACE), None)
    tab_id = None
    if workspace:
        ok, made, err = drivers._herdr(None, "tab", "create", "--workspace", workspace["workspace_id"],
                                       "--label", label, "--cwd", home, "--no-focus", timeout=30)
        if not ok:
            raise RuntimeError(_readable_herdr_error(err) or "herdr tab create failed")
        res = _herdr_result(made)
        ws_id = workspace["workspace_id"]
        tab_id = (res.get("tab") or {}).get("tab_id")
    else:
        ok, made, err = drivers._herdr(None, "workspace", "create", "--no-focus", "--label", CLOUD_WORKSPACE,
                                       "--cwd", home, timeout=30)
        if not ok:
            raise RuntimeError(_readable_herdr_error(err) or "herdr workspace create failed")
        res = _herdr_result(made)
        ws_id = (res.get("workspace") or {}).get("workspace_id")
        tab_id = (res.get("tab") or {}).get("tab_id") or (res.get("workspace") or {}).get("active_tab_id")
        if tab_id:
            drivers._herdr(None, "tab", "rename", tab_id, label, timeout=20)
    pane = (res.get("root_pane") or {}).get("pane_id")
    if not pane:
        _close_created_tab(tab_id)
        raise RuntimeError("herdr did not return a pane for the new tab")
    try:
        if console or provider == "codex":
            # the cloud task browser is not an agent herdr can detect: run it as a plain command
            ok, _, err = drivers._herdr(None, "pane", "run", pane, command, timeout=30)
            if not ok:
                raise RuntimeError(_readable_herdr_error(err) or "herdr pane run failed")
        else:
            # a named herdr agent: it shows under Running agents, and known startup screens (Claude's
            # folder trust) are answered from agents.json startup_forms
            started, err, _, _ = drivers.start_interactive(cli, None, pane, args, name=name, trust_folders=trust)
            if err:
                reused = _live_named_agent(name)
                if reused:
                    _close_created_tab(tab_id)
                    return _reused_cloud_session(reused, command, workspaces)
                raise RuntimeError(_readable_herdr_error(err))
            name = started
    except Exception:
        _close_created_tab(tab_id)
        raise
    return {"ok": True, "reused": False, "workspace": CLOUD_WORKSPACE, "workspace_id": ws_id, "pane_id": pane,
            "agent_name": name, "command": command}


def _quote(arg):
    """Quote one argument for the pane's shell (pwsh on Windows, sh elsewhere): ids and URLs only."""
    return arg if re.fullmatch(r"[A-Za-z0-9_./:@%?=&+-]+", arg) else "'" + arg.replace("'", "''") + "'"


# ------------------------------------------------------------- scheduled runs

def _parse_cron_field(expr, lo, hi):
    vals = set()
    for part in expr.split(","):
        step = 1
        if "/" in part:
            part, s = part.split("/", 1)
            step = int(s)
            if step <= 0:
                raise ValueError(f"invalid cron step {expr!r}")
        if part == "*":
            vals.update(range(lo, hi + 1, step))
        elif "-" in part:
            a, b = (int(x) for x in part.split("-", 1))
            if a < lo or b > hi or a > b:
                raise ValueError(f"cron range out of bounds: {expr!r}")
            vals.update(range(a, b + 1, step))
        else:
            v = int(part)
            if v < lo or v > hi:
                raise ValueError(f"cron value out of bounds: {expr!r}")
            vals.add(v)
    return vals


def next_cron_time(cron_expr, after=None, tz=None):
    """Next time matching a 5-field cron expression (min hour dom mon dow), as a UTC datetime.

    The fields are read in `tz`, by default this computer's local time zone (DST included).
    """
    fields = cron_expr.strip().split()
    if len(fields) != 5:
        raise ValueError("cron expression must have 5 fields: min hour dom mon dow")
    mins = _parse_cron_field(fields[0], 0, 59)
    hours = _parse_cron_field(fields[1], 0, 23)
    doms = _parse_cron_field(fields[2], 1, 31)
    mons = _parse_cron_field(fields[3], 1, 12)
    dows = _parse_cron_field(fields[4], 0, 7)
    if 7 in dows:
        dows.add(0)

    cur = (after or _now()).astimezone(timezone.utc).replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = cur + timedelta(days=366)
    while cur < limit:
        local = cur.astimezone(tz) if tz else cur.astimezone()
        # Python weekday(): Mon=0..Sun=6 -> cron Sun=0, Mon=1..Sat=6
        cron_dow = (local.weekday() + 1) % 7
        if (local.month in mons and local.day in doms and cron_dow in dows
                and local.hour in hours and local.minute in mins):
            return cur
        cur += timedelta(minutes=1)
    raise ValueError(f"no matching time within 1 year for {cron_expr!r}")


def _compute_next_run(schedule, after=None):
    base = after or _now()
    if schedule.get("one_off"):
        return schedule["run_at"]
    if schedule.get("cron"):
        return next_cron_time(schedule["cron"], base).isoformat()
    mins = int(schedule.get("interval_minutes") or 60)
    return (base + timedelta(minutes=mins)).isoformat()


def load_schedules(path=None):
    data = read_json(path or SCHEDULES_FILE)
    if not isinstance(data, dict) or not isinstance(data.get("schedules"), list):
        return []
    return data["schedules"]


def save_schedules(schedules, path=None):
    write_json(path or SCHEDULES_FILE, {"schema": SCHEDULES_SCHEMA, "schedules": schedules})


IDLE_STATES = {"idle", "done"}   # herdr agent_status values that mean "waiting for a prompt"


def _normalize_targets(targets):
    """`machine:target` strings or {machine, target} objects -> [{machine, target}]."""
    found = []
    for item in targets or []:
        if isinstance(item, str):
            machine, sep, target = item.partition(":")
            if not sep:
                machine, target = "local", item
        else:
            machine, target = item.get("machine"), item.get("target")
        target = (target or "").strip()
        if target:
            found.append({"machine": (machine or "local").strip() or "local", "target": target})
    return found


def _schedule_update(fn):
    """Serialize dashboard, TUI and CLI updates including overlapping scheduler ticks."""
    from inspect import signature
    params = signature(fn)

    @wraps(fn)
    def update(*args, **kwargs):
        from orchestrator import dispatch
        path = Path(params.bind(*args, **kwargs).arguments.get("path") or SCHEDULES_FILE)
        try:
            with dispatch.lock(path.parent / ("." + path.name + ".lockdir")):
                return fn(*args, **kwargs)
        except dispatch.DispatchError as exc:
            raise ValueError("A schedule update is already running. Try again shortly.") from exc
    return update


def schedule_cadence(s):
    if s.get("one_off"):
        return "Once" + (" (wait until idle)" if s.get("wait_for_idle") else "")
    return f"cron {s['cron']}" if s.get("cron") else f"every {s.get('interval_minutes')}m"


@_schedule_update
def create_schedule(prompt, targets, interval_minutes=None, cron=None, only_when_idle=False, name=None, path=None,
                    *, after_minutes=None, run_at=None, wait_for_idle=False, one_off=False):
    """Schedule a prompt once at a specified time, or repeatedly by interval or cron."""
    prompt = (prompt or "").strip()
    if not prompt:
        raise ValueError("a prompt is required")
    targets = _normalize_targets(targets)
    for item in targets:
        if item["machine"] == "cloud":
            from orchestrator import cloud_control
            cloud_control.split_target(item["target"])
    if not targets:
        raise ValueError("select at least one running agent")
    cron = (cron or "").strip() or None
    now = _now()
    one_off = bool(one_off or after_minutes is not None or run_at or wait_for_idle)
    if one_off:
        if cron or interval_minutes is not None or only_when_idle:
            raise ValueError("Choose either one-off or repeat settings")
        if run_at and after_minutes is not None:
            raise ValueError("Choose a delay or a date and time")
        if run_at:
            try:
                local = datetime.fromisoformat(str(run_at).replace("Z", "+00:00"))
                due = local.astimezone(timezone.utc)
            except (ValueError, OSError, OverflowError) as exc:
                raise ValueError("Enter a valid local date and time") from exc
            if due <= now:
                raise ValueError("Choose a future date and time")
        else:
            if after_minutes is not None and not re.fullmatch(r"[1-9][0-9]*", str(after_minutes)):
                raise ValueError("Delay must be a positive whole number of minutes")
            try:
                due = now + timedelta(minutes=int(after_minutes or 0))
            except OverflowError as exc:
                raise ValueError("Delay is too large") from exc
        targets = [dict(machine=m, target=t) for m, t in dict.fromkeys(
            (t["machine"], t["target"]) for t in targets)]
    elif cron:
        if interval_minutes is not None:
            raise ValueError("Choose either an interval or a cron expression")
        next_cron_time(cron)
    elif not re.fullmatch(r"[1-9][0-9]*", str(interval_minutes)):
        raise ValueError("Enter a positive whole number of minutes or a cron expression")

    who = ", ".join(f"{t['machine']}:{t['target']}" for t in targets[:3]) + (" ..." if len(targets) > 3 else "")
    entry = {
        "id": f"sched-{uuid.uuid4().hex[:8]}",
        "name": (name or "").strip() or f"{prompt[:40]} -> {who}",
        "enabled": True,
        "interval_minutes": None if cron or one_off else int(interval_minutes),
        "cron": cron,
        "only_when_idle": bool(only_when_idle),
        "prompt": prompt,
        "targets": targets,
        "created_at": now.isoformat(),
        "next_run_at": None,
        "last_run_at": None,
        "last_status": None,
        "last_error": None,
        "last_results": [],
        "run_count": 0,
    }
    if one_off:
        entry.update(one_off=True, run_at=due.isoformat(), wait_for_idle=bool(wait_for_idle))
    try:
        entry["next_run_at"] = _compute_next_run(entry, now)
    except OverflowError as exc:
        raise ValueError("Interval is too large") from exc
    schedules = load_schedules(path)
    schedules.append(entry)
    save_schedules(schedules, path)
    return entry


@_schedule_update
def set_schedule_enabled(schedule_id, enabled, path=None):
    schedules = load_schedules(path)
    for s in schedules:
        if s.get("id") == schedule_id:
            if s.get("finished_at"):
                raise ValueError("This one-off schedule has finished")
            s["enabled"] = bool(enabled)
            if enabled:
                s["next_run_at"] = _compute_next_run(s)
            save_schedules(schedules, path)
            return s
    raise KeyError(f"schedule {schedule_id!r} not found")


@_schedule_update
def delete_schedule(schedule_id, path=None):
    schedules = load_schedules(path)
    kept = [s for s in schedules if s.get("id") != schedule_id]
    if len(kept) == len(schedules):
        raise KeyError(f"schedule {schedule_id!r} not found")
    save_schedules(kept, path)
    return True


def _agent_statuses(machines_needed):
    """{(machine, name-or-pane): status} for the running agents on the given machines."""
    statuses = {}
    for machine in sorted(machines_needed):
        if machine == "cloud":
            # Never rely on a stale saved sidebar for an idle-only dispatch.
            for t in machines.cloud_kiro()[0]:
                statuses[("cloud", "kiro:" + t["id"])] = t["state"]
            continue
        for a in list_agents(machine).get("agents") or []:
            for key in (a.get("name"), a.get("pane_id")):
                if key:
                    statuses[(machine, key)] = a.get("status") or "unknown"
    return statuses


def _execute_schedule(s, now=None, checkpoint=None):
    now = now or _now()
    if s.get("finished_at"):
        raise ValueError("This one-off schedule has finished")
    s["last_run_at"] = now.isoformat()
    s["next_run_at"] = _compute_next_run(s, now)
    s["run_count"] = int(s.get("run_count") or 0) + 1
    if not s.get("targets"):
        s["last_status"], s["last_results"] = "error", []
        s["last_error"] = ("this schedule launches a new agent, which is no longer supported; "
                           "delete it and schedule a prompt into running agents instead")
        return {"ok": False, "error": s["last_error"], "results": [], "schedule": s}
    once = s.get("one_off")
    idle_only = bool(s.get("only_when_idle") or s.get("wait_for_idle"))
    # A busy target may be checked again. Never resubmit a finished or uncertain delivery.
    previous = {(r["machine"], r["target"]): r for r in s.get("last_results", [])
                if once and not r["skipped"]}
    needed = {t["machine"] for t in s["targets"]
              if t["machine"] != "cloud" or t["target"].startswith("kiro:")}
    statuses = _agent_statuses(needed) if idle_only else {}
    results = []
    for t in s["targets"]:
        row = {"machine": t["machine"], "target": t["target"]}
        key = (t["machine"], t["target"])
        if key in previous:
            results.append(previous[key])
            continue
        if idle_only:
            status = statuses.get((t["machine"], t["target"]))
            if status is None and t["machine"] == "cloud":
                from orchestrator import cloud_control
                status = cloud_control.idle_state(t["target"])
            if status is None and not once:
                results.append({**row, "ok": False, "skipped": False, "error": "agent is not running"})
                continue
            if status not in IDLE_STATES:
                results.append({**row, "ok": True, "skipped": True, "status": status})
                continue
        if once and checkpoint:
            previous[key] = {**row, "ok": False, "skipped": False, "error": "Delivery unconfirmed"}
            s["last_results"] = list(previous.values())
            checkpoint()
        res = send_agent_input(t["target"], s.get("prompt") or "", machine=t["machine"])
        results.append({**row, "ok": res["ok"], "skipped": False, "error": res.get("error")})
        if once:
            previous[key] = results[-1]
    sent = sum(1 for r in results if r["ok"] and not r["skipped"])
    skipped = sum(1 for r in results if r["skipped"])
    failed = [r for r in results if not r["ok"]]
    if failed and not sent:
        status = "error"
    elif failed or (sent and skipped):
        status = "partial"
    elif skipped:
        status = "skipped (busy)"
    else:
        status = "sent"
    if once:
        if skipped:
            status = f"Waiting for idle ({skipped} pending)"
            s["next_run_at"] = (now + timedelta(minutes=1)).isoformat()
        else:
            s.update(enabled=False, finished_at=now.isoformat(), next_run_at=None)
    s["last_status"] = status
    s["last_error"] = "; ".join(f"{r['machine']}:{r['target']}: {r.get('error') or 'failed'}" for r in failed) or None
    s["last_results"] = results
    return {"ok": not failed, "error": s["last_error"], "results": results, "schedule": s}


@_schedule_update
def run_schedule_now(schedule_id, path=None):
    schedules = load_schedules(path)
    for s in schedules:
        if s.get("id") == schedule_id:
            res = _execute_schedule(s, checkpoint=lambda: save_schedules(schedules, path))
            save_schedules(schedules, path)
            return res
    raise KeyError(f"schedule {schedule_id!r} not found")


@_schedule_update
def tick_schedules(now=None, path=None):
    """Run any enabled schedule whose next_run_at <= now."""
    cur = now or _now()
    schedules = load_schedules(path)
    ran = []
    changed = False
    for s in schedules:
        if not s.get("enabled"):
            continue
        due_raw = s.get("next_run_at")
        if not due_raw:
            continue
        try:
            due = datetime.fromisoformat(due_raw.replace("Z", "+00:00"))
        except ValueError:
            continue
        if due <= cur:
            ran.append(_execute_schedule(s, now=cur, checkpoint=lambda: save_schedules(schedules, path)))
            changed = True
    if changed:
        save_schedules(schedules, path)
    return ran
