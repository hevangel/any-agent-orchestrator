"""Generate a video using the signed-in Gemini Videos page."""

import json
import time
from pathlib import Path

from orchestrator import web

TARGET = "gemini"

SUBMIT_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open Gemini Videos';
  try {
    await page.goto('https://gemini.google.com/videos', { waitUntil: 'domcontentloaded' });
    if (/google\.com\/sorry/i.test(page.url())) {
      return { ok: false, blocked: true, reason: 'Google CAPTCHA check (google.com/sorry)', url: page.url() };
    }
    if (new RegExp(cfg.loginUrl, 'i').test(page.url())) return { ok: false, reason: 'Gemini login required' };
    const composer = page.locator('rich-textarea [contenteditable=true][data-placeholder="Describe your video"]');
    await composer.waitFor({ timeout: 30000 });
    const intro = page.getByRole('button', { name: 'Try it', exact: true });
    if (await intro.isVisible()) await intro.click();
    if (cfg.references.length) {
      stage = 'Attach the Gemini video reference';
      await page.getByRole('button', { name: 'Upload and tools', exact: true }).click();
      const [chooser] = await Promise.all([
        page.waitForEvent('filechooser', { timeout: 15000 }),
        page.getByRole('menuitem', { name: /^Upload files/ }).click({ timeout: 10000 }),
      ]);
      await chooser.setFiles(cfg.references);
      const attachments = page.locator('gem-media-attachment');
      await attachments.nth(cfg.references.length - 1).waitFor({ timeout: 30000 });
      await page.waitForFunction(() => ![...document.querySelectorAll(
        'gem-media-attachment :is([role=progressbar], mat-progress-spinner, mat-progress-bar)'
      )].some(progress => progress.getClientRects().length), null, { timeout: 30000 });
    }
    stage = 'Send the Gemini video prompt';
    await composer.fill(cfg.prompt);
    const replies = page.locator('model-response');
    const before = await replies.count();
    await page.getByRole('button', { name: 'Send message', exact: true }).click({ timeout: 15000 });
    return { ok: true, sent: true, before, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

POLL_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  if (/google\.com\/sorry/i.test(page.url())) {
    return { ok: false, blocked: true, reason: 'Google CAPTCHA check (google.com/sorry)', url: page.url() };
  }
  const reply = page.locator('model-response').nth(cfg.before);
  const download = reply.getByRole('button', { name: /^(Download|Download video|Download generated video)$/i }).first();
  return { ok: true, ready: await download.isVisible().catch(() => false), url: page.url() };
}"""

DOWNLOAD_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  try {
    const reply = page.locator('model-response').nth(cfg.before);
    const download = reply.getByRole('button', { name: /^(Download|Download video|Download generated video)$/i }).first();
    await download.waitFor({ timeout: 15000 });
    const [file] = await Promise.all([
      page.waitForEvent('download', { timeout: 30000 }),
      download.click(),
    ]);
    const path = cfg.directory + '/' + file.suggestedFilename();
    await file.saveAs(path);
    return { ok: true, path, url: page.url() };
  } catch (error) {
    return { ok: false, reason: 'Download the Gemini video: ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

PREPARE = SUBMIT_SCRIPT
SCRIPT = DOWNLOAD_SCRIPT


def generate(prompt, directory, timeout_s=720, *, references=()):
    directory = Path(directory).resolve()
    cfg = {"prompt": prompt, "directory": directory.as_posix(),
           "loginUrl": web.LOGIN_URL, "timeoutMs": timeout_s * 1000,
           "references": [Path(path).resolve().as_posix() for path in references]}
    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "reason": error}
    try:
        submitted = web.run_script(TARGET, SUBMIT_SCRIPT.replace("__CFG__", json.dumps(cfg), 1), 120)
        if not submitted.get("ok") or not submitted.get("sent"):
            return submitted
        before = submitted["before"]
        poll_script = POLL_SCRIPT.replace("__CFG__", json.dumps({"before": before}), 1)
        deadline = time.time() + timeout_s
        last_url = submitted.get("url", "")
        while time.time() < deadline:
            time.sleep(3.0)
            polled = web.run_script(TARGET, poll_script, 30, focus=False)
            if not polled.get("ok"):
                return polled
            last_url = polled.get("url") or last_url
            if polled.get("ready"):
                dl_cfg = {"before": before, "directory": cfg["directory"]}
                return web.run_script(TARGET, DOWNLOAD_SCRIPT.replace("__CFG__", json.dumps(dl_cfg), 1), 90)
        return {"ok": False, "reason": "Wait for the Gemini video: timed out waiting for Download button",
                "url": last_url}
    finally:
        web.release(TARGET)
