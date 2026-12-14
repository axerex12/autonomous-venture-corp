"""Modal serverless media client with strict dry-run isolation."""

from __future__ import annotations

import base64
import json
from pathlib import Path
from typing import Any, Dict, Optional

import httpx


class ModalMediaClient:
    """Calls deployed Modal serverless endpoints for demo video & thumbnail generation."""

    def __init__(
        self,
        *,
        endpoint_url: str = "",
        auth_token: str = "",
        dry_run: bool = True,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self.endpoint_url = (endpoint_url or "").strip().rstrip("/")
        self.auth_token = (auth_token or "").strip()
        self.dry_run = dry_run
        self.transport = transport

    @property
    def is_configured(self) -> bool:
        return bool(self.endpoint_url and self.auth_token)

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.auth_token}",
            "Content-Type": "application/json",
        }

    def render_promo_video(
        self,
        *,
        venture_id: str,
        spec_path: Path,
        output_mp4: Path,
        demo_video_path: Optional[Path] = None,
    ) -> Dict[str, Any]:
        spec = json.loads(Path(spec_path).read_text(encoding="utf-8"))
        out = Path(output_mp4)
        out.parent.mkdir(parents=True, exist_ok=True)

        if self.dry_run:
            audit_path = out.parent / "modal_dryrun.json"
            audit_path.write_text(
                json.dumps(
                    {
                        "action": "render_promo_video",
                        "venture_id": venture_id,
                        "spec_path": str(spec_path),
                        "output_mp4": str(out),
                        "has_demo_recording": bool(demo_video_path and Path(demo_video_path).is_file()),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            return {"status": "dry_run", "output_mp4": str(out), "audit_path": str(audit_path)}

        if not self.is_configured:
            raise ValueError("MODAL_ENDPOINT_URL and MODAL_AUTH_TOKEN are required when dry_run=False.")

        payload: Dict[str, Any] = {
            "venture_id": venture_id,
            "title": spec.get("title", ""),
            "segments": spec.get("segments", []),
        }
        if demo_video_path and Path(demo_video_path).is_file():
            payload["demo_webm_b64"] = base64.b64encode(Path(demo_video_path).read_bytes()).decode("ascii")

        with httpx.Client(timeout=180.0, transport=self.transport) as client:
            resp = client.post(
                f"{self.endpoint_url}/render-demo-video",
                headers=self._headers(),
                json=payload,
            )
            resp.raise_for_status()
            out.write_bytes(resp.content)

        return {"status": "completed", "output_mp4": str(out), "bytes": len(resp.content)}

    def generate_thumbnail(
        self,
        *,
        title: str,
        tagline: str,
        output_png: Path,
    ) -> Dict[str, Any]:
        out = Path(output_png)
        out.parent.mkdir(parents=True, exist_ok=True)

        if self.dry_run:
            audit_path = out.parent / "modal_dryrun.json"
            audit_path.write_text(
                json.dumps(
                    {
                        "action": "generate_thumbnail",
                        "title": title,
                        "tagline": tagline,
                        "output_png": str(out),
                    },
                    indent=2,
                )
                + "\n",
                encoding="utf-8",
            )
            return {"status": "dry_run", "output_png": str(out), "audit_path": str(audit_path)}

        if not self.is_configured:
            raise ValueError("MODAL_ENDPOINT_URL and MODAL_AUTH_TOKEN are required when dry_run=False.")

        with httpx.Client(timeout=60.0, transport=self.transport) as client:
            resp = client.post(
                f"{self.endpoint_url}/generate-thumbnail",
                headers=self._headers(),
                json={"title": title, "tagline": tagline},
            )
            resp.raise_for_status()
            out.write_bytes(resp.content)

        return {"status": "completed", "output_png": str(out), "bytes": len(resp.content)}
