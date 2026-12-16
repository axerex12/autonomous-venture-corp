"""vNext Batch 5 (ecosystem packs): target-environment verification for every
supported ecosystem; no promotion on structural checks alone; persistent
chrome.storage stub; Playwright parent-dir serving without traversal."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import avc.qa_acceptance as qa
from avc.qa_acceptance import (
    SUPPORTED_ECOSYSTEMS,
    ecosystem_environment_record,
    ecosystem_promotion_gap,
    run_acceptance_tests,
    verify_ecosystem_target_environment,
)
from avc.ventures.ecosystem_pack import validate_ecosystem_pack


def _spec(capability="doubles", test="run with '21'", expected="prints '42'"):
    return {"capability_acceptance_tests": [{
        "capability": capability, "acceptance_test": test,
        "expected_result": expected, "verification_method": "executed"}]}


def _docs(root: Path) -> None:
    (root / "guide.md").write_text("guide " * 80, encoding="utf-8")
    (root / "README.md").write_text("readme", encoding="utf-8")


def _chrome(root: Path, popup_js: str, popup_html: str | None = None,
            popup_rel: str = "popup.html") -> None:
    _docs(root)
    (root / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "X", "version": "1",
        "permissions": ["storage"],
        "action": {"default_popup": popup_rel}}), encoding="utf-8")
    popup = root / popup_rel
    popup.parent.mkdir(parents=True, exist_ok=True)
    popup.write_text(popup_html or (
        "<html><body><input id='a'><button id='b'>Add</button><div id='o'></div>"
        "<script src='popup.js'></script></body></html>"), encoding="utf-8")
    (popup.parent / "popup.js").write_text(popup_js, encoding="utf-8")


# ------------------------------------------------------- every ecosystem

def _fixture(root: Path, eco: str) -> dict:
    """Minimal real pack + spec per supported ecosystem."""
    _docs(root)
    if eco == "chrome_extension":
        _chrome(root, "document.getElementById('b').addEventListener('click',()=>{"
                      "document.getElementById('o').textContent="
                      "String(Number(document.getElementById('a').value)*2)});")
        return _spec(test="enter '21' and click Add", expected="shows '42'")
    if eco == "obsidian_plugin":
        (root / "manifest.json").write_text(json.dumps(
            {"id": "x", "name": "X", "version": "1", "minAppVersion": "1"}))
        (root / "main.js").write_text(
            "const {Plugin,Notice}=require('obsidian');"
            "module.exports=class extends Plugin{async onload(){"
            "this.addCommand({id:'greet',name:'Greet',callback:async()=>{"
            "new Notice('hello-42');await this.saveData({greeted:'hello-42'})}})}};",
            encoding="utf-8")
        return _spec(capability="greets", test="run greet command",
                     expected="shows 'hello-42'")
    if eco == "n8n_workflow":
        wf = {"nodes": [
            {"name": "Start", "type": "n8n-nodes-base.manualTrigger", "parameters": {}},
            {"name": "Compute", "type": "n8n-nodes-base.code",
             "parameters": {"jsCode": "return [{json:{answer: Number($json.input)*2}}];"}},
        ], "connections": {"Start": {"main": [[{"node": "Compute", "type": "main", "index": 0}]]}}}
        (root / "workflow.json").write_text(json.dumps(wf), encoding="utf-8")
        return _spec(test="run with input '21'", expected="output answer '42'")
    if eco == "mcp_server":
        (root / "test_server.py").write_text(
            "def test_double():\n    assert 21 * 2 == 42\n", encoding="utf-8")
        (root / "server.py").write_text(
            "# " + "mcp doubler server " * 30 + "\nimport json,sys\n"
            "def main():\n"
            "    for line in sys.stdin:\n"
            "        m=json.loads(line)\n"
            "        if m.get('method')=='initialize':\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':{}}),flush=True)\n"
            "        elif m.get('method')=='tools/list':\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
            "{'tools':[{'name':'double'}]}}),flush=True)\n"
            "        elif m.get('method')=='tools/call':\n"
            "            v=int(m['params']['arguments']['input'])\n"
            "            print(json.dumps({'jsonrpc':'2.0','id':m['id'],'result':"
            "{'content':[{'type':'text','text':str(v*2)}]}}),flush=True)\n"
            "if __name__ == '__main__':\n    main()\n",
            encoding="utf-8")
        return _spec(test="call tool with '21'", expected="returns '42'")
    assert eco == "cli_tool"
    (root / "cli.py").write_text(
        "import sys\n# " + "x" * 600 + "\ndef main():\n"
        "    print('doubled:', int(sys.argv[1]) * 2)\n"
        "if __name__ == '__main__':\n    main()\n", encoding="utf-8")
    (root / "test_cli.py").write_text("def test_x():\n    assert True\n", encoding="utf-8")
    return _spec()


@pytest.mark.parametrize("eco", SUPPORTED_ECOSYSTEMS)
def test_each_supported_ecosystem_env_verified(tmp_path: Path, eco: str) -> None:
    spec = _fixture(tmp_path, eco)
    structural, errors, metrics = validate_ecosystem_pack(tmp_path, eco)
    assert structural is True, errors
    assert metrics["promotable"] is False  # structural alone never promotes
    record = verify_ecosystem_target_environment(tmp_path, spec, eco)
    assert record["status"] == "verified", record
    assert record["blocked"] is False
    assert record["target_ecosystem"] == eco
    assert record["advertised_deliverable"] and record["tested_environment"]
    assert record["engines"], record
    meta = {"target_ecosystem": eco, "ecosystem_verification": record,
            "acceptance_qa": record["acceptance"]}
    assert ecosystem_promotion_gap(meta) == ""


def test_unsupported_ecosystem_explicitly_blocked(tmp_path: Path) -> None:
    _docs(tmp_path)
    ok, errors, metrics = validate_ecosystem_pack(tmp_path, "vscode_extension")
    assert ok is False and any("unsupported-blocked" in e for e in errors)
    assert metrics["supported_ecosystem"] is False
    record = verify_ecosystem_target_environment(tmp_path, _spec(), "vscode_extension")
    assert record["status"] == "unsupported" and record["blocked"] is True
    assert "unsupported-blocked" in record["reason"]
    assert ecosystem_promotion_gap(
        {"target_ecosystem": "vscode_extension",
         "ecosystem_verification": record})
    # Missing ecosystem is blocked too, never defaulted to chrome.
    assert verify_ecosystem_target_environment(tmp_path, _spec(), "")["status"] == "unsupported"


# ------------------------------------------- structural-only cannot promote

def _plugin(tmp_path: Path):
    from avc.agents import BuilderAgent, GrowthAgent
    from avc.llm import MockLLMClient
    from avc.state import StateStore
    from avc.ventures import EcosystemPackPlugin, PolarPublisher
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    llm = MockLLMClient()
    return store, EcosystemPackPlugin(
        state_store=store, builder=BuilderAgent(llm), growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        github_repo_slug="acme/avc")


def test_structural_pass_env_unverified_publish_blocked(tmp_path: Path) -> None:
    from avc.models import VentureRecord, VentureType
    store, plugin = _plugin(tmp_path)
    art = store.venture_artifact_dir("ven_b5")
    _fixture(art, "cli_tool")
    venture = VentureRecord(
        venture_id="ven_b5", title="Doubler", venture_type=VentureType.ECOSYSTEM_PACK,
        artifact_dir=str(art), metadata={"target_ecosystem": "cli_tool"})
    passed, errors = plugin.static_validate(venture)
    assert passed is True, errors
    record = venture.metadata["ecosystem_verification"]
    assert record["status"] == "structural_only_unverified"
    assert record["blocked"] is True and "not promotable" in record["reason"]
    with pytest.raises(RuntimeError, match="structural checks alone"):
        plugin.publish(venture)
    assert "Publish blocked" in venture.qa_feedback


def test_structural_pass_env_fail_blocked_with_reason(tmp_path: Path) -> None:
    _fixture(tmp_path, "cli_tool")
    (tmp_path / "cli.py").write_text(
        "import sys\n# " + "x" * 600 + "\ndef main():\n"
        "    print('wrong:', sys.argv[1])\n"
        "if __name__ == '__main__':\n    main()\n", encoding="utf-8")
    assert validate_ecosystem_pack(tmp_path, "cli_tool")[0] is True
    record = verify_ecosystem_target_environment(tmp_path, _spec(), "cli_tool")
    assert record["status"] == "failed" and record["blocked"] is True
    assert "not observed" in record["reason"]
    meta = {"target_ecosystem": "cli_tool", "ecosystem_verification": record,
            "acceptance_qa": record["acceptance"]}
    assert "failed" in ecosystem_promotion_gap(meta)


def test_env_unavailable_fails_closed(tmp_path: Path, monkeypatch) -> None:
    _chrome(tmp_path, "document.getElementById('b').addEventListener('click',()=>{"
                      "document.getElementById('o').textContent='42'});")
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    record = verify_ecosystem_target_environment(
        tmp_path, _spec(test="enter '21'", expected="shows '42'"),
        "chrome_extension", require_browser=True)
    assert record["status"] == "unavailable" and record["blocked"] is True
    assert record["browser_unavailable"] is True
    assert "mandatory browser" in record["reason"]


def test_no_acceptance_tests_env_blocked(tmp_path: Path) -> None:
    _fixture(tmp_path, "cli_tool")
    record = verify_ecosystem_target_environment(
        tmp_path, {"capability_acceptance_tests": []}, "cli_tool")
    assert record["blocked"] is True and record["status"] == "unavailable"
    assert "unverified" in record["reason"]


def test_advertised_must_match_tested_and_waiver_is_explicit() -> None:
    verified_cli = ecosystem_environment_record("cli_tool", status="verified")
    verified_cli["acceptance_passed"] = True
    # Verified as CLI, advertised as Chrome: blocked.
    assert "does not match" in ecosystem_promotion_gap(
        {"target_ecosystem": "chrome_extension",
         "ecosystem_verification": verified_cli})
    # Waiver without documented policy/reason: blocked.
    bare = ecosystem_environment_record("cli_tool", status="waived_owner_policy")
    assert ecosystem_promotion_gap(
        {"target_ecosystem": "cli_tool", "ecosystem_verification": bare})
    waiver = ecosystem_environment_record(
        "cli_tool", status="waived_owner_policy", owner_policy=True,
        reason="owner policy AVC_QA_ACCEPTANCE_REQUIRED=false")
    # Waiver honoured only when acceptance is not mandatory; under
    # acceptance_required=True it is an explicit gap (Gemini Batch 5).
    assert ecosystem_promotion_gap(
        {"target_ecosystem": "cli_tool", "ecosystem_verification": waiver},
        acceptance_required=False) == ""
    assert "does not satisfy mandatory acceptance" in ecosystem_promotion_gap(
        {"target_ecosystem": "cli_tool", "ecosystem_verification": waiver},
        acceptance_required=True)


def test_publish_verified_records_tested_environment(tmp_path: Path) -> None:
    from avc.models import VentureRecord, VentureStatus, VentureType
    store, plugin = _plugin(tmp_path)
    art = store.venture_artifact_dir("ven_b5v")
    spec = _fixture(art, "cli_tool")
    record = verify_ecosystem_target_environment(art, spec, "cli_tool")
    venture = VentureRecord(
        venture_id="ven_b5v", title="Doubler", venture_type=VentureType.ECOSYSTEM_PACK,
        artifact_dir=str(art), slug="doubler",
        metadata={"target_ecosystem": "cli_tool",
                  "ecosystem_verification": record,
                  "acceptance_qa": record["acceptance"],
                  "sales_copy": "doubles", "tagline": "doubles"})
    published = plugin.publish(venture)
    assert published.status == VentureStatus.PUBLISHED
    assert published.metadata["advertised_deliverable"] == record["advertised_deliverable"]
    assert published.metadata["tested_environment"] == record["tested_environment"]
    landing = list((tmp_path / "docs").rglob("*.html"))
    assert landing and any("Verified in target environment" in p.read_text(
        encoding="utf-8", errors="ignore") for p in landing)


def test_boardroom_structural_pass_env_fail_rejected_and_recorded(tmp_path: Path) -> None:
    from test_vnext_batch4_acceptance import _orch, _spec as b4_spec
    from avc.models import SprintMeeting, VentureRecord, VentureStatus, VentureType
    store, orch = _orch(tmp_path)
    art = store.venture_artifact_dir("ven_b5b")
    _fixture(art, "cli_tool")
    (art / "cli.py").write_text(
        "import sys\n# " + "x" * 600 + "\ndef main():\n"
        "    print('wrong:', sys.argv[1])\n"
        "if __name__ == '__main__':\n    main()\n", encoding="utf-8")
    venture = VentureRecord(
        venture_id="ven_b5b", title="Doubler", venture_type=VentureType.ECOSYSTEM_PACK,
        artifact_dir=str(art), metadata={"target_ecosystem": "cli_tool"},
        spec=b4_spec(capability="doubles", test="run with '21'", expected="prints '42'"))
    plugin = orch.registry.get(VentureType.ECOSYSTEM_PACK)
    passed, venture, qa_result = orch._validate_and_qa_with_repairs(
        plugin, venture, SprintMeeting(sprint_id="s1"))
    assert passed is False and qa_result is None
    assert venture.status == VentureStatus.QA_REJECTED
    record = venture.metadata["ecosystem_verification"]
    assert record["status"] == "failed" and record["blocked"] is True
    assert record["reason"]
    assert "qa_approval" not in venture.metadata


# ------------------------------------------------- chrome.storage persistence

def test_chrome_storage_persists_across_journey_and_reload(
        tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    # Promise-style set+get in the click, callback-style get on load:
    # the saved value must survive the harness reload and be displayed.
    _chrome(tmp_path,
            "const o=document.getElementById('o');"
            "chrome.storage.local.get('v',r=>{o.textContent=r.v||''});"
            "document.getElementById('b').addEventListener('click',async()=>{"
            "await chrome.storage.local.set({v:'saved-42'});"
            "await chrome.storage.sync.set({s:'sync-42'});"
            "const r=await chrome.storage.local.get({v:'none',missing:'dflt'});"
            "const s=await chrome.storage.sync.get(['s']);"
            "o.textContent=r.v+' '+s.s+' '+r.missing});")
    res = run_acceptance_tests(
        tmp_path,
        _spec(capability="saves and restores value",
              test="click Save, reload the popup, storage persists",
              expected="shows 'saved-42' after reload"),
        venture_type="ecosystem_pack", target_ecosystem="chrome_extension")
    assert res["passed"] is True, res
    assert res["target_environment"]["status"] == "verified"


def test_chrome_storage_remove_and_onchanged(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    _chrome(tmp_path,
            "const o=document.getElementById('o');let seen='';"
            "chrome.storage.onChanged.addListener((c,area)=>{"
            "if(c.v&&c.v.newValue)seen=c.v.newValue+':'+area});"
            "document.getElementById('b').addEventListener('click',async()=>{"
            "await chrome.storage.local.set({v:'gone-42',keep:'kept-42'});"
            "await chrome.storage.local.remove('v');"
            "const r=await chrome.storage.local.get(null);"
            "o.textContent=(r.v||'removed')+' '+r.keep+' '+seen});")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="removes value", test="click Save",
                        expected="shows 'removed kept-42 gone-42:local'"),
        venture_type="ecosystem_pack", target_ecosystem="chrome_extension")
    assert res["passed"] is True, res


def test_chrome_service_worker_storage_persists(tmp_path: Path) -> None:
    _docs(tmp_path)
    (tmp_path / "manifest.json").write_text(json.dumps({
        "manifest_version": 3, "name": "X", "version": "1",
        "permissions": ["storage"],
        "background": {"service_worker": "sw.js"}}), encoding="utf-8")
    (tmp_path / "sw.js").write_text(
        "chrome.runtime.onMessage.addListener(async (msg, sender, reply) => {"
        "await chrome.storage.local.set({v: 'sw-' + msg.input});"
        "const r = await chrome.storage.local.get('v');"
        "reply({stored: r.v});});", encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="stores", test="send message '42'",
                        expected="responds 'sw-42'"),
        venture_type="ecosystem_pack", target_ecosystem="chrome_extension")
    assert res["passed"] is True, res


# ------------------------------------------- Playwright parent-dir serving

def test_playwright_serve_plan_serves_artifact_root(tmp_path: Path) -> None:
    popup_dir = tmp_path / "ui"
    popup_dir.mkdir()
    root, url = qa._playwright_serve_plan(popup_dir, tmp_path)
    assert root == tmp_path.resolve() and url == "/ui/index.html"
    root, url = qa._playwright_serve_plan(tmp_path, tmp_path)
    assert url == "/index.html"
    with pytest.raises(ValueError):
        qa._playwright_serve_plan(tmp_path, tmp_path / "ui")


def test_resolve_served_path_blocks_traversal(tmp_path: Path) -> None:
    (tmp_path / "shared.js").write_text("x", encoding="utf-8")
    (tmp_path / "ui").mkdir()
    assert qa._resolve_served_path(tmp_path, "/ui/../shared.js") == \
        (tmp_path / "shared.js").resolve()
    assert qa._resolve_served_path(tmp_path, "/shared.js?v=1") == \
        (tmp_path / "shared.js").resolve()
    for bad in ("/../secret.txt", "/%2e%2e/secret.txt", "/ui/../../secret.txt",
                "/..\\secret.txt", "/%00/secret.txt"):
        assert qa._resolve_served_path(tmp_path, bad) is None, bad


def test_serving_parent_assets_over_http_without_traversal(tmp_path: Path) -> None:
    """The exact server Playwright journeys use (playwright pkg may be absent)."""
    (tmp_path / "shared.js").write_text("window.shared='shared-42';", encoding="utf-8")
    ui = tmp_path / "ui"
    ui.mkdir()
    (ui / "index.html").write_text(
        "<script src='../shared.js'></script>", encoding="utf-8")
    (tmp_path.parent / "b5_secret.txt").write_text("secret", encoding="utf-8")
    with qa._serve_directory(tmp_path) as port:
        base = f"http://127.0.0.1:{port}"
        assert "shared-42" in urllib.request.urlopen(
            base + "/ui/../shared.js", timeout=5).read().decode()
        assert "../shared.js" in urllib.request.urlopen(
            base + "/ui/index.html", timeout=5).read().decode()
        for bad in ("/../b5_secret.txt", "/%2e%2e/b5_secret.txt"):
            with pytest.raises(urllib.error.HTTPError) as exc:
                urllib.request.urlopen(base + bad, timeout=5)
            assert exc.value.code == 404


def test_chrome_popup_parent_relative_asset_resolves(
        tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    _chrome(tmp_path,
            "document.getElementById('b').addEventListener('click',()=>{"
            "document.getElementById('o').textContent=window.shared});",
            popup_html=("<html><body><button id='b'>Go</button><div id='o'></div>"
                        "<script src='../shared.js'></script>"
                        "<script src='popup.js'></script></body></html>"),
            popup_rel="ui/popup.html")
    (tmp_path / "shared.js").write_text("window.shared='shared-42';", encoding="utf-8")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="uses shared", test="click Go",
                        expected="shows 'shared-42'"),
        venture_type="ecosystem_pack", target_ecosystem="chrome_extension")
    assert res["passed"] is True, res


def test_chrome_popup_script_outside_artifact_blocked(
        tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setattr(qa, "_web_journey_playwright", lambda *a, **k: None)
    _chrome(tmp_path, "void 0;",
            popup_html=("<html><body><button id='b'>Go</button><div id='o'></div>"
                        "<script src='../../evil.js'></script></body></html>"),
            popup_rel="ui/popup.html")
    res = run_acceptance_tests(
        tmp_path, _spec(capability="uses shared", test="click Go",
                        expected="shows 'evil-42'"),
        venture_type="ecosystem_pack", target_ecosystem="chrome_extension")
    assert res["passed"] is False
    assert "escapes artifact boundary" in res["entries"][0]["detail"]
