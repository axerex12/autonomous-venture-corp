"""On-demand local HTTP + SSE server for watching Autonomous Venture Corp live."""

from __future__ import annotations

import json
import logging
import queue
import tempfile
import threading
import time
import webbrowser
from functools import partial
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, Optional, Set, Tuple
from urllib.parse import urlparse

from avc.boardroom import BoardroomOrchestrator
from avc.config import Settings
from avc.llm import MockLLMClient
from avc.models import AgentEvent
from avc.state import StateStore
from avc.telegram_bot import TelegramController
from avc.treasury import TreasuryManager

logger = logging.getLogger(__name__)


class OfficeRuntime:
    """Shared state for SSE subscribers and isolated mock demo sprints."""

    def __init__(self, state_store: StateStore) -> None:
        self.state_store = state_store
        self._lock = threading.Lock()
        self._subscribers: Set[queue.Queue[Tuple[str, Dict[str, Any]]]] = set()
        self.demo_running: bool = False

    def subscribe(self) -> queue.Queue[Tuple[str, Dict[str, Any]]]:
        q: queue.Queue[Tuple[str, Dict[str, Any]]] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.add(q)
        return q

    def unsubscribe(self, q: queue.Queue[Tuple[str, Dict[str, Any]]]) -> None:
        with self._lock:
            self._subscribers.discard(q)

    def broadcast(self, event_name: str, payload: Dict[str, Any]) -> None:
        with self._lock:
            targets = list(self._subscribers)
        for q in targets:
            try:
                q.put_nowait((event_name, payload))
            except queue.Full:
                pass

    def start_demo_sprint(self) -> bool:
        with self._lock:
            if self.demo_running:
                return False
            self.demo_running = True

        thread = threading.Thread(target=self._run_demo_sprint, daemon=True)
        thread.start()
        return True

    def _run_demo_sprint(self) -> None:
        try:
            with tempfile.TemporaryDirectory(prefix="avc_demo_") as tmp:
                tmp_path = Path(tmp)
                demo_store = StateStore(
                    state_dir=tmp_path / "state",
                    docs_dir=tmp_path / "docs",
                )
                settings = Settings(
                    root_dir=tmp_path,
                    state_dir=tmp_path / "state",
                    docs_dir=tmp_path / "docs",
                    dry_run=True,
                    multi_sprint_mode=False,
                    enable_live_research=False,
                    enable_playwright_check=False,
                )
                treasury = TreasuryManager(demo_store, settings.allowed_vendors)
                telegram = TelegramController(
                    bot_token="",
                    chat_id="",
                    state_store=demo_store,
                    treasury=treasury,
                )
                llm = MockLLMClient(
                    initial_bad_html=True,
                    decision_overrides={
                        "hire_specialist_name": "GameDev",
                        "hire_specialist_focus": "HTML5 Canvas polish & game feel",
                    },
                )

                def _sink(ev: AgentEvent) -> None:
                    self.broadcast("agent_event", ev.model_dump(mode="json"))
                    time.sleep(0.75)

                orchestrator = BoardroomOrchestrator(
                    settings=settings,
                    state_store=demo_store,
                    llm=llm,
                    treasury=treasury,
                    telegram=telegram,
                    event_sink=_sink,
                    stream_live_events=False,
                )
                sprint = orchestrator.run_sprint()
                self.broadcast("demo_complete", sprint.model_dump(mode="json"))
        except Exception as exc:
            logger.exception("Demo sprint failed: %s", exc)
            self.broadcast("demo_error", {"message": str(exc)})
        finally:
            with self._lock:
                self.demo_running = False


class OfficeHTTPHandler(SimpleHTTPRequestHandler):
    """Serves docs/ static files plus /api/health, /api/events (SSE), and /api/demo-sprint."""

    def __init__(
        self,
        *args: Any,
        runtime: OfficeRuntime,
        directory: str,
        **kwargs: Any,
    ) -> None:
        self.runtime = runtime
        super().__init__(*args, directory=directory, **kwargs)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("HTTP %s", format % args)

    def end_headers(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path.startswith("/api/") or parsed.path.endswith("dashboard.json"):
            self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def _send_json(self, status: int, payload: Dict[str, Any]) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "ok": True,
                    "mode": "local_live",
                    "demo_running": self.runtime.demo_running,
                },
            )
            return
        if parsed.path == "/api/events":
            self._handle_sse()
            return
        super().do_GET()

    def do_POST(self) -> None:  # noqa: N802
        parsed = urlparse(self.path)
        if parsed.path == "/api/demo-sprint":
            started = self.runtime.start_demo_sprint()
            if started:
                self._send_json(
                    HTTPStatus.ACCEPTED,
                    {"ok": True, "message": "Demo sprint started"},
                )
            else:
                self._send_json(
                    HTTPStatus.CONFLICT,
                    {"ok": False, "message": "Demo sprint already running"},
                )
            return
        self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "message": "Not found"})

    def _write_sse(self, event_name: str, payload: Dict[str, Any]) -> None:
        msg = f"event: {event_name}\ndata: {json.dumps(payload)}\n\n".encode("utf-8")
        self.wfile.write(msg)
        self.wfile.flush()

    def _handle_sse(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()

        sub_q = self.runtime.subscribe()
        last_file_seq = 0
        last_ping = time.monotonic()

        try:
            self._write_sse("hello", {"mode": "local_live"})
            while True:
                # 1. Drain any in-memory events (e.g., demo sprint)
                while True:
                    try:
                        ev_name, payload = sub_q.get_nowait()
                        self._write_sse(ev_name, payload)
                        last_ping = time.monotonic()
                    except queue.Empty:
                        break

                # 2. Tail live_events.jsonl from CLI `avc sprint` runs
                try:
                    live_events = self.runtime.state_store.read_live_events(after_seq=last_file_seq)
                    if not live_events and last_file_seq > 0:
                        # Handle new sprint resetting seq back to 1
                        all_events = self.runtime.state_store.read_live_events(after_seq=0)
                        if all_events and all_events[-1].seq < last_file_seq:
                            last_file_seq = 0
                            live_events = all_events
                    for ev in live_events:
                        self._write_sse("agent_event", ev.model_dump(mode="json"))
                        last_file_seq = ev.seq
                        last_ping = time.monotonic()
                except Exception as exc:
                    logger.debug("SSE live_events read error: %s", exc)

                # 3. Periodic heartbeat comment
                if time.monotonic() - last_ping >= 15.0:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    last_ping = time.monotonic()

                time.sleep(0.25)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.runtime.unsubscribe(sub_q)


def create_office_server(
    state_store: StateStore,
    host: str = "127.0.0.1",
    port: int = 8790,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer serving docs/ and live SSE events."""
    runtime = OfficeRuntime(state_store)
    handler = partial(
        OfficeHTTPHandler,
        runtime=runtime,
        directory=str(state_store.docs_dir),
    )
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    return server


def serve_office(
    state_store: StateStore,
    *,
    host: str = "127.0.0.1",
    port: int = 8790,
    open_browser: bool = False,
) -> None:
    """Run the on-demand local Office HQ server until Ctrl+C."""
    server = create_office_server(state_store, host=host, port=port)
    actual_port = server.server_address[1]
    url = f"http://{host}:{actual_port}/"
    print(f"Autonomous Venture Corp Office HQ running at {url}")
    print("Run `avc sprint` in another terminal to watch agents live, or click 'Demo Sprint' in the UI.")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Office HQ server.")
    finally:
        server.shutdown()
        server.server_close()
