"""Generate and download an image in Gemini's signed-in Images view."""

import json
import re
import time
from pathlib import Path

from orchestrator import web

SUBMIT_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = cfg.chatUrl ? 'Open Gemini chat' : 'Open Gemini Images';
  try {
    if (cfg.chatUrl) {
      if (!cfg.chatId || !page.url().includes(cfg.chatId)) {
        await page.goto(cfg.chatUrl, { waitUntil: 'domcontentloaded' });
      }
    } else {
      await page.goto('https://gemini.google.com/images', { waitUntil: 'domcontentloaded' });
    }
    if (/google\.com\/sorry/i.test(page.url())) {
      return { ok: false, blocked: true, reason: 'Google CAPTCHA check (google.com/sorry)', url: page.url() };
    }
    if (new RegExp(cfg.loginUrl, 'i').test(page.url())) return { ok: false, reason: 'Gemini login required' };
    const composer = page.locator('rich-textarea [contenteditable=true]').first();
    await composer.waitFor({ timeout: 30000 });
    const intro = page.getByRole('button', { name: 'Try it', exact: true });
    if (await intro.isVisible()) await intro.click();
    if (cfg.aspectRatio) {
      const aspectBtn = page.getByRole('button', { name: /^(?:Aspect ratio(?:\s|:|$)|\d+:\d+$)/i }).first();
      if (!cfg.chatUrl || await aspectBtn.isVisible().catch(() => false)) {
        await aspectBtn.click();
        await page.getByRole('menuitemradio', { name: cfg.aspectRatio, exact: true }).click();
      }
    }
    if (cfg.references.length) {
      stage = 'Attach the reference image';
      const attachments = 'gem-media-attachment';
      const before = await page.locator(attachments).count();
      await page.getByRole('button', { name: 'Upload and tools', exact: true }).click();
      await page.locator('images-files-uploader input[type=file][accept*=".py"]')
        .setInputFiles(cfg.references, { timeout: 10000 });
      await page.keyboard.press('Escape');
      await page.waitForFunction(({ attachments, before, count }) => {
        const chips = [...document.querySelectorAll(attachments)];
        return chips.length >= before + count && !chips.some(chip =>
          [...chip.querySelectorAll('[role=progressbar], mat-progress-spinner, mat-progress-bar')]
            .some(progress => progress.getClientRects().length));
      }, { attachments, before, count: cfg.references.length }, { timeout: 30000 });
    }
    stage = 'Send the image prompt';
    await composer.fill(cfg.prompt);
    const replies = page.locator('model-response');
    const previous = await replies.count();
    await page.getByRole('button', { name: 'Send message', exact: true }).click({ timeout: 20000 });
    return { ok: true, sent: true, previous, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

POLL_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  if (/google\.com\/sorry/i.test(page.url())) {
    return { ok: false, blocked: true, reason: 'Google CAPTCHA check (google.com/sorry)', url: page.url() };
  }
  const reply = page.locator('model-response').nth(cfg.previous);
  const download = reply.getByRole('button', {
    name: /^Download(?:(?: full[- ]size(?:d)?| generated)? image| full size)?$/i,
  }).first();
  if (await download.isVisible().catch(() => false)) {
    return { ok: true, ready: true, url: page.url() };
  }
  const stopVisible = await page.locator("button[aria-label='Stop response']").first().isVisible().catch(() => false);
  const busyVisible = await reply.locator("[aria-busy='true']").first().isVisible().catch(() => false);
  let text = '';
  if (!stopVisible && !busyVisible && await reply.count() > 0) {
    text = await reply.evaluate(el => {
      const md = el.querySelector('message-content .markdown') || el.querySelector('message-content') || el;
      return (md.innerText || '').trim();
    }).catch(() => '');
  }
  return { ok: true, ready: false, busy: stopVisible || busyVisible, text, url: page.url() };
}"""

DOWNLOAD_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  try {
    const reply = page.locator('model-response').nth(cfg.previous);
    const download = reply.getByRole('button', {
      name: /^Download(?:(?: full[- ]size(?:d)?| generated)? image| full size)?$/i,
    }).first();
    await download.waitFor({ timeout: 15000 });
    const [file] = await Promise.all([
      page.waitForEvent('download', { timeout: 30000 }), download.click(),
    ]);
    const path = cfg.directory + '/' + file.suggestedFilename();
    await file.saveAs(path);
    return { ok: true, path, url: page.url() };
  } catch (error) {
    return { ok: false, reason: 'Download the Gemini image: ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

# Keep SCRIPT exported for tests that inspect or validate the JS source.
SCRIPT = SUBMIT_SCRIPT


def _resolve_chat_url(chat):
    match = re.search(r"([0-9a-f]{16})", str(chat), re.I)
    if match:
        chat_id = match.group(1).lower()
        return chat_id, f"https://gemini.google.com/app/{chat_id}"
    from orchestrator import web_chats
    found = web_chats.resolve("gemini", chat)
    if not found.get("url"):
        return None, found
    return found.get("id"), found["url"]


def generate(prompt, directory, timeout_s=720, *, aspect_ratio=None, references=(), chat=None):
    ok, _, error = web.open_target("gemini")
    if not ok:
        return {"ok": False, "reason": error}
    try:
        chat_id, chat_url = (None, None)
        if chat:
            chat_id, resolved = _resolve_chat_url(chat)
            if isinstance(resolved, dict):
                return {"ok": False, **resolved}
            chat_url = resolved
        cfg = {"prompt": prompt, "directory": Path(directory).resolve().as_posix(),
               "loginUrl": web.LOGIN_URL, "timeoutMs": timeout_s * 1000, "aspectRatio": aspect_ratio,
               "references": [Path(path).resolve().as_posix() for path in references],
               "chatId": chat_id, "chatUrl": chat_url}
        submitted = web.run_script("gemini", SUBMIT_SCRIPT.replace("__CFG__", json.dumps(cfg), 1), 120)
        if not submitted.get("ok") or not submitted.get("sent"):
            return submitted
        previous = submitted["previous"]
        poll_cfg = {"previous": previous}
        poll_script = POLL_SCRIPT.replace("__CFG__", json.dumps(poll_cfg), 1)
        deadline = time.time() + timeout_s
        idle_text_ticks = 0
        last_url = submitted.get("url", "")
        while time.time() < deadline:
            time.sleep(2.0)
            polled = web.run_script("gemini", poll_script, 30, focus=False)
            if not polled.get("ok"):
                return polled
            last_url = polled.get("url") or last_url
            if polled.get("ready"):
                dl_cfg = {"previous": previous, "directory": cfg["directory"]}
                return web.run_script("gemini", DOWNLOAD_SCRIPT.replace("__CFG__", json.dumps(dl_cfg), 1), 90)
            if not polled.get("busy") and polled.get("text"):
                idle_text_ticks += 1
                if idle_text_ticks >= 2:
                    text = polled["text"]
                    return {
                        "ok": False,
                        "reason": "Gemini did not generate an image: " + text[:200],
                        "reply": text[:400],
                        "url": last_url,
                    }
            else:
                idle_text_ticks = 0
        return {"ok": False, "reason": "Wait for Gemini to generate the image: timed out waiting for Download button",
                "url": last_url}
    finally:
        web.release("gemini")
