"""vNext Batch 4: executed acceptance tests, QA payload completeness, mandatory policy."""
from __future__ import annotations

import json
from pathlib import Path

from avc.qa_acceptance import assertion_met, run_acceptance_tests


def _spec(capability="adds numbers", test="enter '20' and click Add",
          expected="shows '42'"):
    return {"capability_acceptance_tests": [{
        "capability": capability, "acceptance_test": test,
        "expected_result": expected, "verification_method": "executed journey"}]}


def _web(root: Path, js: str) -> None:
    (root / "index.html").write_text(
        "<html><body><h1>Adder tool for testing workflows</h1>"
        "<label for='a'>Amount</label><input id='a'>"
        "<button id='b'>Add</button><div id='o'></div>"
        "<script src='app.js'></script></body></html>", encoding="utf-8")
    (root / "app.js").write_text(js, encoding="utf-8")


def test_scenario9_renders_but_workflow_fails_qa(tmp_path: Path) -> None:
    _web(tmp_path, "document.getElementById('b').addEventListener('click',()=>{});")
    res = run_acceptance_tests(tmp_path, _spec())
    assert res["passed"] is False
    assert "not observed" in res["entries"][0]["detail"]


def test_web_workflow_passes_with_known_input(tmp_path: Path) -> None:
    _web(tmp_path, "document.getElementById('b').addEventListener('click',()=>{"
                   "document.getElementById('o').textContent="
                   "String(Number(document.getElementById('a').value)+22)});")
    res = run_acceptance_tests(tmp_path, _spec())
    assert res["passed"] is True, res


def test_static_expected_text_is_not_a_result(tmp_path: Path) -> None:
    _web(tmp_path, "document.getElementById('b').addEventListener('click',()=>{});")
    (tmp_path / "index.html").write_text(
        (tmp_path / "index.html").read_text().replace("<div id='o'></div>", "<div id='o'>42</div>"))
    res = run_acceptance_tests(tmp_path, _spec())
    assert res["passed"] is False
    assert "static" in res["entries"][0]["detail"]


def test_persistence_verified_after_reload(tmp_path: Path) -> None:
    _web(tmp_path,
         "const o=document.getElementById('o');"
         "o.textContent=localStorage.getItem('v')||'';"
         "document.getElementById('b').addEventListener('click',()=>{"
         "localStorage.setItem('v','saved-42');o.textContent='saved-42'});")
    res = run_acceptance_tests(tmp_path, _spec(
        capability="persists value after reload",
        test="enter 'x', click Add, reload the page",
        expected="shows 'saved-42' after reload"))
    assert res["passed"] is True, res
    assert "after reload" in res["entries"][0]["detail"]


def test_invalid_input_error_state(tmp_path: Path) -> None:
    _web(tmp_path,
         "document.getElementById('b').addEventListener('click',()=>{"
         "const v=document.getElementById('a').value;"
         "document.getElementById('o').textContent=v?'ok':'error: amount required'});")
    res = run_acceptance_tests(tmp_path, _spec(
        capability="rejects empty input", test="submit empty invalid input",
        expected="shows 'error: amount required'"))
    assert res["passed"] is True, res


def test_require_browser_fails_closed_when_unavailable(tmp_path: Path, monkeypatch) -> None:
    import avc.qa_acceptance as qa
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    _web(tmp_path, "document.getElementById('b').addEventListener('click',()=>{"
                   "document.getElementById('o').textContent='42'});")
    res = run_acceptance_tests(tmp_path, _spec(), require_browser=True)
    assert res["passed"] is False
    assert "mandatory browser" in res["entries"][0]["detail"]


def test_no_acceptance_tests_fails(tmp_path: Path) -> None:
    res = run_acceptance_tests(tmp_path, {"capability_acceptance_tests": []})
    assert res["passed"] is False and res["mandatory"] is True


def test_cli_invoked_with_known_input(tmp_path: Path) -> None:
    (tmp_path / "cli.py").write_text(
        "import sys\nprint('doubled:', int(sys.argv[1]) * 2)\n", encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="doubles", test="run with '21'",
                        expected="prints '42'"),
        venture_type="ecosystem_pack", target_ecosystem="cli_tool")
    assert res["passed"] is True, res


def test_mcp_tools_listed_and_called(tmp_path: Path) -> None:
    (tmp_path / "server.py").write_text(
        "import json,sys\n"
        "for line in sys.stdin:\n"
        "    m=json.loads(line)\n"
        "    if m.get('method')=='initialize':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{}}),flush=True)\n"
        "    elif m.get('method')=='tools/list':\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
        "{'tools':[{'name':'double'}]}}),flush=True)\n"
        "    elif m.get('method')=='tools/call':\n"
        "        v=int(m['params']['arguments']['input'])\n"
        "        print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
        "{'content':[{'type':'text','text':str(v*2)}]}}),flush=True)\n",
        encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="doubles", test="call tool with '21'",
                        expected="returns '42'"),
        venture_type="ecosystem_pack", target_ecosystem="mcp_server")
    assert res["passed"] is True, res


def test_obsidian_plugin_commands_executed_in_vault(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps(
        {"id": "x", "name": "X", "version": "1", "minAppVersion": "1"}))
    (tmp_path / "main.js").write_text(
        "const {Plugin,Notice}=require('obsidian');"
        "module.exports=class extends Plugin{async onload(){"
        "this.addCommand({id:'greet',name:'Greet',callback:async()=>{"
        "new Notice('hello-42');await this.saveData({greeted:'hello-42'})}})}};",
        encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="greets", test="run greet command",
                        expected="shows 'hello-42'"),
        venture_type="ecosystem_pack", target_ecosystem="obsidian_plugin")
    assert res["passed"] is True, res


def test_chrome_popup_executed_and_permissions_checked(tmp_path: Path) -> None:
    (tmp_path / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "X", "version": "1",
        "permissions": ["storage"], "action": {"default_popup": "popup.html"}}))
    (tmp_path / "popup.html").write_text(
        "<html><body><input id='a'><button id='b'>Add</button><div id='o'></div>"
        "<script src='popup.js'></script></body></html>", encoding="utf-8")
    (tmp_path / "popup.js").write_text(
        "document.getElementById('b').addEventListener('click',()=>{"
        "document.getElementById('o').textContent="
        "String(Number(document.getElementById('a').value)+22)});", encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(), venture_type="ecosystem_pack",
        target_ecosystem="chrome_extension")
    assert res["passed"] is True, res
    assert res["environment"]["extension_permissions"] == ["storage"]


def test_n8n_workflow_executed(tmp_path: Path) -> None:
    wf = {"nodes": [
        {"name": "Start", "type": "n8n-nodes-base.manualTrigger", "parameters": {}},
        {"name": "Compute", "type": "n8n-nodes-base.code",
         "parameters": {"jsCode": "return [{json:{answer: Number($json.input)*2}}];"}},
    ], "connections": {"Start": {"main": [[{"node": "Compute", "type": "main", "index": 0}]]}}}
    (tmp_path / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="doubles", test="run with input '21'",
                        expected="output answer '42'"),
        venture_type="ecosystem_pack", target_ecosystem="n8n_workflow")
    assert res["passed"] is True, res


def test_micro_saas_worker_invoked_not_deployed(tmp_path: Path) -> None:
    (tmp_path / "worker.js").write_text(
        "export default { async fetch(req) { const b = await req.json();"
        " return new Response('doubled:' + (Number(b.input)*2)); } };",
        encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="doubles", test="POST input '21'",
                        expected="responds 'doubled:42'"),
        venture_type="micro_saas")
    assert res["passed"] is True, res
    assert res["environment"]["deployment_state"] == "not_deployed_local_runtime_only"


def test_short_video_media_probed(tmp_path: Path) -> None:
    import shutil, subprocess
    if shutil.which("ffmpeg"):
        subprocess.run(["ffmpeg", "-y", "-f", "lavfi", "-i",
                        "color=c=black:s=64x64:d=1", "-pix_fmt", "yuv420p",
                        str(tmp_path / "video.mp4")],
                       capture_output=True, check=True)
    else:
        (tmp_path / "video.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42" + b"\x00" * 4096)
    (tmp_path / "captions.srt").write_text(
        "1\n00:00:00,000 --> 00:00:02,000\nhello-42 world\n", encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="captioned hook", test="play the video",
                        expected="captions show 'hello-42'"),
        venture_type="short_video")
    assert res["passed"] is True, res


def test_assertion_requires_observable() -> None:
    ok, _ = assertion_met("works well", "", "anything")
    assert ok is False


def _orch(tmp_path: Path):
    from avc.boardroom import BoardroomOrchestrator
    from avc.config import Settings
    from avc.llm import MockLLMClient
    from avc.state import StateStore
    from avc.telegram_bot import TelegramController
    from avc.treasury import TreasuryManager
    settings = Settings(
        AVC_DRY_RUN=True, AVC_ENABLE_PLAYWRIGHT_CHECK=False,
        AVC_MAX_REPAIR_PASSES=0, AVC_ROOT_DIR=tmp_path,
        AVC_STATE_DIR=tmp_path / "state", AVC_DOCS_DIR=tmp_path / "docs",
        AVC_DRY_RUN_SANDBOX=tmp_path)
    store = StateStore(settings.resolved_state_dir, settings.resolved_docs_dir)
    treasury = TreasuryManager(store, settings.allowed_vendors)
    tg = TelegramController(bot_token="", chat_id="", state_store=store, treasury=treasury)
    return store, BoardroomOrchestrator(
        settings=settings, state_store=store, llm=MockLLMClient(),
        treasury=treasury, telegram=tg)


def test_boardroom_acceptance_failure_rejects_despite_static_pass(tmp_path: Path) -> None:
    from avc.models import SprintMeeting, VentureRecord, VentureStatus, VentureType
    store, orch = _orch(tmp_path)
    art = store.venture_artifact_dir("ven_b4")
    (art / "guide.md").write_text("guide " * 80, encoding="utf-8")
    (art / "README.md").write_text("readme", encoding="utf-8")
    (art / "cli.py").write_text(
        "import sys\n# " + "x" * 600 + "\ndef main():\n    print('wrong:', sys.argv[1])\n"
        "if __name__ == '__main__':\n    main()\n", encoding="utf-8")
    (art / "test_cli.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    venture = VentureRecord(
        venture_id="ven_b4", title="Doubler", venture_type=VentureType.ECOSYSTEM_PACK,
        artifact_dir=str(art), metadata={"target_ecosystem": "cli_tool"},
        spec=_spec(capability="doubles", test="run with '21'", expected="prints '42'"))
    plugin = orch.registry.get(VentureType.ECOSYSTEM_PACK)
    passed, venture, qa = orch._validate_and_qa_with_repairs(
        plugin, venture, SprintMeeting(sprint_id="s1"))
    assert passed is False
    assert venture.status == VentureStatus.QA_REJECTED
    assert venture.metadata["acceptance_qa"]["passed"] is False
    assert qa is None  # LLM critic never got to approve a broken workflow


def test_qa_payload_budget_marks_inspection_incomplete(tmp_path: Path) -> None:
    from avc.models import QAReviewResult, VentureRecord, VentureType
    store, orch = _orch(tmp_path)
    art = store.venture_artifact_dir("ven_big")
    (art / "app.js").write_text("const x=1;\n" * 30000, encoding="utf-8")  # >160k
    venture = VentureRecord(
        venture_id="ven_big", title="Big", venture_type=VentureType.DIGITAL_PRODUCT,
        artifact_dir=str(art), spec={"product_name": "Big", "buyer": "devs"})
    payload = json.loads(orch._build_qa_payload(venture))
    assert payload["inspection_complete"] is False
    assert payload["not_inspected"][0]["path"] == "app.js"
    assert payload["product_spec"]["buyer"] == "devs"  # complete spec
    venture.metadata["acceptance_qa"] = {"passed": True, "entries": []}
    qa = QAReviewResult(approved=True, score=95)
    assert orch._qa_passes(qa, venture) is False  # incomplete inspection blocks


def test_round3_nonblockers(tmp_path: Path) -> None:
    import pytest
    from avc.intelligence.source_quality import MAX_SEEN_EVIDENCE_IDS
    from avc.state import StateStore
    assert MAX_SEEN_EVIDENCE_IDS >= 2500
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    with pytest.raises(ValueError, match="invalid"):
        store.merge_external_evidence([{"quote": "short", "url": "http://x"}])
    ok = store.merge_external_evidence([{
        "quote": "a sufficiently long verbatim pain quote here",
        "url": "https://example.com/post", "author": "sam", "source": "claude",
        "fetched_at": "2026-12-16T10:00:00+00:00"}])
    assert ok["added"] == 1


def test_dryrun_copy_excludes_lock_files(tmp_path: Path) -> None:
    from avc.config import Settings
    from avc.dryrun import isolate_dry_run_storage
    state = tmp_path / "state"; docs = tmp_path / "docs"
    state.mkdir(); docs.mkdir()
    (state / ".sprint.lock").write_text("locked", encoding="utf-8")
    (state / "ventures.json").write_text("[]", encoding="utf-8")
    settings = Settings(AVC_DRY_RUN=True, AVC_ROOT_DIR=tmp_path,
                        AVC_STATE_DIR=state, AVC_DOCS_DIR=docs,
                        AVC_DRY_RUN_DIR=tmp_path / "sandbox")
    sandbox = isolate_dry_run_storage(settings)
    assert not (sandbox / "state" / ".sprint.lock").exists()
    assert (sandbox / "state" / "ventures.json").exists()
