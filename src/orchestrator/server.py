"""Local dashboard server: static page + JSON API + background collectors."""

import json
import threading
import time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from orchestrator.collect import COLLECTORS
from orchestrator.plan_prices import PLANS_FILE
from orchestrator.state import DASHBOARD_DIR, DATA_DIR, STATE_DIR, read_json

INTERVALS = {"machines": 60, "cloud": 120, "quotas": 900, "usage": 3600}
SCHEDULE_TICK_SECONDS = 60.0
AUTO_APPROVE_TICK_SECONDS = 15.0
CLOUD_WEB_REFRESH_SECONDS = 300.0
API_FILES = {
    "machines": STATE_DIR / "machines.json",
    "cloud": STATE_DIR / "cloud.json",
    "quotas": STATE_DIR / "quotas.json",
    "usage": STATE_DIR / "usage.json",
    "free-tokens": DATA_DIR / "free_tokens.json",
    "prices": DATA_DIR / "api_prices.json",
}
_status = {name: {"running": False, "last_ok": None, "last_error": None} for name in COLLECTORS}
_locks = {name: threading.Lock() for name in COLLECTORS}
_auto_approve_lock = threading.Lock()
_cloud_web_lock = threading.Lock()


def _refresh_cloud_web():
    from orchestrator import machines

    if not _cloud_web_lock.acquire(blocking=False):
        return
    try:
        machines.refresh_cloud_web()
        run_collector("cloud", blocking=True)
    except Exception:
        pass
    finally:
        _cloud_web_lock.release()


def _tick_auto_approve():
    from orchestrator import agent_questions

    if not _auto_approve_lock.acquire(blocking=False):
        return
    try:
        agent_questions.tick_auto_approve()
    except Exception:
        pass
    finally:
        _auto_approve_lock.release()


def run_collector(name, *, blocking=False):
    if not _locks[name].acquire(blocking=blocking):
        return
    _status[name]["running"] = True
    try:
        COLLECTORS[name]()
        _status[name]["last_ok"] = time.time()
        _status[name]["last_error"] = None
    except Exception as exc:  # keep the server alive; surface the error in /api/status
        _status[name]["last_error"] = f"{type(exc).__name__}: {exc}"
    finally:
        _status[name]["running"] = False
        _locks[name].release()


def _scheduler(intervals):
    from orchestrator import agent_questions, fleet

    due = {name: 0.0 for name in intervals}
    next_sched = 0.0
    next_auto = 0.0
    next_cloud_web = 0.0
    while True:
        now = time.time()
        for name, interval in intervals.items():
            if now >= due[name]:
                due[name] = now + interval
                threading.Thread(target=run_collector, args=(name,), daemon=True).start()
        if now >= next_sched:
            next_sched = now + SCHEDULE_TICK_SECONDS
            try:
                fleet.tick_schedules()
            except Exception:
                pass
        if now >= next_auto:
            next_auto = now + AUTO_APPROVE_TICK_SECONDS
            threading.Thread(target=_tick_auto_approve, daemon=True).start()
        if now >= next_cloud_web:
            next_cloud_web = now + CLOUD_WEB_REFRESH_SECONDS
            threading.Thread(target=_refresh_cloud_web, daemon=True).start()
        time.sleep(5)


def projects_payload():
    """projects/*.json as committed, with the external/ rule checked and local locations attached; no network calls."""
    from orchestrator import projects

    locations = projects.load_locations()
    out = []
    for doc in projects.load_all():
        try:
            warnings = projects.tree_warnings(doc) + projects.validate(doc, f"{doc.get('id')}.json")
            repo = projects.attach_locations(doc, locations)
        except (KeyError, TypeError, AttributeError) as exc:
            warnings = [f"unreadable config: {exc}"]
            repo = doc.get("repo")
        out.append({**doc, "repo": repo, "warnings": warnings})
    return {"projects": out}


def agents_preview(cached=None):
    """Read the last complete fleet without starting subprocesses or waiting for SSH."""
    from orchestrator import agent_questions, fleet

    snapshot = read_json(API_FILES["machines"]) or {}
    live, options = cached or (None, None)
    if not live or (snapshot.get("collected_at") or "") > (live.get("collected_at") or ""):
        agents = []
        for machine in snapshot.get("machines") or []:
            if machine.get("class") not in ("local", "ssh"):
                continue
            label = "local" if machine["class"] == "local" else machine.get("label")
            if label:
                agents.extend({**a, "machine": label} for a in (machine.get("herdr") or {}).get("agents") or [])
        live = {"agents": agents, "collected_at": snapshot.get("collected_at")}
    return {"live": live, "options": options, "preview": True,
            "schedules": fleet.load_schedules(), "auto_approve": agent_questions.list_auto_approve()}


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(DASHBOARD_DIR), **kwargs)

    def log_message(self, fmt, *args):
        pass

    def _json(self, payload, status=200):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        length = int(self.headers.get("Content-Length") or 0)
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
            return data if isinstance(data, dict) else {}
        except ValueError:
            return {}

    def do_GET(self):
        from orchestrator import agent_questions, fleet

        url = urlparse(self.path)
        if url.path.startswith("/api/"):
            name = url.path[5:]
            if name == "status":
                return self._json(_status)
            if name == "projects":
                return self._json(projects_payload())
            if name == "agents/preview":
                return self._json(agents_preview(getattr(self.server, "last_agents", None)))
            if name == "agents":
                from orchestrator import agent_questions

                machine = (parse_qs(url.query).get("machine") or [None])[0]
                live = fleet.list_agents(machine=machine)
                options = fleet.launch_options()
                if not machine:
                    self.server.last_agents = (live, options)
                return self._json({
                    "live": live,
                    "options": options,
                    "schedules": fleet.load_schedules(),
                    "auto_approve": agent_questions.list_auto_approve(),
                })
            if name == "schedules":
                return self._json({"schedules": fleet.load_schedules()})
            if name in API_FILES:
                data = read_json(API_FILES[name])
                if name == "prices" and data is not None:  # the Price tab shows API and plan prices
                    data = {**data, "plans": read_json(PLANS_FILE) or {"missing": True}}
                return self._json(data if data is not None else {"missing": True}, 200)
            return self._json({"error": "not found"}, 404)
        return super().do_GET()

    def do_POST(self):
        from orchestrator import agent_questions, fleet

        url = urlparse(self.path)
        if url.path == "/api/refresh":
            names = parse_qs(url.query).get("what", list(COLLECTORS))
            for name in names:
                if name in COLLECTORS:
                    threading.Thread(target=run_collector, args=(name,), daemon=True).start()
            return self._json({"started": names})

        body = self._read_body()
        try:
            if url.path == "/api/agents/launch":
                res = fleet.launch_agent(
                    agent=body.get("agent"),
                    machine=body.get("machine") or "local",
                    cwd=body.get("cwd") or None,
                    repo=body.get("repo") or None,
                    worktree_branch=body.get("worktree_branch") or None,
                    account=body.get("account") or None,
                    prompt=body.get("prompt") or None,
                    issue=body.get("issue") or None,
                    permission=body.get("permission") or None,
                    model=body.get("model") or None,
                    name=body.get("name") or None,
                )
                return self._json(res)
            if url.path in ("/api/agents/questions", "/api/agents/answer"):
                from orchestrator import agent_questions

                machine, target = body.get("machine") or "local", body.get("target") or ""
                if not target:
                    raise ValueError("Select an agent")
                if url.path.endswith("/questions"):
                    res = agent_questions.inspect(target, machine)
                    res["auto_approve"] = agent_questions.is_auto_approve(target, machine)
                    return self._json(res)
                return self._json(agent_questions.answer(target, machine, body.get("revision"), body.get("answers")))
            if url.path == "/api/agents/auto-approve":
                from orchestrator import agent_questions

                machine, target = body.get("machine") or "local", body.get("target") or ""
                if not target:
                    raise ValueError("Select an agent")
                enabled = bool(body.get("enabled"))
                res = agent_questions.set_auto_approve(target, machine, enabled)
                if enabled:
                    threading.Thread(target=agent_questions.auto_approve_once, args=(target, machine), daemon=True).start()
                return self._json(res)
            if url.path == "/api/agents/read":
                return self._json(fleet.read_agent_log(
                    body.get("target") or "",
                    machine=body.get("machine") or None,
                    lines=int(body.get("lines") or 120),
                    source=body.get("source") or "recent-unwrapped",
                ))
            if url.path == "/api/agents/input":
                if isinstance(body.get("targets"), list):
                    return self._json(fleet.send_agents_input(
                        body["targets"],
                        body.get("text") or "",
                        keys=bool(body.get("keys")),
                    ))
                return self._json(fleet.send_agent_input(
                    body.get("target") or "",
                    body.get("text") or "",
                    machine=body.get("machine") or None,
                    keys=bool(body.get("keys")),
                ))
            if url.path == "/api/agents/stop":
                return self._json(fleet.stop_agent(
                    body.get("target") or "",
                    machine=body.get("machine") or None,
                    kill=bool(body.get("kill")),
                    workspace_id=body.get("workspace_id") or None,
                ))
            if url.path == "/api/schedules":
                entry = fleet.create_schedule(
                    prompt=body.get("prompt") or "",
                    targets=body.get("targets") or [],
                    one_off=bool(body.get("one_off")), after_minutes=body.get("after_minutes"),
                    run_at=body.get("run_at"), wait_for_idle=bool(body.get("wait_for_idle")),
                    interval_minutes=body.get("interval_minutes"),
                    cron=body.get("cron") or None,
                    only_when_idle=bool(body.get("only_when_idle")),
                    name=body.get("name") or None,
                )
                return self._json({"ok": True, "schedule": entry})
            if url.path == "/api/cloud/open":
                return self._json(fleet.open_cloud_session(
                    body.get("provider") or "", body.get("id") or "",
                    title=body.get("title") or None, url=body.get("url") or None))
            if url.path in ("/api/cloud/refresh", "/api/cloud/antigravity-refresh", "/api/cloud/claude-refresh", "/api/cloud/codex-refresh"):
                from orchestrator import machines

                with _cloud_web_lock:
                    if url.path == "/api/cloud/refresh":
                        res = machines.refresh_cloud_web()
                    elif "antigravity" in url.path:
                        res = machines.refresh_antigravity_cloud()
                    elif "claude" in url.path:
                        res = machines.refresh_claude_cloud()
                    else:
                        res = machines.refresh_codex_cloud()
                    run_collector("cloud", blocking=True)
                if _status["cloud"]["last_error"]:
                    return self._json({"ok": False, "error": _status["cloud"]["last_error"]})
                return self._json(res)
            if url.path == "/api/schedules/toggle":
                entry = fleet.set_schedule_enabled(body.get("id"), bool(body.get("enabled")))
                return self._json({"ok": True, "schedule": entry})
            if url.path == "/api/schedules/run":
                return self._json(fleet.run_schedule_now(body.get("id")))
            if url.path == "/api/schedules/delete":
                fleet.delete_schedule(body.get("id"))
                return self._json({"ok": True})
        except (ValueError, KeyError, RuntimeError) as exc:
            return self._json({"ok": False, "error": str(exc)}, 400)
        return self._json({"error": "not found"}, 404)


def serve(host="127.0.0.1", port=8765, refresh=True):
    if refresh:
        threading.Thread(target=_scheduler, args=(INTERVALS,), daemon=True).start()
    server = ThreadingHTTPServer((host, port), Handler)
    print(f"dashboard: http://{host}:{port}/")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
