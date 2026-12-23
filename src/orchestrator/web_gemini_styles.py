"""List, inspect, create, edit, and delete Gemini Nano Banana 3 custom styles (`https://gemini.google.com/library`)."""

import json
import re
from pathlib import Path

from orchestrator import web
from orchestrator.media_references import IMAGE_FILES, validate_image_reference

TARGET = "gemini"
LIBRARY_URL = "https://gemini.google.com/library"
STYLE_URL_PREFIX = "https://gemini.google.com/library/styles/"
GUIDELINE_EXTENSIONS = (".md", ".markdown", ".txt")
FONT_SLOTS = ("headlines", "paragraphs", "accent")

_UUID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$", re.I)
_HEX_RE = re.compile(r"^#?[0-9a-f]{6}$", re.I)

_COMMON_JS = r"""
function checkBlocked(loginUrl) {
  if (/google\.com\/sorry/i.test(location.href)) {
    return { ok: false, blocked: true, reason: 'Google is showing its "unusual traffic" check (a CAPTCHA); a human must clear it in the browser', url: location.href };
  }
  if (new RegExp(loginUrl, 'i').test(location.href)) {
    return { ok: false, loggedIn: false, reason: 'Gemini login required', url: location.href };
  }
  return null;
}

function readLibraryCards() {
  return [...document.querySelectorAll('a[href^="/library/styles/"]')].map((a, i) => {
    const href = a.getAttribute('href') || '';
    const id = href.replace(/^\/library\/styles\//, '').split(/[?#]/)[0];
    const name = (a.getAttribute('aria-label') || '').trim() || 'Untitled style';
    const lines = (a.innerText || '').split('\n').map(s => s.trim()).filter(Boolean);
    const handle = lines.find(l => l.startsWith('@')) || '';
    return { index: i + 1, id, name, handle, url: 'https://gemini.google.com' + href };
  });
}

function matchStyleCard(cards, query) {
  const q = String(query || '').trim();
  if (!q) return null;
  const qLower = q.toLowerCase();
  const qHandle = qLower.startsWith('@') ? qLower : '@' + qLower;
  return cards.find(c => c.id.toLowerCase() === qLower)
    || cards.find(c => c.handle.toLowerCase() === qHandle)
    || cards.find(c => c.name.toLowerCase() === qLower)
    || cards.find(c => c.name.toLowerCase().includes(qLower) || c.handle.toLowerCase().includes(qLower))
    || null;
}
"""

LIST_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open Gemini Library';
  try {
    __COMMON__
    await page.goto(cfg.libraryUrl, { waitUntil: 'domcontentloaded' });
    const blocked = await page.evaluate(cfg.loginUrl ? `(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})` : 'null');
    if (blocked) return blocked;
    await page.locator('declared-route-island-page h2').first().waitFor({ timeout: 25000 });
    await page.waitForTimeout(1500);
    stage = 'Read Gemini Styles';
    const styles = await page.evaluate(`(${readLibraryCards.toString()})()`);
    return { ok: true, url: page.url(), styles };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message || error).split('\n')[0], url: page.url() };
  }
}"""

GET_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open Gemini Style';
  try {
    __COMMON__
    let targetUrl = cfg.directUrl;
    if (!targetUrl) {
      await page.goto(cfg.libraryUrl, { waitUntil: 'domcontentloaded' });
      const blocked = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
      if (blocked) return blocked;
      await page.locator('declared-route-island-page h2').first().waitFor({ timeout: 25000 });
      await page.waitForTimeout(1500);
      const cards = await page.evaluate(`(${readLibraryCards.toString()})()`);
      const match = matchStyleCard(cards, cfg.style);
      if (!match) return { ok: false, reason: `Style not found: ${cfg.style}`, url: page.url() };
      targetUrl = match.url;
    }
    await page.goto(targetUrl, { waitUntil: 'domcontentloaded' });
    const blocked2 = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
    if (blocked2) return blocked2;
    await page.locator('button[aria-label^="Edit style name"]').first().waitFor({ timeout: 20000 });
    await page.waitForTimeout(800);
    stage = 'Read Gemini Style details';
    const details = await page.evaluate(() => {
      const nameBtn = document.querySelector('button[aria-label^="Edit style name"]');
      const name = (nameBtn?.innerText || '').trim();
      const bodyText = (document.querySelector('main') || document.body).innerText || '';
      const handleMatch = bodyText.match(/@[a-z0-9_.-]+/i);
      const hexMatches = [...new Set((bodyText.match(/#[0-9A-Fa-f]{6}\b/g) || []).map(h => h.toUpperCase()))];
      const refImgs = document.querySelectorAll('.style-references img, [class*="style-reference"] img').length;
      const assetImgs = document.querySelectorAll('.elements-well img, [class*="elements-well"] img').length;
      return {
        name,
        handle: handleMatch ? handleMatch[0] : '',
        colours: hexMatches,
        referencesCount: refImgs,
        assetsCount: assetImgs,
        textPreview: bodyText.slice(0, 1500),
      };
    });
    const id = page.url().split('/library/styles/')[1]?.split(/[?#]/)[0] || '';
    return { ok: true, id, url: page.url(), ...details };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message || error).split('\n')[0], url: page.url() };
  }
}"""

SAVE_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = cfg.create ? 'Create Gemini Style' : 'Open Gemini Style';
  try {
    __COMMON__
    if (cfg.create) {
      await page.goto(cfg.libraryUrl, { waitUntil: 'domcontentloaded' });
      const blocked = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
      if (blocked) return blocked;
      await page.locator('declared-route-island-page h2').first().waitFor({ timeout: 25000 });
      await page.waitForTimeout(1200);
      await page.getByRole('button', { name: 'Create a reusable style for your designs' }).click();
      await page.waitForURL(/\/library\/styles\/[0-9a-f-]+/i, { timeout: 20000 }).catch(() => {});
    } else {
      let targetUrl = cfg.directUrl;
      if (!targetUrl) {
        await page.goto(cfg.libraryUrl, { waitUntil: 'domcontentloaded' });
        const blocked = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
        if (blocked) return blocked;
        await page.locator('declared-route-island-page h2').first().waitFor({ timeout: 25000 });
        await page.waitForTimeout(1200);
        const cards = await page.evaluate(`(${readLibraryCards.toString()})()`);
        const match = matchStyleCard(cards, cfg.style);
        if (!match) return { ok: false, reason: `Style not found: ${cfg.style}`, url: page.url() };
        targetUrl = match.url;
      }
      await page.goto(targetUrl, { waitUntil: 'domcontentloaded' });
    }

    const blocked2 = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
    if (blocked2) return blocked2;
    await page.locator('button[aria-label^="Edit style name"]').first().waitFor({ timeout: 20000 });
    await page.waitForTimeout(800);

    const closeDialog = async () => {
      const btn = page.locator('mat-dialog-container button').filter({ hasText: /^(Save|Done|Close)$/i }).last();
      if (await btn.isVisible().catch(() => false)) {
        await btn.click();
        await page.waitForTimeout(500);
      } else {
        await page.keyboard.press('Escape');
        await page.waitForTimeout(400);
      }
    };

    if (cfg.name) {
      stage = 'Set style name';
      await page.locator('button[aria-label^="Edit style name"]').first().click();
      await page.waitForTimeout(400);
      const input = page.locator('mat-dialog-container input[placeholder="Style name"]').first();
      await input.fill(cfg.name);
      await page.waitForTimeout(200);
      await closeDialog();
    }

    if (cfg.clearReferences) {
      stage = 'Clear style references';
      for (let i = 0; i < 20; i++) {
        const rm = page.locator('.style-references button[aria-label*="Remove" i], .style-references button[aria-label*="Delete" i]').first();
        if (!(await rm.isVisible().catch(() => false))) break;
        await rm.click({ force: true });
        await page.waitForTimeout(300);
      }
    }

    if (cfg.references.length) {
      stage = 'Upload style references';
      await page.locator('input.style-references__file-input').first().setInputFiles(cfg.references);
      await page.waitForTimeout(2000);
    }

    if (cfg.clearAssets) {
      stage = 'Clear style assets';
      for (let i = 0; i < 20; i++) {
        const rm = page.locator('.elements-well button[aria-label*="Remove" i], .elements-well button[aria-label*="Delete" i]').first();
        if (!(await rm.isVisible().catch(() => false))) break;
        await rm.click({ force: true });
        await page.waitForTimeout(300);
      }
    }

    if (cfg.assets.length) {
      stage = 'Upload style assets';
      await page.locator('input.elements-well__file-input').first().setInputFiles(cfg.assets);
      await page.waitForTimeout(2000);
    }

    if (cfg.guidelinesFile) {
      stage = 'Upload guidelines Markdown';
      await page.locator('input.guidelines-markdown-input').first().setInputFiles(cfg.guidelinesFile);
      await page.waitForTimeout(1200);
    } else if (cfg.guidelines !== null) {
      stage = 'Set style guidelines';
      await page.locator('button[aria-label="Edit guidelines"]').click();
      await page.waitForTimeout(400);
      await page.getByRole('menuitem', { name: 'Enter manually' }).or(page.getByText('Enter manually')).first().click();
      await page.waitForTimeout(500);
      const box = page.locator('mat-dialog-container [aria-label="Style guidelines"]').first();
      await box.fill(cfg.guidelines);
      await page.waitForTimeout(200);
      await closeDialog();
    }

    if (cfg.clearColours || cfg.colours.length) {
      stage = 'Update style colours';
      await page.locator('button[aria-label="Edit colours"]').click();
      await page.waitForTimeout(500);
      if (cfg.clearColours) {
        for (let i = 0; i < 20; i++) {
          const rm = page.locator('mat-dialog-container button[aria-label*="Remove" i], mat-dialog-container button[aria-label*="Delete" i]').first();
          if (!(await rm.isVisible().catch(() => false))) break;
          await rm.click({ force: true });
          await page.waitForTimeout(250);
        }
      }
      for (const hex of cfg.colours) {
        const hexInput = page.locator('mat-dialog-container input[aria-label="Hex colour value"]').first();
        await hexInput.fill(hex);
        await page.waitForTimeout(150);
        await page.locator('mat-dialog-container button[aria-label="Add colour"]').click();
        await page.waitForTimeout(300);
      }
      await closeDialog();
    }

    const fontEntries = Object.entries(cfg.fonts || {});
    if (cfg.clearFonts || (cfg.removeFonts && cfg.removeFonts.length) || fontEntries.length) {
      stage = 'Update style fonts';
      await page.locator('button[aria-label="Edit fonts"]').click();
      await page.waitForTimeout(500);
      const toRemove = cfg.clearFonts ? ['headlines', 'paragraphs', 'accent'] : (cfg.removeFonts || []);
      for (const slot of toRemove) {
        const rm = page.locator(`mat-dialog-container button[aria-label="Remove ${slot} font"]`).first();
        if (await rm.isVisible().catch(() => false)) {
          await rm.click();
          await page.waitForTimeout(300);
        }
      }
      for (const [slot, fontName] of fontEntries) {
        const addBtn = page.locator(`mat-dialog-container button[aria-label="Add ${slot} font"]`).first();
        const toggleBtn = page.locator(`mat-dialog-container button[aria-label="Toggle ${slot} font drop-down"]`).first();
        if (await addBtn.isVisible().catch(() => false)) {
          await addBtn.click();
        } else {
          await toggleBtn.click();
        }
        await page.waitForTimeout(500);
        const escaped = fontName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
        const option = page.locator('.cdk-overlay-pane [role="option"]').filter({ hasText: new RegExp('^' + escaped + '$', 'i') }).first();
        if (!(await option.isVisible().catch(() => false))) {
          await option.scrollIntoViewIfNeeded().catch(() => {});
        }
        if (!(await option.isVisible().catch(() => false))) {
          await page.keyboard.press('Escape');
          await closeDialog();
          return { ok: false, reason: `Font not found for ${slot}: ${fontName}`, url: page.url() };
        }
        await option.click();
        await page.waitForTimeout(350);
      }
      await closeDialog();
    }

    const id = page.url().split('/library/styles/')[1]?.split(/[?#]/)[0] || '';
    const finalName = (await page.locator('button[aria-label^="Edit style name"]').first().innerText()).trim();
    return { ok: true, id, name: finalName, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message || error).split('\n')[0], url: page.url() };
  }
}"""

DELETE_SCRIPT = r"""async page => {
  const cfg = __CFG__;
  let stage = 'Open Gemini Library';
  try {
    __COMMON__
    await page.goto(cfg.libraryUrl, { waitUntil: 'domcontentloaded' });
    const blocked = await page.evaluate(`(${checkBlocked.toString()})(${JSON.stringify(cfg.loginUrl)})`);
    if (blocked) return blocked;
    await page.locator('declared-route-island-page h2').first().waitFor({ timeout: 25000 });
    await page.waitForTimeout(1500);
    const cards = await page.evaluate(`(${readLibraryCards.toString()})()`);
    const match = matchStyleCard(cards, cfg.style);
    if (!match) return { ok: false, reason: `Style not found: ${cfg.style}`, url: page.url() };
    stage = 'Delete Gemini Style';
    const moreBtn = page.locator(`a[href="/library/styles/${match.id}"]`).locator('..').locator('button[aria-label^="More options"]').first();
    await moreBtn.click({ force: true });
    await page.waitForTimeout(400);
    await page.getByRole('menuitem', { name: /Delete/i }).or(page.getByText(/^Delete$/i)).first().click({ force: true });
    await page.waitForTimeout(500);
    const confirm = page.locator('mat-dialog-container button, [role=dialog] button').filter({ hasText: /Delete|Confirm|Yes/i }).last();
    if (await confirm.isVisible().catch(() => false)) {
      await confirm.click({ force: true });
      await page.waitForTimeout(800);
    }
    return { ok: true, deleted: match, url: page.url() };
  } catch (error) {
    return { ok: false, reason: stage + ': ' + String(error.message || error).split('\n')[0], url: page.url() };
  }
}"""


def normalize_hex_colour(value):
    """Validate and normalize a 6-digit hex colour string to '#RRGGBB'."""
    text = str(value or "").strip()
    if not _HEX_RE.match(text):
        raise ValueError(f"Invalid hex colour {value!r}; expected #RRGGBB")
    return ("#" + text.lstrip("#")).upper()


def _extract_style_url(style):
    text = str(style or "").strip()
    if not text:
        raise ValueError("Style ID, @handle, or name is required")
    if text.startswith(STYLE_URL_PREFIX):
        return text
    if _UUID_RE.match(text):
        return STYLE_URL_PREFIX + text
    return None


def _validate_image_files(paths, label):
    resolved = []
    for raw in paths:
        path = Path(raw).expanduser().resolve()
        if not path.is_file():
            raise ValueError(f"{label} image file not found: {path}")
        with path.open("rb") as fh:
            validate_image_reference(IMAGE_FILES.get(path.suffix.lower()), fh.read(12), path.stat().st_size)
        resolved.append(path.as_posix())
    return resolved


def _validate_guidelines_file(path_str):
    path = Path(path_str).expanduser().resolve()
    if not path.is_file():
        raise ValueError(f"Guidelines file not found: {path}")
    if path.suffix.lower() not in GUIDELINE_EXTENSIONS:
        raise ValueError(f"Guidelines file must be .md, .markdown, or .txt: {path}")
    return path.as_posix()


def _render_script(template, cfg):
    return (template
            .replace("__COMMON__", _COMMON_JS, 1)
            .replace("__CFG__", json.dumps(cfg), 1))


def list_styles(timeout_s=60):
    """List saved custom styles from Gemini Library."""
    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "target": TARGET, "reason": error}
    try:
        cfg = {"libraryUrl": LIBRARY_URL, "loginUrl": web.LOGIN_URL}
        result = web.run_script(TARGET, _render_script(LIST_SCRIPT, cfg), timeout_s)
        return {"target": TARGET, **result}
    finally:
        web.release(TARGET)


def get_style(style, timeout_s=60):
    """Read details of a single Gemini custom style by UUID, URL, @handle, or name."""
    direct_url = _extract_style_url(style)
    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "target": TARGET, "reason": error}
    try:
        cfg = {"libraryUrl": LIBRARY_URL, "loginUrl": web.LOGIN_URL,
               "style": str(style).strip(), "directUrl": direct_url}
        result = web.run_script(TARGET, _render_script(GET_SCRIPT, cfg), timeout_s)
        return {"target": TARGET, **result}
    finally:
        web.release(TARGET)


def _save_style(*, create, style=None, name=None, references=(), assets=(),
                guidelines=None, guidelines_file=None, colours=(),
                headline_font=None, paragraph_font=None, accent_font=None,
                clear_references=False, clear_assets=False, clear_colours=False,
                remove_fonts=(), clear_fonts=False, timeout_s=120):
    if guidelines is not None and guidelines_file is not None:
        raise ValueError("Use either --guidelines or --guidelines-file, not both")
    direct_url = None if create else _extract_style_url(style)
    ref_paths = _validate_image_files(references, "Reference")
    asset_paths = _validate_image_files(assets, "Asset")
    guide_file = _validate_guidelines_file(guidelines_file) if guidelines_file else None
    hex_colours = [normalize_hex_colour(c) for c in colours]
    fonts = {}
    for slot, val in (("headlines", headline_font), ("paragraphs", paragraph_font), ("accent", accent_font)):
        if val is not None:
            text = str(val).strip()
            if not text:
                raise ValueError(f"Font name for {slot} cannot be empty")
            fonts[slot] = text
    bad_slots = [s for s in remove_fonts if s not in FONT_SLOTS]
    if bad_slots:
        raise ValueError(f"Unknown font slot(s): {', '.join(bad_slots)}")

    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "target": TARGET, "reason": error}
    try:
        cfg = {
            "create": create,
            "libraryUrl": LIBRARY_URL,
            "loginUrl": web.LOGIN_URL,
            "style": None if style is None else str(style).strip(),
            "directUrl": direct_url,
            "name": None if name is None else str(name).strip(),
            "references": ref_paths,
            "assets": asset_paths,
            "guidelines": guidelines,
            "guidelinesFile": guide_file,
            "colours": hex_colours,
            "fonts": fonts,
            "clearReferences": bool(clear_references),
            "clearAssets": bool(clear_assets),
            "clearColours": bool(clear_colours),
            "removeFonts": list(remove_fonts),
            "clearFonts": bool(clear_fonts),
        }
        result = web.run_script(TARGET, _render_script(SAVE_SCRIPT, cfg), timeout_s)
        return {"target": TARGET, **result}
    finally:
        web.release(TARGET)


def add_style(**kwargs):
    """Create a new Gemini custom style and configure any provided fields."""
    return _save_style(create=True, **kwargs)


def edit_style(style, **kwargs):
    """Edit an existing Gemini custom style (resolved by UUID, URL, @handle, or name)."""
    return _save_style(create=False, style=style, **kwargs)


def delete_style(style, timeout_s=60):
    """Delete a Gemini custom style by UUID, URL, @handle, or name."""
    if not str(style or "").strip():
        raise ValueError("Style ID, @handle, or name is required")
    ok, _, error = web.open_target(TARGET)
    if not ok:
        return {"ok": False, "target": TARGET, "reason": error}
    try:
        cfg = {"libraryUrl": LIBRARY_URL, "loginUrl": web.LOGIN_URL, "style": str(style).strip()}
        result = web.run_script(TARGET, _render_script(DELETE_SCRIPT, cfg), timeout_s)
        return {"target": TARGET, **result}
    finally:
        web.release(TARGET)
