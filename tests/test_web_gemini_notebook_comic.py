import json

from orchestrator import cli, web, web_gemini_notebook


def test_web_comic_start_returns_job(tmp_path, monkeypatch, capsys):
    captured = {}

    def fake_start(notebook, **kwargs):
        captured["notebook"] = notebook
        captured["kwargs"] = kwargs
        return {"ok": True, "status": "generating", "job": "abc123job456", "notebook": "aab5e257-a18b-4dcb-8cdf-28b6da536590"}

    monkeypatch.setattr(web_gemini_notebook, "start_comic", fake_start)
    notebook_id = "aab5e257-a18b-4dcb-8cdf-28b6da536590"
    assert cli.main([
        "web", "comic", "gemini-notebook",
        "--notebook", notebook_id,
        "--prompt", "Explain deficits for beginners",
        "--style", "kawaii",
        "--comic-length", "medium",
        "--format", "landscape",
        "--json",
    ]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert payload["job"] == "abc123job456"
    assert payload["status"] == "generating"
    assert captured["notebook"] == notebook_id
    assert captured["kwargs"] == {
        "prompt": "Explain deficits for beginners",
        "style": "kawaii",
        "length": "medium",
        "format": "landscape",
    }


def test_web_comic_status_by_job(monkeypatch, capsys):
    monkeypatch.setattr(web_gemini_notebook, "check_comic", lambda job_id: {
        "ok": True, "status": "generating", "job": job_id, "notebook": "nb-1",
    })
    assert cli.main(["web", "comic", "gemini-notebook", "--job", "deadbeef0001", "--json"]) == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "generating"


def test_web_comic_start_script_cfg(monkeypatch, tmp_path):
    monkeypatch.setattr(web, "open_target", lambda target: (True, "", ""))
    monkeypatch.setattr(web, "release", lambda target: None)
    monkeypatch.setattr(web_gemini_notebook, "COMICS_DIR", tmp_path)
    runs = []

    def run_script(target, script, timeout_s):
        runs.append(timeout_s)
        marker = "const cfg = "
        cfg = json.loads(script.split(marker, 1)[1].split(";\n", 1)[0])
        if "styleLabel" in cfg:
            assert cfg["styleLabel"] == "Fantasy"
            assert "readyCountBefore" not in cfg
            return {"ok": True, "status": "generating", "readyCountBefore": 1, "generatingCountBefore": 0, "url": cfg["notebookUrl"]}
        return {"ok": True, "status": "ready", "readyCount": 2, "generatingCount": 0}

    monkeypatch.setattr(web, "run_script", run_script)
    result = web_gemini_notebook.start_comic(
        "https://notebook.google.com/notebook/aab5e257-a18b-4dcb-8cdf-28b6da536590",
        prompt="A hero's journey",
        style="fantasy",
        length="long",
        format="portrait",
    )
    assert result["ok"] is True
    assert result["job"]
    assert runs == [180]
    job = web_gemini_notebook.load_job(result["job"])
    assert job["ready_count_before"] == 1
    assert job["status"] == "generating"


def test_web_comic_requires_notebook_or_job(capsys):
    assert cli.main(["web", "comic", "gemini-notebook"]) == 1
    assert "requires --notebook" in capsys.readouterr().err