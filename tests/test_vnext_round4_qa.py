"""Gemini round-4 regression tests: env security + runner bypasses."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from avc.qa_acceptance import (  # noqa: E402
    _check_chrome, _check_cli, _check_micro_saas, _check_obsidian,
    _check_short_video, _check_web, _run, assertion_met,
)

ENTRY = {"capability": "compute total", "acceptance_test": "enter 'hello' and click",
         "expected_result": "shows 'hello-result'", "verification_method": "execute"}


def test_run_env_allowlist_excludes_secrets(monkeypatch, tmp_path):
    monkeypatch.setenv("POLAR_ACCESS_TOKEN", "sekrit-polar")
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "sekrit-tg")
    monkeypatch.setenv("GEMINI_API_KEY", "sekrit-llm")
    rc, out, _ = _run([sys.executable, "-c",
                       "import os,json;print(json.dumps(dict(os.environ)))"],
                      cwd=tmp_path, timeout=10)
    assert rc == 0
    env = json.loads(out)
    assert "sekrit" not in out
    for k in ("POLAR_ACCESS_TOKEN", "TELEGRAM_BOT_TOKEN", "GEMINI_API_KEY"):
        assert k not in env
    assert env["AVC_ACCEPTANCE_QA"] == "1" and env["PYTHONNOUSERSITE"] == "1"
    assert env["HOME"] != os.path.expanduser("~")


def test_assertion_word_boundaries():
    ok, _ = assertion_met("shows 'cat'", "", "concatenate strings")
    assert not ok
    ok, _ = assertion_met("shows 'cat'", "", "the cat sat")
    assert ok


def test_mcp_only_id3_result_counts(tmp_path):
    (tmp_path / "server.py").write_text(
        "import sys,json\n"
        "for line in sys.stdin:\n"
        " m=json.loads(line)\n"
        " if m.get('id')==2: print(json.dumps({'jsonrpc':'2.0','id':2,'result':"
        "{'tools':[{'name':'hello-result'}]}}),flush=True)\n"
        " if m.get('id')==3: print(json.dumps({'jsonrpc':'2.0','id':3,'result':"
        "{'content':[{'type':'text','text':'unrelated'}]}}),flush=True)\n")
    res = _check_cli(tmp_path, dict(ENTRY), timeout=10, mcp=True)
    assert res["status"] == "failed"  # tool name in tools/list must not pass


def test_mcp_error_result_fails(tmp_path):
    (tmp_path / "server.py").write_text(
        "import sys,json\n"
        "for line in sys.stdin:\n"
        " m=json.loads(line)\n"
        " if m.get('id')==2: print(json.dumps({'jsonrpc':'2.0','id':2,'result':"
        "{'tools':[{'name':'t'}]}}),flush=True)\n"
        " if m.get('id')==3: print(json.dumps({'jsonrpc':'2.0','id':3,'result':"
        "{'isError':True,'content':[{'type':'text','text':'hello-result'}]}}),flush=True)\n")
    assert _check_cli(tmp_path, dict(ENTRY), timeout=10, mcp=True)["status"] == "failed"


def test_micro_saas_static_landing_crashing_post_fails(tmp_path):
    (tmp_path / "worker.js").write_text(
        "export default {async fetch(req){ if(req.method==='GET')"
        " return new Response('hello-result landing');"
        " return new Response('boom',{status:500}) }}")
    res = _check_micro_saas(tmp_path, dict(ENTRY), require_browser=False,
                            timeout=10, meta={})
    assert res["status"] == "failed" and "500" in res["detail"]


def test_chrome_popup_targeted_with_stubs(tmp_path):
    (tmp_path / "manifest.json").write_text(json.dumps(
        {"manifest_version": 3, "name": "x", "version": "1",
         "action": {"default_popup": "popup.html"}, "permissions": ["storage"]}))
    (tmp_path / "index.html").write_text("<html><body>wrong page</body></html>")
    (tmp_path / "popup.html").write_text(
        "<html><head></head><body><input id='q'><button id='b'>Go</button>"
        "<div id='out'></div><script>"
        "document.getElementById('b').addEventListener('click',()=>{"
        "chrome.storage.local.set({x:1},()=>{"
        "document.getElementById('out').textContent="
        "document.getElementById('q').value+'-result'})})</script></body></html>")
    res = _check_chrome(tmp_path, dict(ENTRY), require_browser=False,
                        timeout=10, meta={})
    assert res["status"] == "passed", res


def test_obsidian_command_id_not_observed(tmp_path):
    (tmp_path / "main.js").write_text(
        "const {Plugin}=require('obsidian');"
        "class P extends Plugin{async onload(){this.addCommand("
        "{id:'hello-result',name:'x',callback:()=>{}})}}"
        "module.exports=P;")
    res = _check_obsidian(tmp_path, dict(ENTRY), timeout=10)
    assert res["status"] == "failed"


def test_short_video_readme_not_captions(tmp_path):
    import shutil, subprocess
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                        "color=c=black:s=64x64:d=1", "-pix_fmt", "yuv420p",
                        str(tmp_path / "video.mp4")], capture_output=True, check=True)
    else:
        (tmp_path / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 2048)
    (tmp_path / "README.md").write_text("hello-result guide")
    res = _check_short_video(tmp_path, dict(ENTRY), timeout=10)
    assert res["status"] == "failed"
    (tmp_path / "captions.srt").write_text("1\n00:00:01,000 --> 00:00:02,000\nhello-result\n")
    assert _check_short_video(tmp_path, dict(ENTRY), timeout=10)["status"] == "passed"


def test_web_mixed_labelled_and_quoted_inputs(tmp_path):
    (tmp_path / "index.html").write_text(
        "<html><body><label>Bank balance <input id='bal' value='7'></label>"
        "<label for='nm'>Name</label><input id='nm'>"
        "<input id='keep' value='preset'>"
        "<button onclick='go()'>Go</button><div id='out'></div>"
        "<script>function go(){document.getElementById('out').textContent="
        "document.getElementById('nm').value+'-'+document.getElementById('bal').value"
        "+'-'+document.getElementById('keep').value}</script></body></html>")
    entry = {"capability": "greet with balance",
             "acceptance_test": "enter bank balance 12000 and name 'hello'",
             "expected_result": "shows 'hello-12000-preset'",
             "verification_method": "execute"}
    res = _check_web(tmp_path, entry, require_browser=False, timeout=10, meta={})
    assert res["status"] == "passed", res
