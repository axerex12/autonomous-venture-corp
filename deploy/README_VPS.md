# AVC Deployment Guide: Local Docker Sandbox & 24/7 VPS + Tailscale

## 1. Local Windows PC (WSL2 + Docker Desktop, $0)

Build the hardened `--network=none` Playwright sandbox image once:

```powershell
docker build -t avc-sandbox:latest deploy/sandbox
```

Then in `.env`, set:

```dotenv
AVC_SANDBOX_BACKEND=docker
AVC_ENABLE_PLAYWRIGHT_CHECK=true
AVC_ENABLE_ITERATIVE_BUILDER=true
AVC_PHASES_PER_SPRINT=2
```

This lets AVC execute generated web apps safely inside an isolated container even in local watch mode.

## 2. 24/7 Linux VPS (Hetzner / OVH / Oracle Always Free) + Tailscale

1. Install Docker, Python 3.11, and Tailscale (`curl -fsSL https://tailscale.com/install.sh | sh && sudo tailscale up`).
2. Clone the repo into `/opt/avc`, create `.venv`, `pip install -e .`, and copy `.env`.
3. Install the systemd timer:
   ```bash
   sudo cp deploy/systemd/avc-sprint.service deploy/systemd/avc-sprint.timer /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now avc-sprint.timer
   ```
4. Expose your local dashboard / T3 Code privately over Tailscale (`tailscale serve`) — never on public ports.
5. Optional Modal media worker (~$30/mo free): `modal deploy modal_workers/media_worker.py` and set `MODAL_ENDPOINT_URL` + `MODAL_AUTH_TOKEN` in `.env`.
