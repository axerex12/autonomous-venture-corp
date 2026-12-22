"""Short-Form Video vertical: plans scripts/SRT, queues Colab GPU render, uploads to YouTube."""

from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import List, Optional, Tuple

import httpx

from avc.agents import BuilderAgent, GrowthAgent
from avc.checkout_integrity import CheckoutRefusedError
from avc.models import (
    GPUJob,
    GPUJobStatus,
    VenturePhase,
    VentureRecord,
    VentureStatus,
    VentureType,
    utc_now,
)
from avc.state import StateStore
from avc.ventures.base import VenturePlugin, enforce_spec_gate, load_persisted_spec, prepare_gated_spec, review_gated_spec, spec_review_guidance
from avc.ventures.digital_product import LemonSqueezyPublisher, StripePublisher
from avc.ventures.polar import PolarPublisher

logger = logging.getLogger(__name__)


def _format_srt_timestamp(seconds: int) -> str:
    hrs = seconds // 3600
    mins = (seconds % 3600) // 60
    secs = seconds % 60
    return f"{hrs:02d}:{mins:02d}:{secs:02d},000"


class YouTubePublisher:
    """YouTube Data API v3 uploader with safe dry-run mode."""

    TOKEN_URL = "https://oauth2.googleapis.com/token"
    UPLOAD_URL = "https://www.googleapis.com/upload/youtube/v3/videos"

    def __init__(
        self,
        *,
        client_id: str,
        client_secret: str,
        refresh_token: str,
        dry_run: bool = True,
    ) -> None:
        self.client_id = client_id
        self.client_secret = client_secret
        self.refresh_token = refresh_token
        self.dry_run = dry_run

    def _get_access_token(self) -> str:
        with httpx.Client(timeout=30.0) as client:
            resp = client.post(
                self.TOKEN_URL,
                data={
                    "client_id": self.client_id,
                    "client_secret": self.client_secret,
                    "refresh_token": self.refresh_token,
                    "grant_type": "refresh_token",
                },
            )
            resp.raise_for_status()
            return str(resp.json()["access_token"])

    def upload_video(self, venture: VentureRecord, video_path: Path) -> Tuple[str, str]:
        """Upload rendered MP4 to YouTube (or simulate in dry_run mode). Returns (video_id, url)."""
        metadata = {
            "snippet": {
                "title": venture.title[:100],
                "description": str(venture.metadata.get("description") or venture.thesis),
                "tags": list(venture.metadata.get("keywords") or []),
                "categoryId": "28",  # Science & Technology
            },
            "status": {
                "privacyStatus": "public",
                "selfDeclaredMadeForKids": False,
            },
        }

        artifact_dir = Path(venture.artifact_dir)
        if self.dry_run:
            audit_path = artifact_dir / "youtube_dryrun.json"
            audit_path.write_text(
                json.dumps({"metadata": metadata, "video_path": str(video_path)}, indent=2) + "\n",
                encoding="utf-8",
            )
            vid = f"yt_dry_{venture.venture_id}"
            return vid, f"https://youtube.com/shorts/{vid}"

        if not (self.client_id and self.client_secret and self.refresh_token):
            raise ValueError("YouTube OAuth credentials are required when dry_run=False.")

        access_token = self._get_access_token()
        video_bytes = video_path.read_bytes()

        with httpx.Client(timeout=120.0) as client:
            init_resp = client.post(
                self.UPLOAD_URL,
                params={"uploadType": "resumable", "part": "snippet,status"},
                headers={
                    "Authorization": f"Bearer {access_token}",
                    "Content-Type": "application/json; charset=UTF-8",
                    "X-Upload-Content-Length": str(len(video_bytes)),
                    "X-Upload-Content-Type": "video/mp4",
                },
                json=metadata,
            )
            init_resp.raise_for_status()
            upload_location = init_resp.headers["Location"]

            put_resp = client.put(
                upload_location,
                headers={"Content-Type": "video/mp4"},
                content=video_bytes,
            )
            put_resp.raise_for_status()
            vid = str(put_resp.json().get("id", ""))
            return vid, f"https://youtube.com/shorts/{vid}"


class ShortVideoPlugin(VenturePlugin):
    """Plans short-form videos, queues Colab GPU render jobs, and publishes to YouTube."""

    venture_type = VentureType.SHORT_VIDEO

    def __init__(
        self,
        *,
        state_store: StateStore,
        builder: BuilderAgent,
        growth: GrowthAgent,
        publisher: YouTubePublisher,
        checkout_publisher: Optional[PolarPublisher | StripePublisher | LemonSqueezyPublisher] = None,
    ) -> None:
        self.state_store = state_store
        self.builder = builder
        self.growth = growth
        self.publisher = publisher
        self.checkout_publisher = checkout_publisher

    def _can_create_checkout(self) -> bool:
        pub = self.checkout_publisher
        if pub is None:
            return False
        if pub.dry_run:
            return True
        if isinstance(pub, PolarPublisher):
            return bool(pub.access_token)
        if isinstance(pub, StripePublisher):
            return bool(pub.secret_key)
        return bool(getattr(pub, "api_key", "") and getattr(pub, "store_id", ""))

    def build(self, venture: VentureRecord) -> VentureRecord:
        artifact_dir = self.state_store.venture_artifact_dir(venture.venture_id)
        venture.artifact_dir = str(artifact_dir)

        # If a GPU job was already queued and completed, advance directly to QA_REVIEW
        if venture.gpu_job_id:
            gated_spec = enforce_spec_gate(venture, load_persisted_spec(venture, artifact_dir))
            review_gated_spec(venture, gated_spec, self.builder)
            jobs = self.state_store.load_gpu_queue()
            matching = next((j for j in jobs if j.job_id == venture.gpu_job_id), None)
            if matching and matching.status == GPUJobStatus.COMPLETED:
                venture.bundle_path = matching.output_path
                venture.status = VentureStatus.QA_REVIEW
                venture.updated_at = utc_now()
                return venture
            venture.status = VentureStatus.AWAITING_GPU
            venture.updated_at = utc_now()
            return venture

        spec = prepare_gated_spec(venture, self.builder, artifact_dir, price_cents=max(venture.price_cents, 100))
        blueprint = self.builder.build_short_video(title=venture.title, thesis=venture.thesis, spec=spec,
                                                  playbook_text=spec_review_guidance(venture))
        growth_kit = self.growth.create_growth_kit(
            title=blueprint.title,
            thesis=venture.thesis,
            venture_type=self.venture_type,
        )

        script_path = artifact_dir / "script.json"
        srt_path = artifact_dir / "captions.srt"
        spec_path = artifact_dir / "render_spec.json"
        growth_path = artifact_dir / "growth_kit.json"

        script_path.write_text(blueprint.model_dump_json(indent=2) + "\n", encoding="utf-8")
        growth_path.write_text(growth_kit.model_dump_json(indent=2) + "\n", encoding="utf-8")

        srt_lines: List[str] = []
        for idx, seg in enumerate(blueprint.script_segments, start=1):
            srt_lines.append(
                f"{idx}\n"
                f"{_format_srt_timestamp(seg.start_sec)} --> {_format_srt_timestamp(seg.end_sec)}\n"
                f"{seg.narration}\n"
            )
        srt_path.write_text("\n".join(srt_lines), encoding="utf-8")

        render_spec = {
            "venture_id": venture.venture_id,
            "title": blueprint.title,
            "aspect_ratio": "9:16",
            "resolution": "1080x1920",
            "fps": 30,
            "segments": [s.model_dump() for s in blueprint.script_segments],
            "captions_srt": str(srt_path),
            "output_mp4": str(artifact_dir / "final_short.mp4"),
        }
        spec_path.write_text(json.dumps(render_spec, indent=2) + "\n", encoding="utf-8")

        job = GPUJob(
            job_id=f"gpu_{uuid.uuid4().hex[:8]}",
            venture_id=venture.venture_id,
            job_type="short_video_render",
            status=GPUJobStatus.QUEUED,
            spec_path=str(spec_path),
            estimated_cu=0.3,
        )
        self.state_store.upsert_gpu_job(job)

        venture.title = blueprint.title
        venture.gpu_job_id = job.job_id
        venture.status = VentureStatus.AWAITING_GPU
        venture.metadata["description"] = blueprint.description
        venture.metadata["keywords"] = growth_kit.keywords or blueprint.tags
        venture.metadata["seo_title"] = growth_kit.seo_title
        venture.updated_at = utc_now()
        return venture

    def static_validate(self, venture: VentureRecord) -> Tuple[bool, List[str]]:
        if venture.status == VentureStatus.AWAITING_GPU:
            return False, ["Waiting for Colab GPU render job to complete."]

        if not venture.gpu_job_id:
            return False, ["No GPU job associated with short_video venture."]

        jobs = self.state_store.load_gpu_queue()
        job = next((j for j in jobs if j.job_id == venture.gpu_job_id), None)
        if not job or job.status != GPUJobStatus.COMPLETED:
            return False, [f"GPU job {venture.gpu_job_id} is not completed."]

        video_file = Path(job.output_path) if job.output_path else Path(venture.bundle_path)
        if not video_file.exists() or video_file.stat().st_size == 0:
            return False, [f"Rendered video file missing or empty: {video_file}"]

        return True, []

    def publish(self, venture: VentureRecord) -> VentureRecord:
        if (
            not venture.metadata.get("checkout_url")
            and self._can_create_checkout()
            and self.checkout_publisher is not None
        ):
            try:
                if venture.price_cents <= 0:
                    venture.price_cents = 900
                desc = str(venture.metadata.get("description") or venture.thesis)
                ext_id, checkout_url = self.checkout_publisher.create_product(venture, desc)
                venture.metadata["checkout_url"] = checkout_url
                venture.metadata["checkout_external_id"] = ext_id
                if checkout_url and checkout_url not in desc:
                    venture.metadata["description"] = f"{desc}\n\nGet it / Support here: {checkout_url}".strip()
            except CheckoutRefusedError:
                raise  # parks in boardroom: the owner fixes the shop first
            except Exception as exc:
                logger.warning("Checkout link creation failed for %s: %s", venture.venture_id, exc)

        video_path = Path(venture.bundle_path)
        vid, url = self.publisher.upload_video(venture, video_path=video_path)
        venture.external_id = vid
        venture.published_url = url
        venture.dry_run = self.publisher.dry_run
        venture.phase = VenturePhase.POST_LAUNCH
        venture.status = VentureStatus.PUBLISHED
        venture.updated_at = utc_now()
        return venture

    def sync_metrics(self, ventures: List[VentureRecord]) -> List[tuple[str, int, str, str]]:
        if self.checkout_publisher is not None:
            return self.checkout_publisher.sync_revenue(ventures)
        return []
