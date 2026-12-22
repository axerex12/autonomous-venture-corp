"""Tests for multimodal visual QA attachments and preview_desktop.png landing page embedding."""

from __future__ import annotations

import zipfile
from pathlib import Path
from typing import Type, TypeVar

from pydantic import BaseModel

from avc.agents import BuilderAgent, GrowthAgent
from avc.boardroom import product_fingerprint
from avc.llm import MockLLMClient, MultiProviderLLMClient, llm_visual_attachments
from avc.models import VentureRecord, VentureType
from avc.sandbox import PREVIEW_DIR_NAME
from avc.state import StateStore
from avc.ventures import DigitalProductPlugin, PolarPublisher

T = TypeVar("T", bound=BaseModel)


class _ImageCaptureLLM:
    def __init__(self, name: str, can_see: bool = True) -> None:
        self.name = name
        self.can_see = can_see
        self.calls_made_in_run = 0
        self.model_usage: dict[str, int] = {}
        self.seen_images: list[list[Path]] = []

    def generate_structured(
        self,
        *,
        system_instruction: str,
        prompt: str,
        response_model: Type[T],
        fast: bool = False,
    ) -> T:
        self.seen_images.append(list(getattr(self, "_active_images", []) or []))
        raise RuntimeError("unused")

    def generate_grounded_text(
        self,
        *,
        system_instruction: str,
        prompt: str,
        use_search: bool = True,
        fast: bool = False,
    ) -> str:
        self.seen_images.append(list(getattr(self, "_active_images", []) or []))
        return "ok"


def test_visual_attachments_propagate_and_restore(tmp_path: Path) -> None:
    img1 = tmp_path / "preview_desktop.png"
    img2 = tmp_path / "preview_mobile.png"
    img1.write_bytes(b"png1")
    img2.write_bytes(b"png2")

    child, blind = _ImageCaptureLLM("gemini"), _ImageCaptureLLM("groq", can_see=False)
    pool = MultiProviderLLMClient([blind, child])
    assert pool.can_see and not MultiProviderLLMClient([blind]).can_see

    with llm_visual_attachments(pool, [img1, img2, tmp_path / "missing.png"]):
        pool.generate_grounded_text(system_instruction="s", prompt="p")

    assert child.seen_images == [[img1, img2]] and blind.seen_images == []  # a text-only model is never asked to look
    assert getattr(pool, "_active_images", []) == []
    assert not hasattr(child, "_active_images")


def test_preview_screenshot_deploys_to_storefront_and_is_excluded_from_bundle_and_fingerprint(tmp_path: Path) -> None:
    store = StateStore(tmp_path / "state", tmp_path / "docs")
    art = store.venture_artifact_dir("ven_vis")
    (art / "index.html").write_text("<html><head></head><body>Tool</body></html>", encoding="utf-8")
    (art / "guide.md").write_text("# Guide\n\n" + ("x" * 350), encoding="utf-8")
    (art / "README.md").write_text("# Readme", encoding="utf-8")

    venture = VentureRecord(
        venture_id="ven_vis",
        title="Visual Tool",
        venture_type=VentureType.DIGITAL_PRODUCT,
        thesis="Test visual preview",
        price_cents=1200,
        artifact_dir=str(art),
        dry_run=True,
    )
    fp_before = product_fingerprint(venture, store.artifacts_dir)

    previews = art / PREVIEW_DIR_NAME
    previews.mkdir(parents=True)
    (previews / "preview_desktop.png").write_bytes(b"fake-png-bytes")

    # Adding .avc_previews/ must NOT invalidate product_fingerprint
    fp_after = product_fingerprint(venture, store.artifacts_dir)
    assert fp_after == fp_before

    bundle = DigitalProductPlugin._package_bundle(art)
    with zipfile.ZipFile(bundle, "r") as zf:
        assert not any(PREVIEW_DIR_NAME in n for n in zf.namelist())

    venture.bundle_path = str(bundle)
    llm = MockLLMClient()
    plugin = DigitalProductPlugin(
        state_store=store,
        builder=BuilderAgent(llm),
        growth=GrowthAgent(llm),
        publisher=PolarPublisher(access_token="", dry_run=True),
        enable_playwright=False,
        github_repo_slug="acme/avc",
    )
    published = plugin.publish(venture)
    page_dir = store.docs_dir / "products" / published.slug
    assert (page_dir / "preview_desktop.png").is_file()
    html_text = (page_dir / "index.html").read_text(encoding="utf-8")
    assert '<meta property="og:image" content="./preview_desktop.png" />' in html_text
