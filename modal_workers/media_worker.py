"""Modal serverless media worker for automated demo videos and thumbnails.

Deploy with:
    modal deploy modal_workers/media_worker.py
"""

from __future__ import annotations

import asyncio
import base64
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any, Dict, List

import modal

app = modal.App("avc-media-worker")

image = (
    modal.Image.debian_slim(python_version="3.11")
    .apt_install("ffmpeg")
    .pip_install("fastapi[standard]", "edge-tts", "pillow")
)


def _check_auth(authorization: str | None) -> None:
    expected = os.environ.get("MODAL_AUTH_TOKEN", "").strip()
    if not expected:
        return
    if not authorization or authorization != f"Bearer {expected}":
        from fastapi import HTTPException

        raise HTTPException(status_code=401, detail="Unauthorized")


@app.function(
    image=image,
    timeout=300,
    secrets=[modal.Secret.from_name("avc-modal-auth")],
)
@modal.asgi_app()
def fastapi_app():
    from fastapi import FastAPI, Header, Response
    from PIL import Image, ImageDraw

    web = FastAPI(title="AVC Media Worker")

    @web.get("/health")
    def health() -> Dict[str, Any]:
        return {
            "status": "ok",
            "auth_configured": bool(os.environ.get("MODAL_AUTH_TOKEN", "").strip()),
        }

    @web.post("/render-demo-video")
    def render_demo_video(
        payload: Dict[str, Any],
        authorization: str | None = Header(default=None),
    ):
        _check_auth(authorization)
        title = str(payload.get("title") or "Product Demo")
        segments: List[Dict[str, Any]] = list(payload.get("segments") or [])
        demo_webm_b64 = str(payload.get("demo_webm_b64") or "")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            narration = " ".join(str(s.get("narration") or "") for s in segments).strip() or title
            audio_mp3 = root / "voice.mp3"
            try:
                import edge_tts

                async def _tts() -> None:
                    await edge_tts.Communicate(narration, "en-US-AriaNeural").save(str(audio_mp3))

                asyncio.run(_tts())
            except Exception:
                pass

            out_mp4 = root / "promo_short.mp4"
            duration = max((int(s.get("end_sec") or 0) for s in segments), default=15) or 15

            if demo_webm_b64:
                in_webm = root / "demo.webm"
                in_webm.write_bytes(base64.b64decode(demo_webm_b64))
                cmd = ["ffmpeg", "-y", "-i", str(in_webm)]
            else:
                cmd = ["ffmpeg", "-y", "-f", "lavfi", "-i", f"color=c=#0f172a:s=1080x1920:d={duration}:r=30"]

            if audio_mp3.is_file():
                cmd += ["-i", str(audio_mp3), "-c:a", "aac", "-shortest"]

            cmd += ["-c:v", "libx264", "-pix_fmt", "yuv420p", str(out_mp4)]
            subprocess.run(cmd, check=True)
            return Response(content=out_mp4.read_bytes(), media_type="video/mp4")

    @web.post("/generate-thumbnail")
    def generate_thumbnail(
        payload: Dict[str, Any],
        authorization: str | None = Header(default=None),
    ):
        _check_auth(authorization)
        title = str(payload.get("title") or "Autonomous Venture")[:60]
        tagline = str(payload.get("tagline") or "")[:90]

        img = Image.new("RGB", (1280, 720), color=(11, 15, 25))
        draw = ImageDraw.Draw(img)
        draw.rectangle([48, 48, 1232, 672], outline=(56, 189, 248), width=4)
        draw.text((96, 240), title, fill=(248, 250, 252))
        draw.text((96, 320), tagline, fill=(148, 163, 184))

        with tempfile.TemporaryDirectory() as tmp:
            out_png = Path(tmp) / "thumb.png"
            img.save(out_png, format="PNG")
            return Response(content=out_png.read_bytes(), media_type="image/png")

    return web
