"""Read structured terminal questions and replay user choices against the same screen."""

import hashlib
import json
import re
import threading
import time

from orchestrator import drivers
from orchestrator.state import STATE_DIR, read_json, write_json

PREFS_FILE = STATE_DIR / "agent_prefs.json"
PREFS_SCHEMA = "aao-agent-prefs-v1"
_PREFS_LOCK = threading.Lock()
_CLOUD_CHECK_INTERVAL = 60.0
_LAST_CLOUD_CHECK = {}

_MENU = re.compile(r"^\s*([>❯›●▶])?\s*(\d+)[.)]\s+(.+?)\s*$")
_COUNTER = re.compile(r"\b(?:Question\s+)?(\d+)\s+of\s+(\d+)\b", re.I)
_SECRET = re.compile(r"(?:enter|type|provide|paste)\b.{0,55}\b(?:password|api key|token|secret|otp|verification code)|"
                     r"sign in to|log in to|trust this (?:folder|workspace)|two.factor authentication", re.I)
_RUN_CMD_PROMPT = re.compile(
    r"\bdo\s+you\s+want\s+to\s+run\s+this\s+command\b"
    r"|\brun\s+this\s+command\s*\?"
    r"|\ballow\s+this\s+command\s*\?"
    r"|\bapprove\s+this\s+command\s*\?"
    r"|\bexecute\s+this\s+command\s*\?",
    re.I,
)
_YES_OPTION = re.compile(
    r"^(?:yes|y|allow|approve|run(?:\s+(?:this\s+)?command)?|allow\s+once|"
    r"yes,?\s+(?:run|allow|proceed)(?:\s+(?:this\s+)?command)?(?:\s+once)?)[.!]?$",
    re.I,
)
_REJECT_OPTION = re.compile(r"\b(?:always|don['’]?t\s+ask|never|remember|for\s+all|session)\b", re.I)
# Serialize navigation on a single terminal without blocking unrelated cloud logs.
_LOCKS = [threading.Lock() for _ in range(64)]


def _lock(machine, target):
    return _LOCKS[hash((machine or "local", target)) % len(_LOCKS)]


def revision(machine, target, questions):
    payload = json.dumps([machine or "local", target, questions], sort_keys=True)
    return hashlib.sha256(payload.encode()).hexdigest()


def terminal_question(text):
    """Only actionable numbered menus with a visible cursor. Ignore past transcript lists."""
    text = re.sub(r"\x1b\[[\d;?]*[ -/]*[@-~]", "", text).replace("\r", "")
    lines = text.splitlines()
    cursor = next((i for i in reversed(range(len(lines))) if (m := _MENU.match(lines[i])) and m[1]), None)
    if cursor is None:
        return None
    first = cursor
    while first and int(_MENU.match(lines[first])[2]) > 1:
        prev = next((i for i in range(first - 1, max(-1, first - 6), -1) if _MENU.match(lines[i])), None)
        if prev is None:
            return None
        first = prev
    options, selected = [], None
    for line in lines[first:]:
        m = _MENU.match(line)
        if m and int(m[2]) == len(options) + 1:
            if m[1]:
                selected = len(options)
            options.append(m[3])
        elif not line.strip() or re.search(r"Navigate|[↑↓]|esc to|enter to|tab to", line, re.I):
            break
        elif options:
            options[-1] += " " + line.strip()
    context = "\n".join(lines[max(0, first-18):first]).strip()
    if len(options) < 2 or selected is None or not context or _SECRET.search(context):
        return None
    footer = "\n".join(lines[first:])
    if not re.search(r"navigate|↑|↓|enter to|esc to|select an option", footer, re.I):
        return None
    match = list(_COUNTER.finditer(context)) if re.search(r"←.*→|left/right", text, re.I) else []
    step, total = map(int, match[-1].groups()) if match else (1, 1)
    if not 1 <= step <= total <= 20:
        return None
    return {"prompt": context, "options": options, "step": step, "total": total}, selected


def _visible(machine, target):
    from orchestrator import fleet
    result = fleet.read_agent_log(target, machine=machine, lines=160, source="visible")
    if not result.get("ok"):
        raise ValueError(result.get("error") or "Cannot read this agent")
    return terminal_question(result["text"])


def _key(machine, target, key):
    ok, _, error = drivers._herdr(None if machine == "local" else machine, "agent", "send-keys", target, key)
    if not ok:
        raise ValueError(error or "Agent did not accept the key")
    time.sleep(0.18)


def _goto(machine, target, step):
    previous = None
    for _ in range(21):
        screen = _visible(machine, target)
        if not screen:
            break
        page = screen[0]["step"]
        if page == previous:
            break
        previous = page
        if page == step:
            return screen
        if not 1 <= step <= screen[0]["total"]:
            break
        _key(machine, target, "right" if page < step else "left")
    raise ValueError("Question changed. Reload the log before answering.")


def _terminal(machine, target):
    from orchestrator import fleet
    log = fleet.read_agent_log(target, machine=machine)
    if not log.get("ok"):
        return log
    log["questions"] = []
    try:
        start = _visible(machine, target)
    except ValueError:
        return log
    if start:
        first = start[0]
        if first["total"] == 1:
            log["questions"] = [first]
        else:
            try:
                for step in range(1, first["total"] + 1):
                    page = _goto(machine, target, step)[0]
                    if page["total"] != first["total"]:
                        raise ValueError("Question count changed. Reload the log.")
                    log["questions"].append(page)
                _goto(machine, target, first["step"])
            except ValueError as exc:
                log.update(ok=False, questions=[], error=str(exc))
    return log


def _route(machine, target):
    if machine != "cloud":
        return machine or "local", target
    from orchestrator import cloud_control, fleet
    provider, key = cloud_control.split_target(target)
    if provider == "kiro":
        name = fleet.cloud_agent_name(provider, key)
        if not fleet._live_named_agent(name):
            name = fleet.open_cloud_session(provider, key)["agent_name"]
        return "local", name
    return machine, target


def _read(machine, target):
    if machine == "cloud":
        from orchestrator import web_questions
        return web_questions.read(target)
    return _terminal(machine, target)


def inspect(target, machine="local"):
    try:
        with _lock(machine, target):
            result = _read(*_route(machine, target))
            if result.get("questions"):
                result["revision"] = revision(machine, target, result["questions"])
            return result
    except Exception as exc:
        return {"ok": False, "error": str(exc)}


def validate(questions, answers):
    if not questions or not isinstance(answers, list) or len(answers) != len(questions):
        raise ValueError("Answer every question before submitting")
    for question, answer in zip(questions, answers):
        if question.get("manual"):
            raise ValueError("This question requires the original interface")
        if question.get("free") and isinstance(answer, str) and answer.strip():
            continue
        values = answer if question.get("multiple") else [answer]
        if not isinstance(values, list) or not values or any(
                type(i) is not int or not 0 <= i < len(question["options"]) for i in values):
            raise ValueError("Select an available option for each question")


def answer(target, machine, token, answers):
    submitted = 0
    try:
        with _lock(machine, target):
            host, ref = _route(machine, target)
            current = _read(host, ref)
            questions = current.get("questions") or []
            if not current.get("ok") or not questions or token != revision(machine, target, questions):
                raise ValueError(current.get("error") or "Questions changed. Reload before answering.")
            validate(questions, answers)
            if host == "cloud":
                from orchestrator import web_questions
                return web_questions.read(ref, questions, answers)
            for question, choice in zip(questions, answers):
                live, cursor = _goto(host, ref, question["step"])
                if live != question:
                    raise ValueError("Question changed. Reload before continuing.")
                for _ in range(abs(choice - cursor)):
                    _key(host, ref, "down" if choice > cursor else "up")
                    screen = _visible(host, ref)
                    if not screen or screen[0] != question:
                        raise ValueError("Menu changed before submission. Reload the log.")
                if _visible(host, ref) != (question, choice):
                    raise ValueError("Could not verify the selected answer")
                _key(host, ref, "enter")
                submitted += 1
            return {"ok": True, "submitted": len(questions)}
    except Exception as exc:
        return {"ok": False, "error": str(exc), "submitted": submitted}


# ------------------------------------------------------------- auto-approve command prompts

def pref_key(machine, target):
    return f"{machine or 'local'}:{target}"


def _load_prefs():
    data = read_json(PREFS_FILE)
    if not isinstance(data, dict):
        return {"schema": PREFS_SCHEMA, "auto_approve": {}}
    auto = data.get("auto_approve")
    if not isinstance(auto, dict):
        auto = {}
    return {"schema": PREFS_SCHEMA, "auto_approve": {str(k): bool(v) for k, v in auto.items()}}


def list_auto_approve():
    with _PREFS_LOCK:
        return dict(_load_prefs()["auto_approve"])


def is_auto_approve(target, machine="local"):
    return bool(list_auto_approve().get(pref_key(machine, target), False))


def set_auto_approve(target, machine, enabled):
    key = pref_key(machine, target)
    with _PREFS_LOCK:
        data = _load_prefs()
        if enabled:
            data["auto_approve"][key] = True
        else:
            data["auto_approve"].pop(key, None)
        write_json(PREFS_FILE, data)
    return {"ok": True, "machine": machine or "local", "target": target, "key": key, "enabled": bool(enabled)}


def is_run_command_prompt(question):
    """True only for a single, non-manual, non-secret confirmation asking to run a command."""
    if not isinstance(question, dict):
        return False
    if question.get("manual") or question.get("multiple"):
        return False
    if int(question.get("total") or 1) != 1:
        return False
    options = question.get("options") or []
    prompt = question.get("prompt") or ""
    if not options or _SECRET.search(prompt):
        return False
    return bool(_RUN_CMD_PROMPT.search(prompt))


def yes_option_index(question):
    """Return the index of a plain single-run Yes/Allow/Approve/Run option, or None."""
    options = question.get("options") or []
    for idx, raw in enumerate(options):
        label = (raw or "").strip()
        if not label or _REJECT_OPTION.search(label):
            continue
        if _YES_OPTION.match(label):
            return idx
    return None


def auto_approve_once(target, machine="local"):
    """Inspect one agent and click Yes only if it is asking to run a command."""
    res = inspect(target, machine)
    if not res.get("ok"):
        return {"ok": False, "approved": 0, "machine": machine or "local", "target": target,
                "error": res.get("error") or "Unable to inspect agent"}
    questions = res.get("questions") or []
    if len(questions) != 1:
        return {"ok": True, "approved": 0, "machine": machine or "local", "target": target,
                "reason": "no single question open"}
    q = questions[0]
    if not is_run_command_prompt(q):
        return {"ok": True, "approved": 0, "machine": machine or "local", "target": target,
                "reason": "question is not a run-command confirmation"}
    idx = yes_option_index(q)
    if idx is None:
        return {"ok": True, "approved": 0, "machine": machine or "local", "target": target,
                "reason": "no single-run Yes option found"}
    ans = answer(target, machine, res.get("revision"), [idx])
    return {
        "ok": bool(ans.get("ok")),
        "approved": 1 if ans.get("ok") else 0,
        "machine": machine or "local",
        "target": target,
        "option": q["options"][idx],
        "prompt": q.get("prompt", ""),
        **({"error": ans.get("error")} if not ans.get("ok") else {}),
    }


def tick_auto_approve():
    """Check every agent with auto-approve enabled. Cloud targets are rate-limited."""
    enabled = [k for k, v in list_auto_approve().items() if v]
    if not enabled:
        return []
    now = time.monotonic()
    results = []
    for key in enabled:
        machine, sep, target = key.partition(":")
        if not sep or not target:
            continue
        if machine == "cloud":
            last = _LAST_CLOUD_CHECK.get(key, 0.0)
            if now - last < _CLOUD_CHECK_INTERVAL:
                continue
            _LAST_CLOUD_CHECK[key] = now
        try:
            results.append(auto_approve_once(target, machine))
        except Exception as exc:
            results.append({"ok": False, "approved": 0, "machine": machine, "target": target, "error": str(exc)})
    return results
