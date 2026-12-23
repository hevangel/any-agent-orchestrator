"""Cloud actions address a provider and immutable session ID, never a display title."""

import json
import re

from orchestrator import cloud_limits, machines, web
from orchestrator.state import STATE_DIR, read_json


def rows(snapshot=None):
    if snapshot is None:
        snapshot = read_json(STATE_DIR / "cloud.json") or {}
    return [{"machine": "cloud", "agent": p["provider"], "name": f"{p['provider']}:{t['id']}",
             "session": t.get("title") or t["id"], "url": t.get("url"), "cwd": t.get("repo"),
             "title": "", "status": t["state"], "limit_reset": t.get("limit_reset")}
            for p in snapshot.get("providers") or [] for t in p.get("tasks") or [] if t.get("id")]


def split_target(target):
    provider, _, key = target.partition(":")
    pattern = r"session_[A-Za-z0-9]+" if provider == "claude" else r"[a-fA-F0-9]{8}(?:-[a-fA-F0-9]{4}){3}-[a-fA-F0-9]{12}"
    if provider not in machines.CLOUD_PROVIDERS or not re.fullmatch(pattern, key):
        raise ValueError("Expected provider:session-id for an existing cloud session")
    return provider, key


def require(result):
    if not result.get("ok"):
        raise RuntimeError(result.get("error") or result.get("reason") or "Cloud action failed")
    return result


def launch(provider, prompt, repo=None):
    from orchestrator import web_antigravity, web_codex

    if repo:
        raise ValueError("Codex uses its default cloud environment and Antigravity uses No Project")
    if provider == "codex":
        result = require(web_codex.session("new", prompt=prompt, workIn="Cloud", wait=False))
    elif provider == "antigravity":
        result = require(web_antigravity.ask(prompt, submit_only=True))
    else:
        raise ValueError("Unknown cloud provider")
    return {"ok": True, "agent_name": result.get("id") or result.get("url") or provider,
            "machine": "cloud", "agent": provider, "cwd": None, "url": result.get("url")}


_PAGE = r"""async page => {
  const {url, op, provider} = __CONFIG__;
  const tab = await (__QUIET_TAB__)(page);
  try {
    await tab.goto(url, {waitUntil:"domcontentloaded", timeout:25000});
    const stop = tab.locator('button[aria-label="Stop"], button[aria-label="Stop generating"], button[data-testid="stop-button"]').filter({visible:true});
    const messages = tab.locator(provider === "antigravity" ? '[data-testid="agent-response"], [data-testid="user-message-content"]' : 'main');
    await (op === 'stop' ? stop : messages).first().waitFor({timeout:10000}).catch(()=>{});
    await tab.waitForTimeout(1000);
    if (tab.url().split(/[?#]/)[0] !== url) return {ok:false,error:"Session URL changed"};
    if (op === 'idle') {
      if (await stop.count()) return {ok:true,state:"running"};
      const ready = provider === "claude"
        ? '[data-testid="code-working-line"][data-turn-working="false"], button[aria-label="Send"]'
        : provider === "antigravity" ? '[data-testid="send-button"]' : '[data-testid="send-button"],button[aria-label="Send"]';
      return {ok:true,state:await tab.locator(ready).first().isVisible() ? "idle" : "unknown"};
    }
    if (op === 'stop') {
      if (await stop.count() !== 1) return {ok:false,error:"No unique Stop control on this session"};
      await stop.click({timeout:3000});
      return {ok:true};
    }
    const text = (await messages.allInnerTexts()).join('\n').trim();
    return text ? {ok:true,text:text.slice(-30000)} : {ok:false,error:"No session log available"};
  } finally { await tab.close(); }
}"""


def page_action(provider, key, op):
    target, prefix = cloud_limits._SITES[provider]
    ok, _, error = web.open_target(target)
    if not ok:
        raise RuntimeError(error)
    try:
        cfg = {"url": prefix + key, "op": op, "provider": provider}
        return require(web.run_script(target, web.quiet_tab(_PAGE.replace("__CONFIG__", json.dumps(cfg))), timeout_s=55))
    finally:
        web.release(target)


def idle_state(target):
    try:
        provider, key = split_target(target)
        if provider != "kiro":
            return page_action(provider, key, "idle")["state"]
    except Exception:
        pass
    return "unknown"


def action(target, op, text=None):
    from orchestrator import fleet, web_antigravity, web_code, web_codex

    try:
        provider, key = split_target(target)
        if op == "kill" or provider == "kiro":
            name = fleet.cloud_agent_name(provider, key)
            attached = fleet._live_named_agent(name)
            if op == "kill":
                if not attached:
                    raise ValueError("No attached herdr client. Hosted sessions cannot be force-killed.")
                return fleet.stop_agent(name, machine="local", kill=True)
            if not attached:
                if op != "send":
                    raise ValueError("Open this Kiro session in herdr first")
                name = fleet.open_cloud_session(provider, key)["agent_name"]
            if op == "send":
                return fleet.send_agent_input(name, text, machine="local")
            if op == "read":
                return fleet.read_agent_log(name, machine="local")
            return fleet.stop_agent(name, machine="local")
        if op in ("stop", "read"):
            return page_action(provider, key, op)
        if op != "send" or not text or not text.strip():
            raise ValueError("A non-empty cloud prompt is required")
        if provider == "claude":
            result = web_code.session("send", key, prompt=text, wait=False)
        elif provider == "codex":
            result = web_codex.session("send", thread=key, prompt=text, wait=False)
        else:
            result = web_antigravity.ask(text, chat="c/" + key, submit_only=True)
        require(result)
        return {"ok": True}
    except Exception as exc:
        return {"ok": False, "error": str(exc)}
