"""Recognize explicit cloud session limits without reading arbitrary transcript text."""

import json
import re

_LIMIT = re.compile(
    r"\b(?:(5[- ]hour|weekly|daily|monthly|session|usage|rate|credit|spending|token|request|model)"
    r"(?: usage)? limit (?:reached|exceeded)|rate limited|too many requests|"
    r"(?:insufficient|exhausted) (?:credits|quota)|(?:usage )?quota (?:reached|exceeded|exhausted)|"
    r"(?:hit|reached|exceeded) (?:your |the )?(?:[a-z0-9-]+ ){0,3}(?:limit|quota)|out of credits)\b", re.I)
_RESET = re.compile(r"\b(?:resets?(?: at| on| in)?|try again (?:at|in|after))[: ]+([^\n·;]{1,70})", re.I)


def apply_limit(task, source):
    """Keep reset text separate so counts group by limit, independent of reset time."""
    fields = [source]
    for key in ("status", "error", "lastError"):
        if isinstance(source.get(key), dict):
            fields.append(source[key])
    for field in fields:
        for key in ("status", "state", "error", "lastError", "errorMessage", "message", "code", "type", "reason"):
            text = field.get(key)
            if not isinstance(text, str):
                continue
            match = _LIMIT.search(text.replace("_", " "))
            if not match:
                continue
            task["state"] = match.group().lower()
            reset = _RESET.search(text)
            value = next((f[k] for f in (field, source) for k in ("resetAt", "reset_at", "resetsAt")
                          if f.get(k)), None)
            if "your limit has reset" in text.lower():
                task["limit_reset"] = "Limit reset" + (" - retry available" if "try again" in text.lower() else "")
            elif value or reset:
                task["limit_reset"] = ("Resets " + str(value)) if value else reset.group().strip()
            return


# Only provider error/status elements. Never treat a user prompt or assistant reply as a banner.
_SCAN = r"""async page => {
  const {urls, claude} = __CONFIG__;
  const result = {}, repos = {};
  const tab = await (__QUIET_TAB__)(page);
  try {
    for (const [id, url] of urls) {
      try {
        await tab.goto(url, {waitUntil:'domcontentloaded', timeout:12000});
        const selector = claude ? 'main [class~="group/settled-error"], main .epitaxy-card-outline-layer, main [role=alert]' :
          '[role=alert], [data-testid*="error-message"], [data-testid*="quota-limit"], [data-testid*="usage-limit"]';
        const errors = tab.locator(selector).filter({visible:true})
          .filter({hasText:/limit|quota|credits|too many requests/i});
        if (claude) {
          const grip = tab.locator('[data-rail-grip][aria-label="Reorder Environment"]').first();
          await grip.waitFor({state:"attached",timeout:6000}).catch(()=>{});
          if (await grip.count() && tab.url().split(/[?#]/)[0] === url) {
            repos[id] = await grip.evaluate(g => {
              let env = g;
              while (env.parentElement && env.parentElement.querySelectorAll('[data-rail-grip]').length === 1) env = env.parentElement;
              const branch = env.querySelector('button[aria-haspopup=menu][aria-label]')?.ariaLabel;
              return [...new Set([...env.querySelectorAll("span")].filter(e => !e.childElementCount && !e.closest('[hidden],[aria-hidden=true]'))
                .map(e=>e.textContent.trim()).filter(s=>/^[\w.-]+\/[\w.-]+$/.test(s) && !s.startsWith("claude/") && !branch?.startsWith(s)))].join(", ");
            });
          }
          if (!__FAILED__.includes(id)) continue;
        }
        await errors.first().waitFor({timeout:4500}).catch(() => {});
        const here = tab.url().split(/[?#]/)[0];
        if (here !== url) continue;
        result[id] = await errors.evaluateAll(nodes => {
          const last = nodes.filter(n => !n.closest('[data-message-author-role], [data-testid="user-message-content"], [data-testid="agent-response"]')).at(-1);
          if (!last) return '';
          const row = last.closest('[class~="group/message-row"]');
          if (row && row !== [...document.querySelectorAll('main [class~="group/message-row"]')].filter(n => n.innerText.trim()).at(-1)) return '';
          return last.innerText.slice(0, 500);
        });
      } catch {} // Keep the provider state when one page is unavailable.
    }
    return {ok:true, errors:result, repos};
  } finally { await tab.close(); }
}"""

_SITES = {
    "claude": ("claude-code-web", "https://claude.ai/code/"),
    "codex": ("codex-cloud", "https://chatgpt.com/local/"),
    "antigravity": ("antigravity", "https://antigravity.google.com/remote/c/"),
}


def inspect_sessions(provider, tasks):
    """Best-effort detail pass on manual refresh only, using canonical provider URLs."""
    from orchestrator import web

    target, prefix = _SITES[provider]
    candidates = [t for t in tasks if (provider == "claude" or t["state"] in {"idle", "unknown", "failed", "error"})
                  and re.fullmatch(r"[A-Za-z0-9_-]+", t.get("id") or "")]
    failed = [t["id"] for t in candidates if t["state"] in {"something went wrong", "failed", "error"}]
    if not candidates:
        return
    config = {"urls": [(t["id"], prefix + t["id"]) for t in candidates], "claude": provider == "claude"}
    script = web.quiet_tab(_SCAN.replace("__CONFIG__", json.dumps(config)).replace("__FAILED__", json.dumps(failed)))
    ok, _, _ = web.open_target(target)
    if not ok:
        return
    try:
        result = web.run_script(target, script, timeout_s=30 + 18 * len(candidates))
        for task in candidates:
            repo = (result.get("repos") or {}).get(task["id"])
            if repo:
                task["repo"] = repo
            if provider != "claude" or task["id"] in failed:
                apply_limit(task, {"error": (result.get("errors") or {}).get(task["id"])})
    finally:
        web.release(target)
