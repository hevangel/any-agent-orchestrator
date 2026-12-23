import base64
import json

import pytest

from orchestrator import cli, web, web_gemini_styles

PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _extract_cfg(script):
    return json.loads(script.split("const cfg = ")[1].split(";\n", 1)[0])


def test_web_style_gemini_list_and_get(monkeypatch, capsys):
    monkeypatch.setattr(web, "open_target", lambda target: (True, "", ""))
    monkeypatch.setattr(web, "release", lambda target: None)

    def run_script(target, script, timeout):
        assert target == "gemini"
        cfg = _extract_cfg(script)
        if "style" in cfg:
            assert cfg["style"] == "@mybrand"
            return {
                "ok": True,
                "id": "11111111-2222-3333-4444-555555555555",
                "url": "https://gemini.google.com/library/styles/11111111-2222-3333-4444-555555555555",
                "name": "My Brand",
                "handle": "@mybrand",
                "colours": ["#1A73E8"],
                "referencesCount": 1,
                "assetsCount": 2,
            }
        return {
            "ok": True,
            "url": "https://gemini.google.com/library",
            "styles": [
                {
                    "index": 1,
                    "id": "11111111-2222-3333-4444-555555555555",
                    "name": "My Brand",
                    "handle": "@mybrand",
                    "url": "https://gemini.google.com/library/styles/11111111-2222-3333-4444-555555555555",
                }
            ],
        }

    monkeypatch.setattr(web, "run_script", run_script)

    assert cli.main(["web", "style", "gemini", "list", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["styles"][0]["handle"] == "@mybrand"

    assert cli.main(["web", "style", "gemini"]) == 0
    text_out = capsys.readouterr().out
    assert "My Brand" in text_out
    assert "@mybrand" in text_out

    assert cli.main(["web", "style", "gemini", "get", "@mybrand", "--json"]) == 0
    detail = json.loads(capsys.readouterr().out)
    assert detail["colours"] == ["#1A73E8"]
    assert detail["assetsCount"] == 2


def test_web_style_gemini_add_and_edit(tmp_path, monkeypatch, capsys):
    ref_img = tmp_path / "ref.png"
    asset_img = tmp_path / "logo.png"
    guide_md = tmp_path / "guide.md"
    ref_img.write_bytes(PNG_BYTES)
    asset_img.write_bytes(PNG_BYTES)
    guide_md.write_text("# Brand\nUse bold headings.", encoding="utf-8")

    monkeypatch.setattr(web, "open_target", lambda target: (True, "", ""))
    monkeypatch.setattr(web, "release", lambda target: None)
    seen = []

    def run_script(target, script, timeout):
        assert target == "gemini"
        cfg = _extract_cfg(script)
        seen.append(cfg)
        return {
            "ok": True,
            "id": "11111111-2222-3333-4444-555555555555",
            "name": cfg.get("name") or "My Brand",
            "url": "https://gemini.google.com/library/styles/11111111-2222-3333-4444-555555555555",
        }

    monkeypatch.setattr(web, "run_script", run_script)

    assert cli.main([
        "web", "style", "gemini", "add",
        "--name", "My Brand",
        "--reference", str(ref_img),
        "--asset", str(asset_img),
        "--guidelines", "Crisp lines",
        "--colour", "1a73e8",
        "--color", "#FF5500",
        "--headline-font", "Roboto",
        "--body-font", "Inter",
        "--accent-font", "Lora",
        "--json",
    ]) == 0
    add_res = json.loads(capsys.readouterr().out)
    assert add_res["ok"] is True
    assert seen[0]["create"] is True
    assert seen[0]["colours"] == ["#1A73E8", "#FF5500"]
    assert seen[0]["fonts"] == {"headlines": "Roboto", "paragraphs": "Inter", "accent": "Lora"}
    assert seen[0]["references"] == [ref_img.resolve().as_posix()]
    assert seen[0]["assets"] == [asset_img.resolve().as_posix()]

    assert cli.main([
        "web", "style", "gemini", "edit", "11111111-2222-3333-4444-555555555555",
        "--guidelines-file", str(guide_md),
        "--clear-colours",
        "--remove-font", "accent",
        "--json",
    ]) == 0
    edit_res = json.loads(capsys.readouterr().out)
    assert edit_res["ok"] is True
    assert seen[1]["create"] is False
    assert seen[1]["directUrl"] == "https://gemini.google.com/library/styles/11111111-2222-3333-4444-555555555555"
    assert seen[1]["guidelinesFile"] == guide_md.resolve().as_posix()
    assert seen[1]["clearColours"] is True
    assert seen[1]["removeFonts"] == ["accent"]


def test_web_style_gemini_validation_and_delete(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(web, "open_target", lambda *a, **kw: pytest.fail("browser opened"))

    assert cli.main(["web", "style", "grok"]) == 1
    assert "Use aao web style gemini" in capsys.readouterr().err

    assert cli.main(["web", "style", "gemini", "add", "--colour", "not-hex", "--json"]) == 1
    assert "Invalid hex colour" in json.loads(capsys.readouterr().out)["reason"]

    assert cli.main(["web", "style", "gemini", "delete", "@mybrand", "--json"]) == 1
    assert "--yes" in json.loads(capsys.readouterr().out)["reason"]

    bad_guide = tmp_path / "guide.pdf"
    bad_guide.write_bytes(b"%PDF")
    assert cli.main(["web", "style", "gemini", "add", "--guidelines-file", str(bad_guide), "--json"]) == 1
    assert ".md" in json.loads(capsys.readouterr().out)["reason"]

    assert web_gemini_styles.normalize_hex_colour("abc123") == "#ABC123"
