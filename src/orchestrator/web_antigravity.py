"""Send text to Google Antigravity Remote Agents through its web workspace."""

import json
import re
import time

from orchestrator import web

TARGET = "antigravity"
CONVERSATION = re.compile(r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", re.I)
SUBMIT = r"""async page => {
  const cfg = __CFG__;
  const input = page.getByRole('combobox', {name: 'Message input', exact: true});
  const location = page.getByTestId('location-selector-trigger');
  const project = page.getByTestId('project-selector-trigger');
  const permissions = page.getByTestId('permissions-selector-trigger');
  const aria = async loc => await loc.getAttribute('aria-label', {timeout: 5000});
  const fail = reason => ({ok: false, url: page.url(), reason});
  const cloudConversation = /^https:\/\/antigravity\.google\.com\/remote\/(?:c\/)?[0-9a-f-]{36}\/?(?:[?#].*)?$/i;
  await page.goto(cfg.url, {waitUntil: 'domcontentloaded', timeout: 30000});
  if (!await input.waitFor({state: 'visible', timeout: 12000}).then(() => true, () => false))
    return fail('Antigravity composer unavailable. Check aao web status antigravity.');
  if (cfg.chat) {
    if (!cloudConversation.test(page.url()) || !page.url().split(/[?#]/)[0].replace(/\/$/, '').endsWith('/' + cfg.chat))
      return fail('the requested remote conversation did not open');
  } else {
    if (await aria(location) !== 'Where the agent runs, current: Remote') {
      await location.click({timeout: 5000});
      await page.getByTestId('location-cloud').click({timeout: 5000});
    }
    if (await aria(project) !== 'Select project, current: No Project') {
      await project.click({timeout: 5000});
      await page.getByTestId('project-selector-no-project').click({timeout: 5000});
    }
  }
  const reviewLabel = 'Agent permissions preset selector, current: Request Review';
  if (await aria(permissions) !== reviewLabel) {
    await permissions.click({timeout: 5000});
    await page.getByTestId('permissions-preset-option-default').click({timeout: 5000});
  }
  if (await aria(permissions) !== reviewLabel)
    return fail('could not verify the Request Review permissions preset');
  if (cfg.chat ? !cloudConversation.test(page.url()) :
      await aria(location) !== 'Where the agent runs, current: Remote' ||
      await aria(project) !== 'Select project, current: No Project')
    return fail('could not verify the requested cloud environment');
  const replies = page.getByTestId('agent-response');
  const lastHeading = (await replies.last().locator(':scope > h6').allTextContents())[0]?.trim();
  if (lastHeading === 'Agent working' || await page.getByTestId('stop-button').isVisible())
    return fail('the conversation is still running');
  const repliesBefore = await replies.count();
  await input.fill(cfg.prompt, {timeout: 5000});
  await page.getByTestId('send-button').click({timeout: 5000});
  if (!cfg.chat && !await page.waitForURL(cloudConversation, {timeout: 15000}).then(() => true, () => false))
    return fail('a conversation URL did not appear after sending. Check Antigravity before retrying.');
  return {ok: true, url: page.url(), repliesBefore};
}"""

POLL = r"""async page => {
  const cfg = __CFG__;
  const url = page.url();
  const match = /^https:\/\/antigravity\.google\.com\/remote\/(?:c\/)?([0-9a-f-]{36})\/?(?:[?#].*)?$/i.exec(url);
  if (!match || (cfg.chat && match[1] !== cfg.chat))
    return {ok: false, url, reason: 'the browser tab left the requested conversation'};
  // A new run can receive a different conversation ID after the optimistic route appears.
  // Confirm the submitted message in the current transcript before reading its reply.
  const messages = page.getByTestId('user-message-content');
  const lastMessage = (await messages.allInnerTexts()).at(-1);
  if (lastMessage?.trim() !== cfg.prompt.trim()) return {ok: true, url, busy: true, reply: ''};
  const replies = page.getByTestId('agent-response');
  const newReply = await replies.count() > cfg.repliesBefore;
  const last = replies.last();
  const heading = newReply ? (await last.locator(':scope > h6').allTextContents())[0]?.trim() : null;
  const busy = heading === 'Agent working' || await page.getByTestId('stop-button').isVisible();
  const reply = heading === 'Agent said' ? await last.innerText() : '';
  return {ok: true, url, busy, reply: reply.replace(/^Agent said\s*/, '').trim()};
}"""


def _conversation_url(chat):
    base = web.TARGETS[TARGET]["url"]
    if chat is None:
        return f"{base}?project=outside-of-project"
    reference = chat.strip().split("#", 1)[0].split("?", 1)[0].rstrip("/")
    path = reference.removeprefix(f"{base}/")
    chat_id = path.removeprefix("c/")
    if not CONVERSATION.fullmatch(chat_id):
        raise ValueError("--chat requires an Antigravity cloud conversation URL or UUID")
    prefix = "c/" if path.startswith("c/") else ""
    return f"{base}/{prefix}{chat_id.lower()}"


def sessions(settings=None):
    """Read visible Remote Agents conversations without opening or submitting a chat."""
    return web.background_script(TARGET, r"""async page => {
      await page.goto("https://antigravity.google.com/remote", {waitUntil: "domcontentloaded"});
      const rows = page.getByTestId("conversation-row-sidebar");
      await rows.first().waitFor({timeout: 15000}).catch(() => {});
      if (!await rows.count()) return {ok:false, error:"No Antigravity conversation rows visible"};
      return {ok:true, rows:await page.evaluate(() => {
        const items = [];
        let repo = null;
        const statusOf = row => {
          const st = row.querySelector('.agy-row-status');
          if (!st) return 'unknown';
          if (st.querySelector('[data-testid="status-loading-spinner"]')) return 'running';
          const dot = st.querySelector('[data-testid="status-unread-dot"]');
          if (dot) {
            const tone = (dot.dataset.tone || '').toLowerCase();
            const label = (dot.getAttribute('aria-label') || st.getAttribute('aria-label') || '').toLowerCase();
            if (/warn|error|alert/.test(tone) || /input|attention|approval|blocked|permission|wait/.test(label))
              return 'awaiting input';
            return 'unread response';
          }
          const txt = (st.innerText || '').trim();
          if (/^(?:now|\d+[smhdwy])$/i.test(txt) || st.querySelector('[data-testid="conversation-cloud-icon"]'))
            return 'idle';
          return 'unknown';
        };
        for (const row of document.querySelectorAll('[data-testid="section-header"], [data-testid="project-header-label"], [data-testid="conversation-row-sidebar"]')) {
          if (row.dataset.testid === 'section-header') repo = null;
          else if (row.dataset.testid === 'project-header-label') repo = row.innerText.split('\n')[0].trim();
          else items.push({id:row.dataset.cascadeId, title:row.querySelector("a")?.getAttribute("aria-label"), repo, state:statusOf(row)});
        }
        return items;
      })};
    }""", timeout_s=60, settings=settings)


def ask(prompt, *, expect=None, timeout_s=120, settings=None, screenshot_path=None, chat=None, submit_only=False):
    if not prompt.strip():
        raise ValueError("Antigravity Web requires a non-empty --prompt")
    if timeout_s <= 0:
        raise ValueError("--timeout must be positive")
    url = _conversation_url(chat)
    try:
        expected = re.compile(expect) if expect else None
    except re.error as exc:
        raise ValueError(f"invalid --expect regex: {exc}") from exc
    ok, _, error = web.open_target(TARGET, settings=settings)
    if not ok:
        return {"target": TARGET, "ok": False, "error": error}
    try:
        cfg = {"url": url, "chat": url.rsplit("/", 1)[-1] if chat is not None else None, "prompt": prompt}
        submitted = web.run_script(TARGET, SUBMIT.replace("__CFG__", json.dumps(cfg)), timeout_s=100)
        if not submitted.get("ok"):
            return {"target": TARGET, "ok": False, **submitted}
        if submit_only:
            return submitted
        url = submitted["url"]
        chat_id = url.split("#", 1)[0].split("?", 1)[0].rstrip("/").rsplit("/", 1)[-1]
        cfg = {"chat": chat_id if chat is not None else None, "prompt": prompt,
               "repliesBefore": submitted["repliesBefore"]}
        script = POLL.replace("__CFG__", json.dumps(cfg))
        deadline = time.monotonic() + timeout_s
        previous = ""
        reply = ""
        while time.monotonic() < deadline:
            state = web.run_script(TARGET, script, timeout_s=20, focus=False)
            if not state.get("ok"):
                return {"target": TARGET, "ok": False, **state}
            url = state["url"]
            reply = state["reply"]
            if reply and reply == previous and not state["busy"]:
                matched = not expected or bool(expected.search(reply))
                result = {"target": TARGET, "ok": matched, "url": url, "reply": reply}
                if not matched:
                    result["reason"] = "reply did not match --expect"
                return result
            previous = "" if state["busy"] else reply
            time.sleep(min(2, max(0, deadline - time.monotonic())))
        return {"target": TARGET, "ok": False, "url": url, "reply": reply,
                "reason": "timed out waiting for the reply. The cloud run may still be active."}
    finally:
        if screenshot_path:
            web.screenshot(TARGET, screenshot_path)
        web.release(TARGET, settings=settings)
