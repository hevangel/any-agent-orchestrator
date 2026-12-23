"""Gemini Notebook (notebook.google.com) Studio outputs via the signed-in Gemini profile."""

import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path
from uuid import uuid4

from orchestrator import web
from orchestrator.state import STATE_DIR, write_json

TARGET = "gemini-notebook"
COMICS_DIR = STATE_DIR / "comics"
JOB_SCHEMA = "aao-gemini-notebook-comic-v1"

# UI radio labels in the Customise comic dialog
STYLE_LABELS = {
    "default": "Default",
    "watercolour": "Watercolour",
    "watercolor": "Watercolour",
    "kawaii": "Kawaii",
    "fantasy": "Fantasy",
}
LENGTH_LABELS = {
    "one_page": "One page",
    "short": "One page",
    "medium": "Medium",
    "long": "Long",
}
FORMAT_LABELS = {
    "landscape": "Landscape",
    "portrait": "Portrait",
}

NOTEBOOK_ID_RE = re.compile(
    r"(?:notebook\.google\.com/notebook/|^)([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})",
    re.I,
)

OPEN_NOTEBOOK = r"""
    await page.goto(cfg.notebookUrl, { waitUntil: 'domcontentloaded' });
    await page.waitForTimeout(2000);
    if (/google\.com\/sorry/.test(page.url())) {
      return { ok: false, blocked: true, reason: 'Google unusual-traffic check; clear it in the browser', url: page.url() };
    }
    if (new RegExp(cfg.loginUrl, 'i').test(page.url())) {
      return { ok: false, reason: 'Gemini Notebook login required (aao web login gemini-notebook)', url: page.url() };
    }
"""

START_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open the notebook';
  try {
""" + OPEN_NOTEBOOK + r"""
    stage = 'Open the Comics studio dialog';
    const comics = page.getByRole('button', { name: 'Comics', exact: true });
    await comics.waitFor({ timeout: 30000 });
    await comics.click();
    const dialog = page.getByRole('dialog', { name: /Customise comic/i });
    await dialog.waitFor({ timeout: 15000 });

    async function chooseDropdown(sectionLabel, value) {
      if (!value) return;
      const trigger = dialog.getByRole('button', { name: new RegExp('^' + sectionLabel + '\\b', 'i') });
      await trigger.click();
      const pick = page.getByRole('option', { name: new RegExp('^' + value + '$', 'i') })
        .or(page.getByRole('menuitem', { name: new RegExp('^' + value + '$', 'i') }));
      await pick.first().click({ timeout: 10000 });
    }

    if (cfg.styleLabel) {
      stage = 'Choose comic style';
      await dialog.getByRole('radio', { name: new RegExp(cfg.styleLabel, 'i') }).click();
    }
    if (cfg.formatLabel) {
      stage = 'Choose comic format';
      await chooseDropdown('Format', cfg.formatLabel);
    }
    if (cfg.lengthLabel) {
      stage = 'Choose comic length';
      await chooseDropdown('Length', cfg.lengthLabel);
    }
    if (cfg.prompt) {
      stage = 'Enter comic outline';
      await dialog.getByRole('textbox', { name: /Describe the comic/i }).fill(cfg.prompt);
    }

    const readyPattern = /based on \d+ source/i;
    const generatingPattern = /Generating comic/i;
    const readyCountBefore = await page.getByRole('button', { name: readyPattern }).filter({ hasNotText: generatingPattern }).count();
    const generatingCountBefore = await page.getByRole('button', { name: generatingPattern }).count();

    stage = 'Start comic generation';
    await dialog.getByRole('button', { name: 'Generate now' }).click();
    await dialog.waitFor({ state: 'hidden', timeout: 60000 }).catch(() => {});
    const generating = page.getByRole('button', { name: generatingPattern });
    await generating.first().waitFor({ timeout: 60000 });
    return {
      ok: true,
      status: 'generating',
      readyCountBefore,
      generatingCountBefore,
      url: page.url(),
    };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""

STATUS_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  try {
""" + OPEN_NOTEBOOK + r"""
    const readyPattern = /based on \d+ source/i;
    const generatingPattern = /Generating comic/i;
    const ready = page.getByRole('button', { name: readyPattern }).filter({ hasNotText: generatingPattern });
    const readyCount = await ready.count();
    const generatingCount = await page.getByRole('button', { name: generatingPattern }).count();
    let status = 'unknown';
    if (readyCount > cfg.readyCountBefore) {
      status = 'ready';
    } else if (generatingCount > cfg.generatingCountBefore || generatingCount > 0) {
      status = 'generating';
    }
    return { ok: true, status, readyCount, generatingCount, url: page.url() };
  } catch (error) {
    return { ok: false, reason: String(error.message).split('\n')[0], url: page.url() };
  }
}"""

DOWNLOAD_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open the notebook';
  try {
""" + OPEN_NOTEBOOK + r"""
    stage = 'Open the comic';
    const readyPattern = /based on \d+ source/i;
    const generatingPattern = /Generating comic/i;
    const ready = page.getByRole('button', { name: readyPattern }).filter({ hasNotText: generatingPattern });
    const readyCount = await ready.count();
    if (readyCount <= cfg.readyCountBefore) {
      return { ok: false, reason: 'comic is not ready yet', status: 'generating', readyCount, url: page.url() };
    }
    await ready.first().click();
    const download = page.getByRole('button', { name: /^Download(\s+PDF)?$/i }).first();
    await download.waitFor({ timeout: 120000 });

    stage = 'Download the comic PDF';
    const [file] = await Promise.all([
      page.waitForEvent('download', { timeout: 120000 }),
      download.click(),
    ]);
    const path = cfg.directory + '/' + file.suggestedFilename();
    await file.saveAs(path);
    return { ok: true, status: 'downloaded', path, files: [path], url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message).split('\n')[0], url: page.url() };
  }
}"""


def _notebook_id(notebook):
    text = notebook.strip()
    match = NOTEBOOK_ID_RE.search(text)
    if not match:
        raise ValueError("web comic --notebook must be a notebook UUID or notebook.google.com/notebook/<uuid> URL")
    return match.group(1)


def _notebook_url(notebook):
    return f"https://notebook.google.com/notebook/{_notebook_id(notebook)}"


def _label(options, key):
    if key is None:
        return None
    name = key.strip().lower().replace("-", "_")
    if name not in options:
        allowed = ", ".join(sorted({k for k in options if k != "watercolor"}))
        raise ValueError(f"Unknown value {key!r}; use one of: {allowed}")
    return options[name]


def _job_path(job_id):
    return COMICS_DIR / f"{job_id}.json"


def load_job(job_id):
    path = _job_path(job_id)
    if not path.is_file():
        raise ValueError(f"no comic job {job_id!r}")
    return json.loads(path.read_text(encoding="utf-8"))


def save_job(job):
    write_json(_job_path(job["id"]), job)


def list_jobs():
    if not COMICS_DIR.is_dir():
        return []
    jobs = []
    for path in sorted(COMICS_DIR.glob("*.json"), key=lambda p: p.stat().st_mtime, reverse=True):
        try:
            jobs.append(json.loads(path.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            continue
    return jobs


def _base_cfg(notebook_url, **extra):
    return {"notebookUrl": notebook_url, "loginUrl": web.LOGIN_URL, **extra}


def _run_script(script, cfg, timeout_s=180):
    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "reason": error}
    try:
        return web.run_script(TARGET, script.replace("__CFG__", json.dumps(cfg), 1), timeout_s)
    finally:
        web.release(TARGET)


def start_comic(notebook, *, prompt="", style=None, length=None, format=None):
    notebook_url = _notebook_url(notebook)
    cfg = _base_cfg(
        notebook_url,
        prompt=(prompt or "").strip(),
        styleLabel=_label(STYLE_LABELS, style),
        lengthLabel=_label(LENGTH_LABELS, length),
        formatLabel=_label(FORMAT_LABELS, format),
    )
    result = _run_script(START_SCRIPT, cfg, timeout_s=180)
    if not result.get("ok"):
        return result

    job_id = uuid4().hex[:12]
    now = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    job = {
        "schema": JOB_SCHEMA,
        "id": job_id,
        "notebook_id": _notebook_id(notebook),
        "notebook_url": notebook_url,
        "status": "generating",
        "started_at": now,
        "ready_count_before": result["readyCountBefore"],
        "generating_count_before": result["generatingCountBefore"],
        "prompt": cfg["prompt"],
        "style": style,
        "comic_length": length,
        "format": format,
        "url": result.get("url"),
    }
    save_job(job)
    return {"ok": True, "status": "generating", "job": job_id, "notebook": job["notebook_id"], "url": job.get("url")}


def check_comic(job_id):
    job = load_job(job_id)
    if job.get("status") == "downloaded":
        return {
            "ok": True,
            "status": "downloaded",
            "job": job_id,
            "files": job.get("files") or [],
            "url": job.get("url"),
        }
    cfg = _base_cfg(
        job["notebook_url"],
        readyCountBefore=job["ready_count_before"],
        generatingCountBefore=job["generating_count_before"],
    )
    result = _run_script(STATUS_SCRIPT, cfg, timeout_s=120)
    if not result.get("ok"):
        return {**result, "job": job_id}

    status = result.get("status") or "unknown"
    job["status"] = status
    job["ready_count"] = result.get("readyCount")
    job["generating_count"] = result.get("generatingCount")
    job["url"] = result.get("url") or job.get("url")
    job["checked_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    save_job(job)
    return {
        "ok": True,
        "status": status,
        "job": job_id,
        "notebook": job["notebook_id"],
        "ready_count": result.get("readyCount"),
        "generating_count": result.get("generatingCount"),
        "url": job.get("url"),
    }


def download_comic(job_id, directory):
    job = load_job(job_id)
    if job.get("status") == "downloaded" and job.get("files"):
        files = job["files"]
        return {"ok": True, "status": "downloaded", "job": job_id, "files": files, "path": files[0]}

    directory = Path(directory).resolve()
    directory.mkdir(parents=True, exist_ok=True)
    cfg = _base_cfg(
        job["notebook_url"],
        readyCountBefore=job["ready_count_before"],
        directory=directory.as_posix(),
    )
    result = _run_script(DOWNLOAD_SCRIPT, cfg, timeout_s=300)
    if not result.get("ok"):
        return {**result, "job": job_id}

    files = result.get("files") or ([result["path"]] if result.get("path") else [])
    job["status"] = "downloaded"
    job["files"] = files
    job["download_dir"] = str(directory)
    job["downloaded_at"] = datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")
    job["url"] = result.get("url") or job.get("url")
    save_job(job)
    return {"ok": True, "status": "downloaded", "job": job_id, "files": files, "path": files[0] if files else None}


def wait_comic(job_id, directory, timeout_s=1200, *, poll_s=30, download=True):
    deadline = time.time() + timeout_s
    last = None
    while time.time() < deadline:
        last = check_comic(job_id)
        if not last.get("ok"):
            return last
        if last.get("status") == "downloaded":
            return last
        if last.get("status") == "ready":
            if download:
                return download_comic(job_id, directory)
            return last
        if last.get("status") == "unknown":
            return {**last, "ok": False, "reason": "comic generation status unknown (stopped or failed in the UI)"}
        time.sleep(min(poll_s, max(5, deadline - time.time())))
    result = last or check_comic(job_id)
    return {
        **result,
        "ok": False,
        "reason": f"timed out after {timeout_s}s waiting for the comic",
        "status": result.get("status", "generating"),
    }