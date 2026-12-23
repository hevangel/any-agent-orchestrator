"""Drive AI chat web apps with playwright-cli, one persistent browser profile per site.

    uv run aao web login grok          # opens a visible browser; you log in; the profile is saved
    uv run aao web login --all
    uv run aao web status              # which saved profiles are still logged in
    uv run aao web ask chatgpt --prompt "..." [--expect REGEX] [--chat <id|url|title>]
    (chat list, pins and groups: web_chats.py, `aao chats`)

Profiles live in AAO_WEB_PROFILE_DIR (default ~/.aao/browser-profiles/<target>), outside the
repository: they hold session cookies. Logins are always done by a human in the visible window;
this module never types credentials.
"""

from contextlib import contextmanager
from contextvars import ContextVar
import ctypes
import json
import os
import re
import tempfile
import threading
import time
from pathlib import Path
from uuid import uuid4

from orchestrator.config import Settings
from orchestrator.machines import _run

# chatgpt.com shows ChatGPT or Codex in one page and remembers the last one shown, across "/" and even
# /c/<id> chat URLs (the chat opens, the sidebar stays Codex). Since 2026-11-30 an app rail
# (nav[data-app-navigation-rail]) replaced the "Switch mode, current mode: …" menu: its Home button is
# selected (data-selected, aria-current="page") in ChatGPT, and clicking it returns there from Codex (to
# "/"). For about 3 s after a load Home shows as selected even in Codex, so its state is read once it
# has held for 4 s. A new chat has a Chat | Work composer toggle, also remembered; Work is an agent, so prompts pick
# Chat. The older menu is still handled when the page shows it. Used by web.py, web_chats_chatgpt.py
# and web_chatgpt_image.py (Codex itself: web_codex.py).
CHATGPT_MODE = {
    "home": "[data-app-navigation-rail] button[data-sidebar-destination='builtin:home']",
    "button": "button[aria-label^='Switch mode, current mode: ']", "prefix": "Switch mode, current mode: ",
    "want": "ChatGPT",
    "composerMode": "[role=group][aria-label='Composer mode']", "composerWant": "Chat",
}
# `chatgptMode(page, m, composer)` -> null once ChatGPT is shown (and, with `composer` on a new chat,
# its Chat toggle), else the reason it is not; null too when neither control is there (logged out:
# the caller's own login check reports that). Clicking Home leaves the page on "/".
CHATGPT_MODE_JS = r"""
const chatgptMode = async (page, m, composer) => {
  const wait = ms => page.waitForTimeout(ms);
  const home = page.locator(m.home).first();
  const menu = page.locator(m.button).filter({ visible: true }).first();
  for (let k = 0; k < 20 && !await home.count() && !await menu.count(); k++) await wait(500);
  if (await home.count()) {
    const shown = () => home.evaluate(e => e.hasAttribute('data-selected') || e.getAttribute('aria-current') === 'page').catch(() => false);
    // right after a load the rail shows Home selected for ~3 s, then the remembered mode: trust the
    // state only once it has held for 4 s
    let last = await shown(), since = Date.now();
    for (const end = Date.now() + 20000; Date.now() < end && Date.now() - since < 4000;) {
      await wait(300);
      const now = await shown();
      if (now !== last) { last = now; since = Date.now(); }
    }
    for (let tries = 0; tries < 3 && !await shown(); tries++) {
      await home.click({ timeout: 5000 }).catch(() => {});
      for (let k = 0; k < 20 && !await shown(); k++) await wait(300);
      await wait(1000);
    }
    if (!await shown()) return 'could not switch to ' + m.want + ' (the Home button of the app rail stays unselected)';
  } else if (await menu.count()) {
    // older page: "Switch mode, current mode: X" opens a Radix menu; an item's first text line is the
    // mode name ("ChatGPT\nCreate, learn, and explore"), so items are matched on innerText
    const now = async () => ((await menu.getAttribute('aria-label').catch(() => '')) || '').slice(m.prefix.length);
    for (let tries = 0; tries < 3 && await menu.count() && await now() !== m.want; tries++) {
      for (let i = 0; i < 3 && await page.locator('[role=menu]').count(); i++) {
        await page.locator('[role=menu]').last().focus().catch(() => {}); await page.keyboard.press('Escape'); await wait(200);
      }
      await menu.focus(); await page.keyboard.press('Enter');
      const items = page.locator('[role=menu] [role=menuitem]');
      if (!await items.first().waitFor({ timeout: 4000 }).then(() => true, () => false)) continue;
      const i = (await items.evaluateAll(es => es.map(e => (e.innerText || '').trim().split('\n')[0]))).indexOf(m.want);
      if (i >= 0) await items.nth(i).click({ timeout: 5000 }).catch(() => {});
      for (let k = 0; k < 20 && await now() !== m.want; k++) await wait(300);
      await wait(1000);
    }
    if (await menu.count() && await now() !== m.want) return 'could not switch to ' + m.want + ' mode';
  }
  const path = page.url().replace(/^https?:\/\/[^/]+/, '').split(/[?#]/)[0];
  if (composer && /^\/?$/.test(path)) {  // the toggle is only on a new chat
    const group = page.locator(m.composerMode).filter({ visible: true }).first();
    for (let k = 0; k < 10 && !await group.count(); k++) await wait(300);
    if (await group.count()) {
      const btn = group.locator('button').filter({ hasText: new RegExp('^\s*' + m.composerWant + '\s*$') }).first();
      if (!await btn.count()) return 'no "' + m.composerWant + '" in the composer mode toggle';
      const on = () => btn.getAttribute('aria-pressed').then(v => v === 'true', () => false);
      for (let tries = 0; tries < 3 && !await on(); tries++) {
        await btn.click({ timeout: 5000 }).catch(() => {});
        for (let k = 0; k < 10 && !await on(); k++) await wait(300);
      }
      if (!await on()) return 'could not select ' + m.composerWant + ' in the composer mode toggle';
    }
  }
  return null;
};
"""

# composer: selector hints in priority order (spec/web_interfaces.md); chat: whether a prompt
# test is meaningful (remote Codex / Claude Code create cloud tasks, so they are only login-checked).
TARGETS = {
    # Studied 2026-11-11: the composer is a contenteditable labelled "Ask ChatGPT"; Enter sends and the
    # URL becomes /c/<id>. Each turn sits in [data-talvt-turn-state] ("complete" once done); the reply
    # is the last [data-markdown-text-style=assistant-message].
    "chatgpt": {"url": "https://chatgpt.com/",
                "composer": ["[contenteditable='true'][aria-label='Ask ChatGPT']", "#prompt-textarea",
                             "div[contenteditable='true']"],
                "user": "[data-user-message-bubble='true']",
                "assistant": "[data-markdown-text-style='assistant-message']",
                "busy": ["[data-talvt-turn-state]:not([data-talvt-turn-state='complete'])",
                         "button[aria-label^='Stop']", "[data-testid='stop-button']"],
                "mode": CHATGPT_MODE,
                "chat": True},
    # Studied 2026-11: Enter sends and the URL becomes /chat/<id>; the reply is the last
    # assistant-message, data-is-streaming="true" (plus a "Stop response" button) while it is written.
    "claude": {"url": "https://claude.ai/new",
               "composer": ["[role='textbox'][aria-label='Write your prompt to Claude']",
                            "div.ProseMirror[contenteditable='true']"],
               "send": "button[aria-label='Send message']",
               "user": "[data-testid='user-message']",
               "assistant": "[data-testid='assistant-message']",
               "busy": ["[data-testid='assistant-message'][data-is-streaming='true']",
                        "button[aria-label='Stop response']"],
               "strip": [".sr-only", "[data-testid='message-actions']"],
               "chat": True},
    # Studied 2026-11-12: composer rich-textarea; Enter sends; URL /app/<16 hex>. Reply: the last
    # model-response's message-content .markdown (aria-busy="true" while it is written). Chat | Task is
    # a segmented control; a Task shows its state in remy-goal-status-footer ("Complete").
    # Attachments: the "Upload and tools" menu creates hidden <input type=file multiple> (documents,
    # code, .zip); "More uploads" > "Import code" takes a GitHub repository or branch URL.
    "gemini": {"url": "https://gemini.google.com/app",
               "composer": ["rich-textarea [contenteditable='true'][role='textbox']", "rich-textarea div[role='textbox']",
                            "div[contenteditable='true'][role='textbox']"],
               "send": "button[aria-label='Send message']",
               "user": "user-query",
               "assistant": "model-response message-content .markdown",
               "busy": ["button[aria-label='Stop response']", "model-response message-content [aria-busy='true']"],
               "strip": ["sources-carousel-inline", "source-inline-chip"],  # file/source references
               "status": "remy-goal-status-footer",
               # a blocked Task asks in a card that replaces the composer; the reply stays empty
               "card": "remy-elicitation-card",
               "segment": {"item": "gem-segmented-button", "selectedClass": "gem-segmented-button-selected"},
               "modes": ["chat", "task"],
               # human pace (ms ranges): Google answers bursts of scripted actions with a CAPTCHA
               "pace": {"pause": [700, 1600], "key": [45, 140], "hold": [60, 160], "pasteOver": 400},
               "attach": {"menu": "button[aria-label='Upload and tools']", "inputAccepts": ".py",
                          "chip": "gem-attachment", "chipBusy": "[role=progressbar], mat-progress-spinner, mat-progress-bar",
                          "moreUploads": "More uploads", "importCode": "Import code", "repoDialog": "mat-dialog-container",
                          "repoInput": "input[aria-label='GitHub repository or branch URL']", "repoImport": "Import", "repoParsed": "Repository:",
                          "repoNotConnected": "Connect to GitHub"},
               "chat": True},
    # Studied 2026-11-12: composer contenteditable "Message Grok"; Enter sends; URL /c/<id> (or
    # /project/<id>?chat=<id> inside a project). Reply: last [data-testid=assistant-message].
    "grok": {"url": "https://grok.com/",
             "composer": ["[contenteditable='true'][aria-label='Message Grok']", "textarea[placeholder*='Ask']",
                          "div[contenteditable='true']"],
             "send": "[data-testid='chat-submit']",
             "user": "[data-testid='user-message']",
             "assistant": "[data-testid='assistant-message']",
             "busy": ["button[aria-label^='Stop']"],
             "chat": True},
    # Google Flow (video/image studio, aao flow / web_flow.py): same Google account, so it shares the
    # gemini profile and browser session. Not a chat: only the login check (home has the "Projects" tab
    # or "New project").
    "flow": {"url": "https://flow.google.com/", "profile": "gemini",
             "composer": ["button[role='tab']:has-text('Projects')", "button:has-text('New project')",
                          "button[aria-label='Add media menu']", "button:has-text('Add ingredients')"],  # home, or a project page left open
             "settle": 12000,  # the home page loads slowly
             "chat": False},
    # Gemini Notebook Studio (web_gemini_notebook.py, `aao web comic gemini-notebook`): same Google account as
    # gemini.google.com; comics and other Studio outputs live on notebook.google.com.
    "gemini-notebook": {"url": "https://notebook.google.com/",
                        "profile": "gemini",
                        "composer": ["button:has-text('Create notebook')", "button:has-text('Comics')"],
                        "pace": {"pause": [700, 1600], "key": [45, 140], "hold": [60, 160], "pasteOver": 400},
                        "chat": False},
    "flow-music": {"url": "https://www.flowmusic.app/",
                   "composer": ["[aria-label='Chat message']"], "chat": False},
    "dreamina": {"url": "https://dreamina.capcut.com/ai-tool/home",
                 "composer": ["[role='textbox'][aria-label='Prompt']", "textarea", "div[contenteditable='true']"],
                 "loggedOut": "button:has-text('Sign in to start creating'), [role='button']:has-text('Sign in')",
                 "chat": False},
    "muse": {"url": "https://muse.ai/",
             "composer": ["textarea[placeholder='Message']", "textarea", "div[contenteditable='true']"],
             "send": "button[aria-label='Send']",
             "user": ".hatch-chat-groupable-bubble:not(:has([data-hatch-assistant-message-body]))",
             "assistant": "[data-hatch-assistant-message-body]",
             "busy": ["button[aria-label^='Stop' i]"],
             "attach": {"input": "input[type=file][multiple]", "chip": "button[aria-label='Remove attachment']"},
             "chat": True},
    "zai": {"url": "https://chat.z.ai/", "composer": ["textarea", "div[contenteditable='true']"], "chat": True},
    # The site opens a paired computer's task list. Existing tasks are selected in the UI.
    "autoclaw": {"url": "https://autoclaw-remote-web.z.ai/", "chat": False},
    "antigravity": {"url": "https://antigravity.google.com/remote", "profile": "gemini",
                    "composer": ["[role='combobox'][aria-label='Message input'][contenteditable='true']"],
                    "settle": 2000, "chat": False},
    # Codex is a mode of chatgpt.com (web_codex.py, `aao codex`); same account, so it shares the
    # chatgpt profile and browser session. Here only the login check.
    "codex-cloud": {"url": "https://chatgpt.com/", "profile": "chatgpt",
                    "composer": ["[contenteditable='true'][aria-label='Ask ChatGPT']", "[contenteditable='true']"],
                    "chat": False},
    # sessions are driven by web_code.py (`aao code`); here only the login check. Same site and
    # account as "claude", so it shares that profile and browser session.
    "claude-code-web": {"url": "https://claude.ai/code", "profile": "claude",
                        "composer": ["[data-testid='code-prompt-input']",
                                                                       "[role='textbox'][aria-label='Prompt']"], "chat": False},
}
LOGIN_URL = r"login|signin|sign-in|sign_in|/auth|accounts\.google\.com|oauth"

PAGE_SCRIPT = r"""async page => {
  const cfg = __CFG__;
__CHATGPT_MODE_JS__
  // passive (login wait): only look at the page; never navigate, click or type while a human logs in
  // A prompt always starts from a fresh load of its page: the reused browser may be on another chat,
  // a project page or another mode of the site, and the message would land there.
  const sameUrl = page.url().split('#')[0] === cfg.url;
  if (!cfg.passive && (cfg.prompt ? !sameUrl || !cfg.reuse : !page.url().startsWith(cfg.url)))
    await page.goto(cfg.url, { waitUntil: 'domcontentloaded' });
  await page.waitForTimeout(cfg.settleMs);
  // sites with several modes on one page (chatgpt.com: ChatGPT | Codex, and Chat | Work on a new chat)
  if (!cfg.passive && cfg.mode) {
    const why = await chatgptMode(page, cfg.mode, !!cfg.prompt);
    if (why) return JSON.stringify({ loggedIn: true, ok: false, url: page.url(), reason: why });
    if (page.url().split('#')[0] !== cfg.url) {  // switching modes lands on "/": reopen the chat asked for
      await page.goto(cfg.url, { waitUntil: 'domcontentloaded' });
      await page.waitForTimeout(cfg.settleMs);
    }
  }
  const url = page.url();
  if (new RegExp(cfg.loginUrl, 'i').test(url)) return JSON.stringify({ loggedIn: false, url, reason: 'login page' });
  let composer = null;
  for (const sel of cfg.composer) {
    const loc = page.locator(sel).first();
    if (await loc.isVisible().catch(() => false)) { composer = loc; break; }
  }
  if (/google\.com\/sorry/.test(page.url()))  // Google's "unusual traffic" CAPTCHA: only a human may clear it
    return JSON.stringify({ loggedIn: true, ok: false, blocked: true, url, reason: 'Google is showing its "unusual traffic" check; a human must clear it in the browser' });
  if (!composer) return JSON.stringify({ loggedIn: false, url, reason: 'no chat box (logged out or page changed)' });
  // Several sites let guests chat; a visible "Sign in" / "Log in" control means we are a guest.
  const signIn = /^\s*(sign in|log in|login|sign up|get started|continue with google)\s*$/i;
  const guest = await page.getByRole('button', { name: signIn }).or(page.getByRole('link', { name: signIn }))
    .first().isVisible().catch(() => false)
    || (cfg.loggedOut && await page.locator(cfg.loggedOut).first().isVisible().catch(() => false));
  if (guest) return JSON.stringify({ loggedIn: false, guest: true, url, reason: 'guest session (sign-in button visible)' });
  if (!cfg.prompt) return JSON.stringify({ loggedIn: true, url });

  // ---- deterministic turn: no model decides anything here, every step is a fixed selector check
  const started = Date.now();
  const count = sel => sel ? page.locator(sel).count() : Promise.resolve(0);
  const anyVisible = async sels => {
    for (const s of sels || []) if (await page.locator(s).first().isVisible().catch(() => false)) return true;
    return false;
  };
  const lastReply = () => page.evaluate(({ sel, strip }) => {
    const all = document.querySelectorAll(sel);
    if (!all.length) return '';
    const copy = all[all.length - 1].cloneNode(true);
    for (const s of strip || []) copy.querySelectorAll(s).forEach(e => e.remove());
    return (copy.innerText || copy.textContent || '').trim();
  }, { sel: cfg.assistant, strip: cfg.strip });

  const repliesBefore = await count(cfg.assistant);
  const usersBefore = await count(cfg.user);
  const fail = (stage, reason, extra) => JSON.stringify({ loggedIn: true, ok: false, url: page.url(), stage, reason, ...(extra || {}) });
  // human pace for sites that rate-limit scripted bursts (cfg.pace): pauses, held clicks, typed keys
  const rand = ([lo, hi]) => lo + Math.random() * (hi - lo);
  const pace = cfg.pace;
  const pause = () => pace ? page.waitForTimeout(rand(pace.pause)) : Promise.resolve();
  const click = async loc => {
    await pause();
    if (pace) { await loc.hover().catch(() => {}); await page.waitForTimeout(rand([150, 400])); }
    await loc.click(pace ? { delay: rand(pace.hold) } : {});
  };
  const typeText = async text => {
    if (!pace || text.length > pace.pasteOver) { await page.keyboard.insertText(text); return; }
    for (const ch of text) await page.keyboard.type(ch, { delay: rand(pace.key) });
  };
  const escape = async () => { for (let i = 0; i < 3; i++) { await page.keyboard.press('Escape'); await page.waitForTimeout(200); } };

  // 0a. composer mode (gemini: Chat | Task), a segmented control under the prompt box
  if (cfg.segment && cfg.composeMode) {
    const seg = page.locator(cfg.segment.item).filter({ hasText: new RegExp('^\\s*' + cfg.composeMode + '\\s*$', 'i') }).first();
    if (!await seg.count()) return fail('mode', 'no "' + cfg.composeMode + '" mode on this page');
    if (!await seg.evaluate((e, c) => e.classList.contains(c), cfg.segment.selectedClass)) {
      await click(seg.locator('button').first()); await page.waitForTimeout(800);
    }
    if (!await seg.evaluate((e, c) => e.classList.contains(c), cfg.segment.selectedClass)) return fail('mode', 'could not select ' + cfg.composeMode);
  }
  // 0b. attachments: local files through the upload menu's hidden file input (no OS file dialog),
  // GitHub repositories through "Import code"; each must show as a finished chip before sending
  const a = cfg.attach || {};
  const chips = () => a.chip ? page.locator(a.chip).count() : Promise.resolve(0);
  const chipsReady = async want => {
    for (let i = 0; i < 120; i++) {
      const n = await chips();
      const busyChip = a.chipBusy ? await page.locator(a.chipBusy.split(',').map(s => a.chip + ' ' + s.trim()).join(', ')).count() : 0;
      if (n >= want && !busyChip) return true;
      await page.waitForTimeout(500);
    }
    return false;
  };
  if ((cfg.files || []).length || cfg.repo) {
    if (!cfg.attach) return fail('attach', 'attachments are not studied for this site');
  }
  if ((cfg.files || []).length) {
    const before = await chips();
    if (a.input && !a.menu) {
      await page.locator(a.input).first().setInputFiles(cfg.files);
    } else {
      await click(page.locator(a.menu).filter({ visible: true }).first());
      await page.waitForTimeout(800);
      const inputs = page.locator('input[type=file]');
      const idx = (await inputs.evaluateAll((is, has) => is.map(i => (i.accept || '').includes(has)), a.inputAccepts)).indexOf(true);
      if (idx < 0) { await escape(); return fail('attach', 'no file input for documents and code'); }
      await inputs.nth(idx).setInputFiles(cfg.files);
      await escape();
    }
    if (!await chipsReady(before + cfg.files.length)) return fail('attach', 'the files did not finish uploading', { attached: await chips() - before });
  }
  if (cfg.repo) {
    const before = await chips();
    const pane = () => page.locator('.cdk-overlay-pane').filter({ visible: true });
    await click(page.locator(a.menu).filter({ visible: true }).first()); await page.waitForTimeout(800);
    await click(pane().locator('button').filter({ hasText: a.moreUploads }).first()); await page.waitForTimeout(800);
    await click(pane().locator('button, [role^=menuitem]').filter({ hasText: new RegExp('^\\s*' + a.importCode + '\\s*$') }).first());
    const dlg = page.locator(a.repoDialog).filter({ visible: true }).filter({ has: page.locator(a.repoInput) }).last();
    if (!await dlg.waitFor({ timeout: 8000 }).then(() => true, () => false)) { await escape(); return fail('attach', 'no "' + a.importCode + '" dialog'); }
    if (a.repoNotConnected && await dlg.getByText(a.repoNotConnected).count()) { await escape(); return fail('attach', 'GitHub is not connected in this account (connect it once by hand)'); }
    await click(dlg.locator(a.repoInput)); await typeText(cfg.repo);
    // the dialog confirms the parsed URL ("Repository: owner/name") before Import takes it
    if (a.repoParsed && !await dlg.getByText(a.repoParsed).first().waitFor({ timeout: 15000 }).then(() => true, () => false)) {
      const msg = await dlg.innerText().catch(() => '');
      await escape(); return fail('attach', 'the repository URL was not accepted', { dialog: msg.slice(0, 300) });
    }
    // a press right after the repository line shows is ignored: settle, then press until the dialog closes
    await page.waitForTimeout(1500);
    for (let i = 0; i < 3 && await dlg.isVisible().catch(() => false); i++) {
      await click(dlg.getByRole('button', { name: a.repoImport, exact: true })).catch(() => {});
      for (let k = 0; k < 8 && await dlg.isVisible().catch(() => false); k++) await page.waitForTimeout(500);
    }
    if (!await chipsReady(before + 1)) {
      const msg = await page.locator(a.repoDialog).filter({ visible: true }).innerText().catch(() => '');
      await escape(); return fail('attach', 'the repository was not attached', { dialog: msg.slice(0, 300) });
    }
  }
  await click(composer);
  await typeText(cfg.prompt);
  await pause();
  await page.keyboard.press('Enter');

  // 1. the message must leave the composer: a new user turn or a URL change; else click Send once
  const sent = async () => (cfg.user && await count(cfg.user) > usersBefore) || page.url() !== url;
  let ok = false;
  for (let i = 0; i < 20 && !(ok = await sent()); i++) await page.waitForTimeout(500);
  if (!ok && cfg.send) {
    await page.locator(cfg.send).first().click().catch(() => {});
    for (let i = 0; i < 20 && !(ok = await sent()); i++) await page.waitForTimeout(500);
  }
  if (!ok) return JSON.stringify({ loggedIn: true, ok: false, url: page.url(), stage: 'send', reason: 'message was not sent' });
  if (cfg.submitOnly) return JSON.stringify({ loggedIn: true, ok: true, sent: true, url: page.url(), repliesBefore, started });

  // 2. wait for the reply: a new assistant turn, no busy marker, and text unchanged over two polls
  const deadline = started + cfg.timeoutMs;
  let reply = '', previous = null, stage = 'reply';
  const replyFields = text => {
    const header = cfg.reasoningHeader && text.match(/^Thought for\s+[^\n]*\n+/i);
    return header ? { reply: text.slice(header[0].length).trim(), thinking: header[0].trim() } : { reply: text };
  };
  while (Date.now() < deadline) {
    await page.waitForTimeout(1000);
    if (!cfg.assistant) {  // site not studied yet: fall back to the whole page text
      reply = await page.locator('body').innerText();
      if (new RegExp(cfg.expect).test(reply)) return JSON.stringify({ loggedIn: true, ok: true, url: page.url(), mode: 'body' });
      continue;
    }
    if (await count(cfg.assistant) <= repliesBefore) { stage = 'waiting for reply'; continue; }
    if (await anyVisible(cfg.busy)) { stage = 'streaming'; previous = null; continue; }
    reply = await lastReply();
    if (reply && reply === previous) {
      const fields = replyFields(reply);
      const matched = cfg.expect ? new RegExp(cfg.expect).test(fields.reply) : true;
      // a task's status line (gemini Task: "Complete", or a state that needs the human)
      const status = cfg.status ? await page.locator(cfg.status).last().innerText().then(s => s.trim(), () => null) : null;
      return JSON.stringify({ loggedIn: true, ok: matched, url: page.url(), ...fields, seconds: (Date.now() - started) / 1000,
                              ...(status ? { taskStatus: status } : {}),
                              ...(matched ? {} : { reason: 'reply does not match ' + cfg.expect }) });
    }
    previous = reply; stage = 'settling';
  }
  return JSON.stringify({ loggedIn: true, ok: false, url: page.url(), stage, reason: 'timed out',
                          ...(cfg.assistant ? replyFields(reply) : { tail: reply.slice(-400) }) });
}"""
PAGE_SCRIPT = PAGE_SCRIPT.replace("__CHATGPT_MODE_JS__", CHATGPT_MODE_JS, 1)

# Non-intrusive single poll of an already-submitted chat turn (no focus steal, ~100ms).
PAGE_POLL_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  if (/google\.com\/sorry/.test(page.url()))
    return JSON.stringify({ loggedIn: true, ok: false, done: true, blocked: true, url: page.url(),
                            reason: 'Google is showing its "unusual traffic" check; a human must clear it in the browser' });
  const count = sel => sel ? page.locator(sel).count() : Promise.resolve(0);
  const anyVisible = async sels => {
    for (const s of sels || []) if (await page.locator(s).first().isVisible().catch(() => false)) return true;
    return false;
  };
  const lastReply = () => page.evaluate(({ sel, strip }) => {
    const all = document.querySelectorAll(sel);
    if (!all.length) return '';
    const copy = all[all.length - 1].cloneNode(true);
    for (const s of strip || []) copy.querySelectorAll(s).forEach(e => e.remove());
    return (copy.innerText || copy.textContent || '').trim();
  }, { sel: cfg.assistant, strip: cfg.strip });

  if (!cfg.assistant) {
    const reply = await page.locator('body').innerText();
    const matched = cfg.expect ? new RegExp(cfg.expect).test(reply) : true;
    return JSON.stringify({ loggedIn: true, done: matched, ok: matched, url: page.url(), reply, mode: 'body' });
  }
  // a blocked Task asks in a card that replaces the composer; the reply stays empty
  if (cfg.card && await anyVisible([cfg.card])) {
    const card = page.locator(cfg.card).last();
    const all = async s => (await card.locator(s).allInnerTexts()).map(x => x.trim());
    return JSON.stringify({ loggedIn: true, ok: true, done: true, url: page.url(), needsAttention: true,
                            reply: '', question: { kind: 'card', blocking: true, text: (await all('.card-title'))[0] || '', choices: await all('.option-text') } });
  }
  if (await count(cfg.assistant) <= cfg.repliesBefore)
    return JSON.stringify({ loggedIn: true, done: false, stage: 'waiting for reply', url: page.url() });
  if (await anyVisible(cfg.busy))
    return JSON.stringify({ loggedIn: true, done: false, stage: 'streaming', busy: true, url: page.url() });
  const reply = await lastReply();
  const status = cfg.status ? await page.locator(cfg.status).last().innerText().then(s => s.trim(), () => null) : null;
  return JSON.stringify({ loggedIn: true, done: false, stage: 'settling', busy: false, reply, url: page.url(),
                          ...(status ? { taskStatus: status } : {}) });
}"""

_SESSION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
_SESSION_CTX = ContextVar("aao_web_session", default=None)
_AUTO_TAB_CTX = ContextVar("aao_web_auto_tab", default=None)
_LOCK_LOCAL = threading.local()
_REPO_ROOT = Path(__file__).resolve().parents[2]


def sanitize_session(name):
    if name is None:
        return None
    text = str(name).strip()
    if not text:
        return None
    if not _SESSION_RE.fullmatch(text):
        raise ValueError(f"invalid --session name {name!r}: use 1-64 characters from A-Z, a-z, 0-9, '_', '-', '.'")
    return text


def current_session(explicit=None):
    """Named multi-agent tab session from explicit arg, CLI context, or AAO_WEB_SESSION."""
    if explicit is not None:
        return sanitize_session(explicit)
    active = _SESSION_CTX.get()
    if active:
        return active
    return sanitize_session(os.environ.get("AAO_WEB_SESSION"))


def set_session(name):
    return _SESSION_CTX.set(sanitize_session(name))


@contextmanager
def use_session(name):
    token = set_session(name)
    try:
        yield current_session()
    finally:
        _SESSION_CTX.reset(token)


def active_tab_id(explicit=None):
    """The tab tag for the current agent command, or None when running untabbed (e.g. login)."""
    sid = current_session(explicit)
    if sid:
        return f"aao-tab:{sid}"
    return _AUTO_TAB_CTX.get()


def is_ephemeral_tab(tab_id=None):
    tid = tab_id if tab_id is not None else active_tab_id()
    return bool(tid and tid.startswith("aao-tab:auto-"))


def _settings():
    return Settings()


def _lock_root(settings=None):
    s = settings or _settings()
    base = os.path.expanduser(s.get("AAO_WEB_LOCK_DIR", "~/.aao/browser-locks"))
    path = Path(base)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _pid_alive(pid):
    if not isinstance(pid, int) or pid <= 0:
        return False
    if pid == os.getpid():
        return True
    if os.name == "nt":
        PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
        STILL_ACTIVE = 259
        kernel32 = ctypes.windll.kernel32
        handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not handle:
            # ERROR_ACCESS_DENIED (5) means the process exists under another privilege level.
            return ctypes.GetLastError() == 5
        try:
            code = ctypes.c_ulong(0)
            if not kernel32.GetExitCodeProcess(handle, ctypes.byref(code)):
                return True
            return code.value == STILL_ACTIVE
        finally:
            kernel32.CloseHandle(handle)
    try:
        os.kill(pid, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False


def _lock_depths():
    depths = getattr(_LOCK_LOCAL, "depths", None)
    if depths is None:
        depths = {}
        _LOCK_LOCAL.depths = depths
    return depths


@contextmanager
def browser_lock(target, op="run", wait_timeout_s=600, ttl_s=180, settings=None):
    """Cross-process FIFO queue per shared browser login so UI actions and playwright-cli calls
    never overlap, while long server-side waits happen outside the lock. Re-entrant per thread."""
    login = login_name(target)
    depths = _lock_depths()
    if depths.get(login, 0) > 0:
        depths[login] += 1
        try:
            yield
        finally:
            depths[login] -= 1
        return

    queue_dir = _lock_root(settings) / login
    queue_dir.mkdir(parents=True, exist_ok=True)
    ticket_name = f"{time.time_ns():020d}-{os.getpid()}-{uuid4().hex[:8]}.ticket"
    ticket_path = queue_dir / ticket_name
    payload = json.dumps({
        "pid": os.getpid(),
        "created_at": time.time(),
        "ttl_s": float(ttl_s),
        "op": op,
        "tab": active_tab_id(),
    })
    with open(ticket_path, "x", encoding="utf-8") as handle:
        handle.write(payload)

    deadline = time.time() + float(wait_timeout_s)
    acquired = False
    try:
        while True:
            tickets = sorted(queue_dir.glob("*.ticket"), key=lambda p: p.name)
            if not tickets or tickets[0].name == ticket_name:
                acquired = True
                break
            head = tickets[0]
            evicted = False
            try:
                info = json.loads(head.read_text(encoding="utf-8"))
                pid = info.get("pid")
                created = float(info.get("created_at", 0))
                head_ttl = float(info.get("ttl_s", ttl_s))
                if not _pid_alive(pid) or (time.time() - created) > head_ttl:
                    head.unlink(missing_ok=True)
                    evicted = True
            except FileNotFoundError:
                evicted = True
            except (ValueError, OSError):
                # Corrupt or partially written ticket: evict only if older than 5s.
                try:
                    if time.time() - head.stat().st_mtime > 5:
                        head.unlink(missing_ok=True)
                        evicted = True
                except OSError:
                    evicted = True
            if evicted:
                continue
            if time.time() >= deadline:
                raise TimeoutError(f"timed out waiting for browser queue on {login!r} ({op})")
            time.sleep(0.08)

        depths[login] = 1
        try:
            yield
        finally:
            depths[login] = 0
    finally:
        if acquired or ticket_path.exists():
            ticket_path.unlink(missing_ok=True)


def _tabs_path(target, settings=None):
    return _lock_root(settings) / f"{login_name(target)}.tabs.json"


def _read_tabs(target, settings=None, *, prune_dead=True):
    path = _tabs_path(target, settings)
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
        tabs = raw if isinstance(raw, dict) else {}
    except (FileNotFoundError, ValueError, OSError):
        tabs = {}
    if not prune_dead:
        return tabs
    alive = {}
    for tid, info in tabs.items():
        if not isinstance(info, dict):
            continue
        if info.get("ephemeral") and not _pid_alive(info.get("pid")):
            continue
        alive[tid] = info
    return alive


def _write_tabs(target, tabs, settings=None):
    path = _tabs_path(target, settings)
    tmp = path.with_suffix(f".{os.getpid()}.{uuid4().hex[:6]}.tmp")
    tmp.write_text(json.dumps(tabs, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def list_tabs(target=None, settings=None):
    """Return known tracked agent tabs per login (pruning dead ephemeral processes)."""
    logins = [login_name(target)] if target else sorted({login_name(t) for t in TARGETS})
    return {login: _read_tabs(login, settings=settings, prune_dead=True) for login in logins}


def login_name(target):
    """Targets on the same site and account share one login: one profile and one browser session
    (Chrome cannot open a profile twice). E.g. claude-code-web uses the claude login."""
    return TARGETS[target].get("profile", target) if target in TARGETS else target


def profile_dir(target, settings=None):
    s = settings or _settings()
    base = os.path.expanduser(s.get("AAO_WEB_PROFILE_DIR", "~/.aao/browser-profiles"))
    path = Path(base) / login_name(target)
    path.mkdir(parents=True, exist_ok=True)
    return path


def _session(target):
    return f"-s=aao-web-{login_name(target)}"


def _pw_cwd(settings=None):
    s = settings or _settings()
    configured = s.get("AAO_WEB_STATE_DIR")
    if configured:
        path = Path(os.path.expanduser(configured))
        path.mkdir(parents=True, exist_ok=True)
        return str(path)
    return str(_REPO_ROOT)


def _run_pw(argv, timeout=120):
    try:
        return _run(argv, timeout=timeout, cwd=_pw_cwd())
    except TypeError:
        # Unit tests sometimes monkeypatch web._run with a 2-arg lambda(argv, timeout=0).
        return _run(argv, timeout=timeout)


def _pw(target, *args, timeout=120):
    return _run_pw(["playwright-cli", _session(target), *args], timeout=timeout)


def open_sessions():
    """Names of the playwright-cli browser sessions that are open (`playwright-cli list`)."""
    ok, out, _ = _run_pw(["playwright-cli", "list"], timeout=30)
    names, current = set(), None
    for line in (out or "").splitlines():
        m = re.match(r"^- (\S+):\s*$", line)
        if m:
            current = m.group(1)
        elif current and re.match(r"^\s+- status: open\s*$", line):
            names.add(current)
    return names


def is_open(target):
    return _session(target)[3:] in open_sessions()


# Background reads (quotas) never show a browser: when nothing is open they launch it headless; when a
# headed browser is already open on the same profile (Chrome cannot open a profile twice) they work in a
# background tab created over CDP, so the window is not raised and its active tab does not change.
# `ctx.newPage()` would activate the new tab and bring the window forward. Falls back to newPage().
QUIET_TAB_JS = r"""async (page, strict = false) => {
  const ctx = page.context();
  try {
    const cdp = await ctx.newCDPSession(page);
    const { targetInfo } = await cdp.send('Target.getTargetInfo');
    const mark = 'about:blank#aao-quiet-' + Date.now() + '-' + Math.random().toString(36).slice(2);
    await cdp.send('Target.createTarget', { url: mark, background: true, browserContextId: targetInfo.browserContextId });
    await cdp.detach().catch(() => {});
    for (let i = 0; i < 50; i++) {
      const tab = ctx.pages().find(p => p.url() === mark);
      if (tab) return tab;
      await page.waitForTimeout(100);
    }
  } catch {}
  if (strict) throw new Error("Chrome could not open a background tab");
  return await ctx.newPage();
}"""


def background_script(target, script, timeout_s=180, settings=None):
    """Run a read without activating an existing tab or leaving a headless profile open."""
    with browser_lock(target, op="background-read", ttl_s=timeout_s + 210, settings=settings):
        ok, opened, error = open_target(target, headed=False, settings=settings, tab=False)
        if not ok:
            return {"ok": False, "error": error}
        try:
            wrapper = """async root => {
              const tab = await (__QUIET_TAB__)(root, true);
              try {
                const result = await (__READ__)(tab);
                if (/^Just a moment/i.test(await tab.title().catch(() => ""))) {
                  return {ok:false, error:"Security verification required. Open the saved browser profile manually, then refresh."};
                }
                return result;
              }
              finally { await tab.close().catch(() => {}); }
            }"""
            result = run_script(target, quiet_tab(wrapper).replace("__READ__", script),
                                timeout_s=timeout_s, focus=False, use_tab=False)
            if result.get("error") and "ok" not in result:
                result["ok"] = False
            return result
        finally:
            if opened != "reused":
                # The entire open/read/close sequence holds this profile's reentrant lock.
                _pw(target, "close", timeout=60)


def quiet_tab(script):
    """Put the background-tab opener into a page script that calls `(__QUIET_TAB__)(page)`."""
    return script.replace("__QUIET_TAB__", QUIET_TAB_JS)


TAB_WRAPPER_JS = r"""async rootPage => {
  const __tab = __TAB_CFG__;
  const ctx = rootPage.context();
  const targetIdOf = async p => {
    try {
      const cdp = await ctx.newCDPSession(p);
      try {
        const { targetInfo } = await cdp.send('Target.getTargetInfo');
        return targetInfo?.targetId || null;
      } finally {
        await cdp.detach().catch(() => {});
      }
    } catch { return null; }
  };
  const quietOpen = __QUIET_TAB__;
  const pages = ctx.pages().filter(p => !p.isClosed());
  let target = null;
  if (__tab.targetId) {
    for (const p of pages) {
      if (await targetIdOf(p) === __tab.targetId) { target = p; break; }
    }
  }
  if (!target) {
    for (const p of pages) {
      const name = await p.evaluate(() => window.name).catch(() => '');
      if (name === __tab.tabId) { target = p; break; }
    }
  }
  if (!target) {
    target = __tab.focus ? await ctx.newPage() : await quietOpen(rootPage);
    await target.evaluate(id => { window.name = id; }, __tab.tabId).catch(() => {});
  } else if (__tab.focus) {
    await target.bringToFront().catch(() => {});
  }
  let res;
  try {
    res = await (__USER_SCRIPT__)(target);
  } finally {
    if (target && !target.isClosed()) {
      await target.evaluate(id => { window.name = id; }, __tab.tabId).catch(() => {});
    }
  }
  const finalTargetId = (target && !target.isClosed()) ? await targetIdOf(target) : null;
  return JSON.stringify({ __aao_tab_envelope__: true, targetId: finalTargetId, result: res });
}"""

CLOSE_TAB_SCRIPT = r"""async rootPage => {
  const __tab = __TAB_CFG__;
  const ctx = rootPage.context();
  const targetIdOf = async p => {
    try {
      const cdp = await ctx.newCDPSession(p);
      try {
        const { targetInfo } = await cdp.send('Target.getTargetInfo');
        return targetInfo?.targetId || null;
      } finally {
        await cdp.detach().catch(() => {});
      }
    } catch { return null; }
  };
  const pages = ctx.pages().filter(p => !p.isClosed());
  let target = null;
  if (__tab.targetId) {
    for (const p of pages) {
      if (await targetIdOf(p) === __tab.targetId) { target = p; break; }
    }
  }
  if (!target) {
    for (const p of pages) {
      const name = await p.evaluate(() => window.name).catch(() => '');
      if (name === __tab.tabId) { target = p; break; }
    }
  }
  if (!target) return JSON.stringify({ closed: false, remaining: pages.length });
  if (pages.length <= 1) {
    await ctx.newPage().catch(() => {});
  }
  await target.close().catch(() => {});
  return JSON.stringify({ closed: true, remaining: ctx.pages().filter(p => !p.isClosed()).length });
}"""


def _wrap_tab_script(script, tab_id, target_id=None, focus=True):
    cfg = json.dumps({"tabId": tab_id, "targetId": target_id, "focus": bool(focus)})
    return (TAB_WRAPPER_JS
            .replace("__TAB_CFG__", cfg, 1)
            .replace("__QUIET_TAB__", QUIET_TAB_JS, 1)
            .replace("__USER_SCRIPT__", script, 1))


def open_target(target, headed=None, settings=None, *, tab=True):
    """Open the target's browser, or reuse it when it is already open. Assigns an isolated
    ephemeral tab ID when no named --session / AAO_WEB_SESSION is set so concurrent agents
    each work in their own tab."""
    s = settings or _settings()
    cfg = TARGETS[target]
    if tab and not current_session() and not _AUTO_TAB_CTX.get():
        _AUTO_TAB_CTX.set(f"aao-tab:auto-{os.getpid()}-{uuid4().hex[:8]}")
    with browser_lock(target, op="open", ttl_s=150, settings=s):
        if is_open(target):
            return True, "reused", ""
        headed = s.get("AAO_WEB_HEADED", "1") != "0" if headed is None else headed
        args = ["open", "--persistent", "--profile", str(profile_dir(target, s))]
        browser = s.get("AAO_WEB_BROWSER")  # e.g. chrome: Google sign-in rejects automation-flagged Chromium
        if browser:
            args += ["--browser", browser]
        if headed:
            args.append("--headed")
        ok, out, err = _pw(target, *args, cfg["url"], timeout=120)
        if ok:
            # A brand-new browser has no prior tracked tabs.
            _write_tabs(target, {}, settings=s)
        return ok, out, err


def close_tab(target, tab_id=None, settings=None):
    """Close only the specified agent tab inside the shared Chrome browser, leaving other agents'
    tabs untouched."""
    tid = tab_id or active_tab_id()
    if not tid:
        return {"closed": False, "reason": "no active tab id"}
    with browser_lock(target, op="close-tab", ttl_s=60, settings=settings):
        tabs = _read_tabs(target, settings=settings)
        entry = tabs.pop(tid, None)
        res = {"closed": False}
        if is_open(target):
            cfg = json.dumps({"tabId": tid, "targetId": entry.get("targetId") if entry else None})
            script = CLOSE_TAB_SCRIPT.replace("__TAB_CFG__", cfg, 1)
            res = _run_raw_script(target, script, timeout_s=30)
        _write_tabs(target, tabs, settings=settings)
        return res


def close_target(target, *, force=False, settings=None):
    """Close the current agent's tab, or shut down the whole Chrome daemon when `force=True`
    or when no other live agent tabs remain."""
    sid = current_session()
    if sid and not force:
        tid = f"aao-tab:{sid}"
        res = close_tab(target, tid, settings=settings)
        with browser_lock(target, op="close-check", ttl_s=60, settings=settings):
            remaining = _read_tabs(target, settings=settings)
            if not remaining and is_open(target):
                return _pw(target, "close", timeout=60)
        return True, json.dumps(res), ""
    with browser_lock(target, op="close", ttl_s=60, settings=settings):
        if not force:
            remaining = _read_tabs(target, settings=settings)
            others = {k: v for k, v in remaining.items() if k != active_tab_id()}
            if others:
                names = ", ".join(sorted(k.removeprefix("aao-tab:") for k in others))
                return False, "", f"other agent tabs are still open ({names}); pass --force to close Chrome anyway"
        _AUTO_TAB_CTX.set(None)
        _write_tabs(target, {}, settings=settings)
        return _pw(target, "close", timeout=60)


def release(target, settings=None):
    """End of one command: close our ephemeral tab (never disturbing other agents). Close the
    browser itself only when AAO_WEB_KEEP_OPEN=0 and no other live agent tabs remain."""
    s = settings or _settings()
    auto_tid = _AUTO_TAB_CTX.get()
    if auto_tid:
        try:
            close_tab(target, auto_tid, settings=s)
        finally:
            _AUTO_TAB_CTX.set(None)
    if s.get("AAO_WEB_KEEP_OPEN", "1") == "0":
        with browser_lock(target, op="release", ttl_s=60, settings=s):
            if not _read_tabs(target, settings=s) and is_open(target):
                _pw(target, "close", timeout=60)


def _reply_fields(target, text):
    if target == "grok":
        match = re.match(r"^Thought for\s+[^\n]*\n+", text or "", re.I)
        if match:
            return {"reply": text[match.end():].strip(), "thinking": match.group(0).strip()}
    return {"reply": text}


def _run_page(target, prompt=None, expect=None, timeout_s=120, settle_ms=4000, passive=False, url=None,
              files=None, repo=None, mode=None, isolated_tab=False):
    """One page check or prompt turn. Prompts run as Submit (short locked UI step) -> Python Poll
    (short non-focus peeks) so multiple agents can wait for replies in parallel."""
    cfg = TARGETS[target]
    if target == "autoclaw":
        from orchestrator import web_autoclaw

        return web_autoclaw.page("status", passive=passive)
    if passive and prompt:
        raise ValueError("a passive page check cannot send a prompt")
    if (files or repo) and not cfg.get("attach"):
        raise ValueError(f"attachments are not studied for {target}")
    if not mode and prompt and cfg.get("modes"):
        mode = cfg["modes"][0]  # the page keeps the last mode used (gemini: a Task), so set the default
    if mode and mode.lower() not in cfg.get("modes", []):
        raise ValueError(f"{target} has no {mode!r} mode (have: {', '.join(cfg.get('modes', [])) or 'none'})")
    settle_ms = max(settle_ms, cfg.get("settle", 0)) if not passive else settle_ms
    paths = []
    for f in files or []:
        path = Path(f).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(f"no such file: {f}")
        paths.append(path.as_posix())
    payload = {"url": url or cfg["url"], "composer": cfg["composer"], "loginUrl": LOGIN_URL, "prompt": prompt,
               "expect": expect, "timeoutMs": timeout_s * 1000, "settleMs": settle_ms, "passive": passive,
               "reuse": bool(url),  # an existing chat already open may be used as it is
               "files": paths, "repo": repo, "composeMode": mode.capitalize() if mode else None,
               "reasoningHeader": target == "grok", "submitOnly": bool(prompt),
               **{k: cfg.get(k) for k in ("send", "user", "assistant", "busy", "strip", "mode", "status", "segment", "attach", "pace", "loggedOut")}}
    first = run_script(target, PAGE_SCRIPT.replace("__CFG__", json.dumps(payload)),
                       timeout_s=max(90, settle_ms // 1000 + 90), focus=not passive,
                       use_tab=isolated_tab or not passive)
    if not prompt or not first.get("sent"):
        return first

    # Poll the agent's own tab in short background peeks so other agents can use the browser concurrently.
    started_at = time.time()
    deadline = started_at + timeout_s
    poll_cfg = {"assistant": cfg.get("assistant"), "busy": cfg.get("busy"), "strip": cfg.get("strip"),
                "status": cfg.get("status"), "card": cfg.get("card"), "expect": expect, "repliesBefore": first.get("repliesBefore", 0)}
    poll_script = PAGE_POLL_SCRIPT.replace("__CFG__", json.dumps(poll_cfg))
    previous = None
    reply = ""
    stage = "reply"
    last_url = first.get("url", "")
    while time.time() < deadline:
        time.sleep(1.5)
        polled = run_script(target, poll_script, timeout_s=30, focus=False)
        if polled.get("error"):
            return polled
        last_url = polled.get("url") or last_url
        if polled.get("blocked"):
            return {k: v for k, v in polled.items() if k != "done"}
        if polled.get("mode") == "body":
            reply = polled.get("reply", "")
            if polled.get("done"):
                return {"loggedIn": True, "ok": True, "url": last_url, "mode": "body"}
            continue
        if polled.get("needsAttention"):
            return {**{k: v for k, v in polled.items() if k != "done"}, "seconds": time.time() - started_at}
        stage = polled.get("stage", stage)
        if polled.get("busy") or stage == "waiting for reply":
            previous = None
            continue
        reply = polled.get("reply", "")
        if reply and reply == previous:
            fields = _reply_fields(target, reply)
            matched = bool(re.search(expect, fields["reply"])) if expect else True
            out = {"loggedIn": True, "ok": matched, "url": last_url, **fields,
                   "seconds": time.time() - started_at}
            if polled.get("taskStatus"):
                out["taskStatus"] = polled["taskStatus"]
            if not matched:
                out["reason"] = f"reply does not match {expect}"
            return out
        previous = reply
    fields = _reply_fields(target, reply) if cfg.get("assistant") else {"tail": reply[-400:]}
    return {"loggedIn": True, "ok": False, "url": last_url, "stage": stage, "reason": "timed out", **fields}


def _parse_pw_json(out):
    try:
        data = json.loads(out.strip())
        while isinstance(data, str):
            data = json.loads(data)
        return data if isinstance(data, dict) else {"loggedIn": None, "error": out[-300:]}
    except ValueError:
        match = re.search(r"\{.*\}", out, re.S)
        try:
            return json.loads(match.group(0)) if match else {"loggedIn": None, "error": out[-300:]}
        except ValueError:
            return {"loggedIn": None, "error": out[-300:]}


def _run_raw_script(target, script, timeout_s=180):
    with tempfile.NamedTemporaryFile("w", suffix=".js", delete=False, encoding="utf-8") as handle:
        handle.write(script)
        path = handle.name
    try:
        ok, out, err = _pw(target, "run-code", "--filename", path, "--raw", timeout=timeout_s)
    finally:
        os.unlink(path)
    if not ok:
        return {"loggedIn": None, "error": (err or out)[-600:]}
    return _parse_pw_json(out)


def run_script(target, script, timeout_s=180, *, tab_id=None, focus=True, use_tab=True):
    """Run a page function (`async page => JSON string | object`) under the per-login FIFO
    browser lock, routed to this agent's dedicated tab when active."""
    tid = tab_id if tab_id is not None else active_tab_id()
    # Scripts that manage their own quiet background tab (e.g. quota readers) still serialize via
    # browser_lock but skip tab wrapping.
    should_wrap = bool(use_tab and tid and "aao-quiet-" not in script)
    with browser_lock(target, op="script", ttl_s=max(timeout_s + 30, 120)):
        wrapped = script
        if should_wrap:
            tabs = _read_tabs(target)
            target_id = (tabs.get(tid) or {}).get("targetId")
            wrapped = _wrap_tab_script(script, tid, target_id=target_id, focus=focus)
        data = _run_raw_script(target, wrapped, timeout_s=timeout_s)
        if should_wrap and isinstance(data, dict) and data.get("__aao_tab_envelope__"):
            tabs = _read_tabs(target)
            final_tid = data.get("targetId")
            if final_tid:
                tabs[tid] = {
                    "targetId": final_tid,
                    "ephemeral": is_ephemeral_tab(tid),
                    "pid": os.getpid(),
                    "updated_at": time.time(),
                }
            else:
                tabs.pop(tid, None)
            _write_tabs(target, tabs)
            inner = data.get("result")
            if isinstance(inner, str):
                return _parse_pw_json(inner)
            return inner if isinstance(inner, dict) else {"loggedIn": None, "error": str(inner)[-300:]}
        return data


def screenshot(target, path):
    """Save the current agent's tab as PNG evidence (best effort)."""
    if active_tab_id():
        out = Path(path).resolve().as_posix()
        script = f"async page => {{ await page.screenshot({{ path: {json.dumps(out)} }}); return {{ ok: true }}; }}"
        run_script(target, script, timeout_s=60, focus=False)
        return
    with browser_lock(target, op="screenshot", ttl_s=90):
        _pw(target, "screenshot", f"--filename={path}", timeout=60)


def status(target, settings=None, screenshot_path=None):
    ok, _, err = open_target(target, settings=settings)
    if not ok:
        return {"target": target, "loggedIn": None, "error": err}
    try:
        return {"target": target, **_run_page(target)}
    finally:
        if screenshot_path:
            screenshot(target, screenshot_path)
        release(target, settings=settings)


def login(target, wait_minutes=15, settings=None):
    """Open a visible browser on the target and wait until a human has logged in."""
    # Antigravity may reuse a browser whose original tab belongs to Gemini or Flow.
    isolated_tab = target == "antigravity"
    ok, _, err = open_target(target, headed=True, settings=settings, tab=isolated_tab)
    if not ok:
        return {"target": target, "loggedIn": False, "error": err}
    print(f"[{target}] log in in the browser window (profile {profile_dir(target, settings)}); waiting up to {wait_minutes} min ...")
    deadline = time.time() + wait_minutes * 60
    try:
        if isolated_tab:
            _run_page(target)
        while time.time() < deadline:
            # passive: a page reload or redirect here would wipe what the human is typing
            state = _run_page(target, settle_ms=500, passive=True, isolated_tab=isolated_tab)
            if state.get("loggedIn"):
                print(f"[{target}] logged in; profile saved")
                return {"target": target, **state}
            time.sleep(5)
        return {"target": target, "loggedIn": False, "error": "timed out waiting for login"}
    finally:
        release(target, settings=settings)


def ask(target, prompt, expect=None, timeout_s=120, settings=None, screenshot_path=None, chat=None,
        files=None, repo=None, mode=None):
    """Send one prompt; `chat` (id, URL or exact title) continues that chat instead of starting a new one.
    `files` / `repo` attach local files / a GitHub repository first (gemini); `mode` is chat or task (gemini)."""
    if target == "autoclaw":
        from orchestrator import web_autoclaw

        if files or repo or mode:
            raise ValueError("AutoClaw accepts text prompts only")
        return web_autoclaw.control("ask", chat=chat, prompt=prompt, expect=expect,
                                    timeout_s=timeout_s, settings=settings, screenshot_path=screenshot_path)
    if target == "antigravity":
        from orchestrator import web_antigravity

        if files or repo or mode:
            raise ValueError("Antigravity Web accepts text prompts only")
        return web_antigravity.ask(prompt, expect=expect, timeout_s=timeout_s, settings=settings,
                                   screenshot_path=screenshot_path, chat=chat)
    ok, _, err = open_target(target, settings=settings)
    if not ok:
        return {"target": target, "ok": False, "error": err}
    try:
        url = None
        if chat:
            from orchestrator import web_chats
            found = web_chats.resolve(target, chat)
            if not found.get("url"):
                return {"target": target, "ok": False, **found}
            url = found["url"]
        return {"target": target, **_run_page(target, prompt, expect, timeout_s, url=url, files=files, repo=repo, mode=mode)}
    finally:
        if screenshot_path:
            screenshot(target, screenshot_path)
        release(target, settings=settings)
