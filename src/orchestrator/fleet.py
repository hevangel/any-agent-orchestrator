"""Live herdr agent control, interactive launching, and scheduled runs."""

from __future__ import annotations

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
    targets = [machine] if machine else ["local", *[m["label"] for m in machines.herdr_machines()[0] if m.get("label")]]
    rows = []
    errors = {}
    for label in targets:
        m_arg = _machine_arg(label)
        ok, data, err = drivers._herdr(m_arg, "agent", "list", timeout=20)
        if not ok:
            errors[label] = err or "herdr agent list failed"
            continue
        agents = ((data or {}).get("result") or {}).get("agents") or []
        for a in agents:
            rows.append({
                "machine": label,
                "name": a.get("name") or a.get("agent_name") or a.get("pane_id"),
                "agent": a.get("agent"),
                "status": a.get("agent_status") or "unknown",
                "pane_id": a.get("pane_id"),
                "workspace_id": a.get("workspace_id"),
                "cwd": a.get("cwd"),
                "title": a.get("terminal_title_stripped") or a.get("terminal_title"),
            })
    return {"agents": rows, "errors": errors, "collected_at": _now().isoformat()}


def read_agent_log(target, machine=None, lines=120, source="recent-unwrapped"):
    """Read recent output from a running herdr agent (falling back to pane read)."""
    m_arg = _machine_arg(machine)
    ok, data, err = drivers._herdr(m_arg, "agent", "read", target, "--source", source, "--lines", str(lines), timeout=20)
    if not ok:
        ok, data, err = drivers._herdr(m_arg, "pane", "read", target, "--source", source, "--lines", str(lines), timeout=20)
    return {"ok": ok, "text": drivers._text(data) if data else "", "error": err}


def send_agent_input(target, text, machine=None, keys=False):
    """Send prompt text or keystrokes to a running herdr agent."""
    m_arg = _machine_arg(machine)
    if keys:
        parts = text.split() if isinstance(text, str) else list(text)
        ok, _, err = drivers._herdr(m_arg, "agent", "send-keys", target, *parts, timeout=20)
        if not ok:
            ok, _, err = drivers._herdr(m_arg, "pane", "send-keys", target, *parts, timeout=20)
        return {"ok": ok, "error": err}
    ok, _, err = drivers._herdr(m_arg, "agent", "prompt", target, text, "--wait", "--timeout", "1000", timeout=20)
    if not ok:
        ok, _, err = drivers._herdr(m_arg, "pane", "send-text", target, text, timeout=20)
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
    meta = config.catalog().get(agent)
    if not meta or not meta.get("herdr_kind"):
        raise ValueError(f"{agent} has no herdr_kind in agents.json")
    host = machine or "local"
    m_arg = _machine_arg(host)
    resolved_cwd = cwd or resolve_repo_cwd(repo, host)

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

    cli_args = extra + drivers.permission_args(agent, permission) + drivers.model_args(agent, model)
    trust = config.Settings().get("AAO_TRUST_FOLDERS", "1") != "0"
    launched_name, err, _, _ = drivers.start_interactive(agent, m_arg, pane, cli_args, name=label, trust_folders=trust)
    if err:
        raise RuntimeError(err)

    full_prompt = (prompt or "").strip()
    if issue:
        issue_prefix = f"Work on GitHub issue {issue}."
        full_prompt = f"{issue_prefix}\n\n{full_prompt}".strip()
    if full_prompt:
        ok, _, err = drivers._herdr(m_arg, "agent", "prompt", launched_name, full_prompt, "--wait", "--timeout", "1000", timeout=20)
        if not ok:
            raise RuntimeError(err or "failed to send initial prompt")

    return {
        "ok": True,
        "machine": host,
        "agent": agent,
        "agent_name": launched_name,
        "workspace_id": ws_id,
        "pane_id": pane,
        "cwd": resolved_cwd,
        "repo": repo,
        "worktree_branch": worktree_branch,
        "account": selected.id if selected else None,
    }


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


def next_cron_time(cron_expr, after=None):
    """Compute the next UTC datetime matching a 5-field cron expression."""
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
        # Python weekday(): Mon=0..Sun=6 -> cron Sun=0, Mon=1..Sat=6
        cron_dow = (cur.weekday() + 1) % 7
        if cur.month in mons and cur.day in doms and cron_dow in dows and cur.hour in hours and cur.minute in mins:
            return cur
        cur += timedelta(minutes=1)
    raise ValueError(f"no matching time within 1 year for {cron_expr!r}")


def _compute_next_run(schedule, after=None):
    base = after or _now()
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


def create_schedule(name, agent, machine="local", interval_minutes=None, cron=None,
                    cwd=None, repo=None, worktree_branch=None, account=None,
                    prompt=None, issue=None, permission=None, model=None, path=None):
    if not cron and not interval_minutes:
        raise ValueError("specify either interval_minutes or cron")
    if cron:
        next_cron_time(cron)
    if interval_minutes is not None and int(interval_minutes) <= 0:
        raise ValueError("interval_minutes must be > 0")
    meta = config.catalog().get(agent)
    if not meta or not meta.get("herdr_kind"):
        raise ValueError(f"{agent} has no herdr_kind in agents.json")

    now = _now()
    entry = {
        "id": f"sched-{uuid.uuid4().hex[:8]}",
        "name": name or f"{agent} on {machine or 'local'}",
        "enabled": True,
        "interval_minutes": int(interval_minutes) if interval_minutes else None,
        "cron": cron.strip() if cron else None,
        "spec": {
            "agent": agent,
            "machine": machine or "local",
            "cwd": cwd,
            "repo": repo,
            "worktree_branch": worktree_branch,
            "account": account,
            "prompt": prompt,
            "issue": issue,
            "permission": permission,
            "model": model,
        },
        "created_at": now.isoformat(),
        "next_run_at": None,
        "last_run_at": None,
        "last_status": None,
        "last_error": None,
        "last_agent_name": None,
        "run_count": 0,
    }
    entry["next_run_at"] = _compute_next_run(entry, now)
    schedules = load_schedules(path)
    schedules.append(entry)
    save_schedules(schedules, path)
    return entry


def set_schedule_enabled(schedule_id, enabled, path=None):
    schedules = load_schedules(path)
    for s in schedules:
        if s.get("id") == schedule_id:
            s["enabled"] = bool(enabled)
            if enabled:
                s["next_run_at"] = _compute_next_run(s)
            save_schedules(schedules, path)
            return s
    raise KeyError(f"schedule {schedule_id!r} not found")


def delete_schedule(schedule_id, path=None):
    schedules = load_schedules(path)
    kept = [s for s in schedules if s.get("id") != schedule_id]
    if len(kept) == len(schedules):
        raise KeyError(f"schedule {schedule_id!r} not found")
    save_schedules(kept, path)
    return True


def _execute_schedule(s):
    now = _now()
    s["last_run_at"] = now.isoformat()
    s["next_run_at"] = _compute_next_run(s, now)
    s["run_count"] = int(s.get("run_count") or 0) + 1
    try:
        res = launch_agent(**{k: v for k, v in (s.get("spec") or {}).items() if v is not None})
        s["last_status"] = "launched"
        s["last_error"] = None
        s["last_agent_name"] = res.get("agent_name")
        return {"ok": True, "result": res, "schedule": s}
    except Exception as exc:
        s["last_status"] = "error"
        s["last_error"] = str(exc)
        return {"ok": False, "error": str(exc), "schedule": s}


def run_schedule_now(schedule_id, path=None):
    schedules = load_schedules(path)
    for s in schedules:
        if s.get("id") == schedule_id:
            res = _execute_schedule(s)
            save_schedules(schedules, path)
            return res
    raise KeyError(f"schedule {schedule_id!r} not found")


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
            ran.append(_execute_schedule(s))
            changed = True
    if changed:
        save_schedules(schedules, path)
    return ran
