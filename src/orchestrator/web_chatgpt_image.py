"""Generate and download an image using the signed-in ChatGPT web composer."""

import json
import time
from pathlib import Path

from orchestrator import web

SUBMIT_SCRIPT = r"""async page => {
  const cfg = __CFG__;
__CHATGPT_MODE_JS__
  let stage = 'Open ChatGPT';
  try {
    await page.goto('https://chatgpt.com/', { waitUntil: 'domcontentloaded' });
    const signedIn = page.getByRole('button', { name: 'Open profile menu', exact: true });
    const signIn = page.getByRole('button', { name: /^(?:log|sign) in$/i }).first();
    if (!await signedIn.or(signIn).first().waitFor({ timeout: 20000 }).then(() => true, () => false)
        || !await signedIn.isVisible()) {
      return { ok: false, reason: 'Sign in to the AAO ChatGPT browser with aao web login chatgpt.' };
    }
    stage = 'Switch to ChatGPT Chat';  // not Codex, and Chat rather than Work on the new chat
    const why = await chatgptMode(page, cfg.mode, true);
    if (why) return { ok: false, reason: stage + ': ' + why, url: page.url() };
    stage = 'Open the ChatGPT image composer';
    await page.getByRole('button', { name: 'Add files and more', exact: true }).click();
    await page.getByRole('button', { name: /^Create image\b/i }).click({ timeout: 10000 });
    const composer = page.getByRole('textbox', { name: 'Ask ChatGPT', exact: true });
    if (cfg.references.length) {
      stage = 'Attach the reference image';
      const form = composer.locator('xpath=ancestor::form[1]');
      await form.locator('input[type=file][multiple]:not([accept])').setInputFiles(cfg.references, { timeout: 10000 });
      await form.getByRole('button', { name: /^Remove\b/i }).nth(cfg.references.length - 1)
        .waitFor({ timeout: 30000 });
    }
    stage = 'Send the image prompt';
    await composer.fill(cfg.prompt);
    const previews = page.getByTestId('generated-image-preview');
    const previous = await previews.count();
    await page.getByRole('button', { name: 'Send', exact: true }).click({ timeout: 30000 });
    return { ok: true, sent: true, previous, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""
SUBMIT_SCRIPT = SUBMIT_SCRIPT.replace("__CHATGPT_MODE_JS__", web.CHATGPT_MODE_JS, 1)

POLL_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  const preview = page.getByTestId('generated-image-preview').nth(cfg.previous);
  return { ok: true, ready: await preview.isVisible().catch(() => false), url: page.url() };
}"""

DOWNLOAD_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open generated ChatGPT image';
  try {
    await page.getByTestId('generated-image-preview').nth(cfg.previous).click({ timeout: 15000 });
    stage = 'Download the ChatGPT image';
    const download = page.getByRole('dialog').getByRole('button', { name: 'Download', exact: true });
    const [file] = await Promise.all([
      page.waitForEvent('download', { timeout: 30000 }), download.click(),
    ]);
    const path = cfg.directory + '/' + file.suggestedFilename();
    await file.saveAs(path);
    return { ok: true, path, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

SCRIPT = SUBMIT_SCRIPT


def generate(prompt, directory, timeout_s=720, *, aspect_ratio=None, references=()):
    if aspect_ratio:
        prompt += f"\n\nUse a {aspect_ratio} aspect ratio for the output image."
    cfg = {"prompt": prompt, "directory": Path(directory).resolve().as_posix(),
           "timeoutMs": timeout_s * 1000, "mode": web.CHATGPT_MODE,
           "references": [Path(path).resolve().as_posix() for path in references]}
    ok, _, error = web.open_target("chatgpt")
    if not ok:
        return {"ok": False, "reason": error}
    try:
        submitted = web.run_script("chatgpt", SUBMIT_SCRIPT.replace("__CFG__", json.dumps(cfg), 1), 120)
        if not submitted.get("ok") or not submitted.get("sent"):
            return submitted
        previous = submitted["previous"]
        poll_script = POLL_SCRIPT.replace("__CFG__", json.dumps({"previous": previous}), 1)
        deadline = time.time() + timeout_s
        last_url = submitted.get("url", "")
        while time.time() < deadline:
            time.sleep(2.0)
            polled = web.run_script("chatgpt", poll_script, 30, focus=False)
            if not polled.get("ok"):
                return polled
            last_url = polled.get("url") or last_url
            if polled.get("ready"):
                dl_cfg = {"previous": previous, "directory": cfg["directory"]}
                return web.run_script("chatgpt", DOWNLOAD_SCRIPT.replace("__CFG__", json.dumps(dl_cfg), 1), 90)
        return {"ok": False, "reason": "Wait for ChatGPT to generate the image: timed out", "url": last_url}
    finally:
        web.release("chatgpt")
