"""Things that cannot be written as text: pictures from Cloudflare's free allowance, and jobs on the owner's Google Colab units.

Colab costs units the owner already has. This file can start a machine, run a script on it, fetch files and release it.
It cannot buy anything: only the commands in ALLOWED are ever run, and never with --keep.
"""

from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

import httpx

from avc.book import Book, now, write_json
from avc.config import Settings
from avc.outside import Outside, Refused

logger = logging.getLogger(__name__)

COLAB = ["colab"]  # the tests put a pretend one here
ALLOWED = ("new", "exec", "download", "stop", "sessions", "usage")
GPUS = ("T4", "L4", "G4", "A100", "H100")
MARK = "avc-studio-"  # only machines with this name are ever stopped; the owner's own are left alone
PICTURES_A_DAY = 60  # each takes about 58 of Cloudflare's 10,000 free units a day, which the language models there use too
MAX_FILES, MAX_BYTES = 200, 50_000_000
# licences that let the studio sell what comes out
FREE_TO_SELL = {"apache-2.0", "mit", "bsd", "bsd-2-clause", "bsd-3-clause", "cc0-1.0", "cc-by-4.0", "unlicense", "openrail", "openrail++",
                "creativeml-openrail-m", "bigscience-openrail-m", "isc", "zlib"}
_START = "import os\nos.makedirs('/content/out', exist_ok=True)\nos.chdir('/content')\n"
_END = "\n\nimport shutil as _s\n_s.make_archive('/content/avc_out', 'zip', '/content/out')\nprint('AVC DONE')\n"


class Machines:
    def __init__(self, settings: Settings, outside: Outside, book: Book, transport: Optional[httpx.BaseTransport] = None) -> None:
        self.s, self.out, self.book, self.transport = settings, outside, book, transport
        path = book.dir / "machines.json"
        self.data: Dict[str, Any] = {"jobs": [], "pictures": {}, "balance": None, **(json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {})}

    def save(self) -> None:
        self.data["jobs"] = self.data["jobs"][-60:]
        write_json(self.book.dir / "machines.json", self.data)

    # -- pictures ------------------------------------------------------------------------------------------------
    @property
    def draws(self) -> bool:
        return bool(self.s.cloudflare_api_token and self.s.cloudflare_account_id)

    def picture(self, prompt: str) -> bytes:
        """A JPEG from FLUX.1-schnell (Apache-2.0, so it may be sold)."""
        today = now().strftime("%Y-%m-%d")
        used = int(self.data["pictures"].get(today, 0))
        if not self.draws:
            raise Refused("there is no key for making pictures here")
        if used >= PICTURES_A_DAY:
            raise Refused(f"today's {PICTURES_A_DAY} free pictures are used up; there are new ones tomorrow")
        if not prompt.strip():
            raise ValueError("say what the picture should show")
        url = f"https://api.cloudflare.com/client/v4/accounts/{self.s.cloudflare_account_id.strip()}/ai/run/@cf/black-forest-labs/flux-1-schnell"
        try:
            with httpx.Client(timeout=90, transport=self.transport) as client:
                resp = client.post(url, headers={"Authorization": f"Bearer {self.s.cloudflare_api_token.strip()}"}, json={"prompt": prompt.strip()[:2048], "steps": 4})
            data = resp.json()
            image = base64.b64decode(data["result"]["image"])
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            raise Refused(f"no picture came back ({type(exc).__name__})") from None
        self.data["pictures"] = {today: used + 1}
        self.save()
        return image

    # -- colab ---------------------------------------------------------------------------------------------------
    @property
    def ready(self) -> bool:
        return bool(self.s.colab_credentials) and not (self.data["balance"] is not None and self.data["balance"] <= 0)

    def _colab(self, *args: str, seconds: float = 120) -> Tuple[int, str]:
        """One command of Google's own tool. It gets its own sign-in and nothing else from this program's environment."""
        if args[0] not in ALLOWED or any(a.startswith("--keep") for a in args):
            raise Refused(f"colab {args[0]} is not allowed here")
        if self.out.dry_run:
            raise Refused("practice never starts a Colab machine")
        env = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "TMPDIR", "TEMP", "TMP", "SYSTEMROOT", "PATHEXT", "USERPROFILE")}
        try:
            done = subprocess.run([*COLAB, "--auth", "adc", *args], env={**env, "GOOGLE_APPLICATION_CREDENTIALS": self.s.colab_credentials}, stdin=subprocess.DEVNULL,
                                  capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=max(5, seconds))
        except subprocess.TimeoutExpired as exc:
            return 124, (exc.stdout.decode("utf-8", "replace") if isinstance(exc.stdout, bytes) else exc.stdout or "") + "\n[stopped: the time for this job is over]"
        except OSError as exc:
            raise Refused(f"Google's colab program is not here ({type(exc).__name__})") from None
        return done.returncode, (done.stdout + ("\n" + done.stderr if done.stderr.strip() else "")).strip()

    def balance(self) -> Optional[float]:
        """The units that are left. Read only; None when Google does not say."""
        if self.out.dry_run or not self.s.colab_credentials:
            return None
        try:
            _, said = self._colab("usage")
        except Refused:
            return None
        found = re.search(r"balance:\s*([\d.,]+)", said, re.IGNORECASE)
        if found:
            self.data["balance"] = float(found.group(1).replace(",", ""))
            self.save()
        return self.data["balance"]

    def job(self, who: str, script: str, *, gpu: str = "", minutes: float = 10, models: str = "") -> Tuple[str, Dict[str, bytes]]:
        """Run a script on a fresh machine and return (what it printed, the files it left in /content/out). Always releases the machine."""
        if self.out.dry_run:
            self.out.would(f"run a job of {len(script.splitlines())} lines on Colab ({gpu or 'no GPU'}, at most {minutes:g} minutes)")
            raise Refused("this is a practice sprint, and practice uses no Colab units: nothing was run")
        if not self.s.colab_credentials:
            raise Refused("Colab is not connected")
        gpu = gpu.strip().upper()
        if gpu in ("", "NONE", "CPU"):
            gpu = ""
        elif gpu not in GPUS:
            raise ValueError(f"the machines are: none, {', '.join(GPUS)}")
        if self.balance() is not None and self.data["balance"] <= 0:
            raise Refused("the units are used up; go on without Colab")
        self._no_keys(script + models)
        self._may_sell(script, models)
        minutes, name = min(max(minutes, 1), 45), f"{MARK}{int(time.time())}"
        before, started = self.data["balance"], time.monotonic()
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            file, zipped = Path(tmp) / "job.py", Path(tmp) / "out.zip"
            file.write_text(_START + script + _END, encoding="utf-8")
            try:
                code, said = self._colab("new", "-s", name, *(["--gpu", gpu] if gpu else []), seconds=300)
                if code:
                    raise Refused(f"no machine was free: {_end(said, 400)}")
                code, said = self._colab("exec", "-s", name, "-f", str(file), "--timeout", "0", seconds=minutes * 60)
                got, why = self._colab("download", "-s", name, "avc_out.zip", str(zipped), seconds=600) if code == 0 else (1, "")
            finally:
                released = self._release(name)
                took = (time.monotonic() - started) / 60
                self.balance()
                used = round(before - self.data["balance"], 2) if before is not None and self.data["balance"] is not None else None
                self.data["jobs"].append({"at": now().isoformat(timespec="seconds"), "who": who, "gpu": gpu or "none", "minutes": round(took, 1), "units": used, "released": released})
                self.save()
            files = _unzip(zipped) if got == 0 and zipped.is_file() else {}
        facts = f"{took:.1f} minutes on {gpu or 'a machine without GPU'}, {used if used is not None else '?'} units used, {self.data['balance']} left."
        text = _end(said.replace("AVC DONE", ""), 3000)
        if code:
            return f"The script failed. {facts}\n{text}", {}
        return f"Done. {facts}{'' if files else ' It left no files in /content/out. ' + _end(why, 300)}\n{text}", files

    def _release(self, name: str) -> bool:
        """Three tries. A machine that will not stop is reported to the owner by the caller of `stuck`."""
        for attempt in range(3):
            try:
                code, said = self._colab("stop", "-s", name)
                if code == 0 or "not exist" in said.lower() or "not found" in said.lower() or "no session" in said.lower():
                    return True
            except Refused as exc:
                said = str(exc)
            logger.warning("colab machine %s did not stop (try %d): %s", name, attempt + 1, _end(said, 200))
            time.sleep(attempt * 2)
        return False

    def release_all(self) -> List[str]:
        """Stop every machine of ours that is still there, for after a crash. Returns the ones that would not stop."""
        if self.out.dry_run or not self.s.colab_credentials:
            return []
        _, said = self._colab("sessions")
        return [n for n in sorted(set(re.findall(rf"{MARK}\d+", said))) if not self._release(n)]

    def _no_keys(self, text: str) -> None:
        """The agents never see a key, so this should never happen; it is checked because Colab is somebody else's computer."""
        keys = [v for n, v in self.s.model_dump().items() if isinstance(v, str) and len(v) >= 12 and re.search(r"key|token|password|secret", n)]
        if any(k in text for k in keys):
            raise Refused("there is a key in that script; keys never go to Colab")

    def _may_sell(self, script: str, models: str) -> None:
        """Every Hugging Face model the script names has to have a licence that lets the studio sell the result."""
        # shortcut: finds models by their "maker/name" in the script; a name put together at run time slips through, hence the rule in the prompt
        named = set(re.findall(r"(?:from_pretrained|from_single_file|snapshot_download|hf_hub_download|pipeline|load_model|repo_id|model|model_id|model_name)\s*[=(]\s*[^\"'\n]{0,40}[\"']([\w.-]+/[\w.-]+)[\"']", script))
        named |= set(re.findall(r"[\w.-]+/[\w.-]+", models)) | {f"{a}/{b}" for a, b in re.findall(r"huggingface\.co/([\w.-]+)/([\w.-]+)", script) if a not in ("datasets", "spaces", "api")}
        for model in sorted(named):
            try:
                with httpx.Client(timeout=20, transport=self.transport, follow_redirects=True) as client:
                    tags = client.get(f"https://huggingface.co/api/models/{model}").raise_for_status().json().get("tags", [])
            except (httpx.HTTPError, ValueError, AttributeError) as exc:
                raise Refused(f"the licence of {model} could not be read ({type(exc).__name__}), so it was not run") from None
            licence = next((t.removeprefix("license:") for t in tags if str(t).startswith("license:")), "none given")
            if licence not in FREE_TO_SELL:
                raise Refused(f'{model} has the licence "{licence}", which may not let you sell what it makes. These do: {", ".join(sorted(FREE_TO_SELL))}')

    # -- what the agents hear ------------------------------------------------------------------------------------
    def how(self) -> str:
        """The tools that work right now, for the desk."""
        lines = []
        if self.draws:
            left = PICTURES_A_DAY - int(self.data["pictures"].get(now().strftime("%Y-%m-%d"), 0))
            lines.append(f'<picture file="product/sky.jpg">what it shows</picture>  a picture made by FLUX.1-schnell, 1024x1024, yours to sell ({left} left today). Nobody has looked at it yet.')
        if self.ready and not self.out.dry_run:
            lines.append('<colab to="product" gpu="T4" minutes="10" models="maker/name">a Python script</colab>  runs on a Linux machine with internet, for what cannot be written as text:\n'
                         "   pictures, music, voice, video, anything. !pip install does not work in it; use subprocess. What the script puts in /content/out comes back into that folder.\n"
                         f"   gpu: none, {', '.join(GPUS)} (stronger ones use up units faster). Only models whose licence lets you sell the result. {self.told()}")
        return "\n".join(lines)

    def told(self) -> str:
        jobs = "; ".join(f"{j['at'][:10]} {j['who']}: {j['minutes']} min on {j['gpu']}, {j['units'] if j['units'] is not None else '?'} units" for j in self.data["jobs"][-4:])
        return f"Units left: {self.data['balance'] if self.data['balance'] is not None else 'unknown'}; when they are gone, they are gone." + (f" Earlier jobs: {jobs}." if jobs else "")


def _end(text: str, size: int) -> str:
    text = text.strip()
    return text if len(text) <= size else "[...] " + text[-size:]


def _unzip(path: Path) -> Dict[str, bytes]:
    """The files of a job. The names come from another computer, so only plain ones count; the desk checks them again."""
    out: Dict[str, bytes] = {}
    total = 0
    try:
        with zipfile.ZipFile(io.BytesIO(path.read_bytes())) as zf:
            for info in zf.infolist():
                name = info.filename.replace("\\", "/")
                total += info.file_size
                if info.is_dir() or name.startswith("/") or ".." in name.split("/"):
                    continue
                if len(out) >= MAX_FILES or total > MAX_BYTES:
                    raise Refused(f"the job left more than {MAX_FILES} files or {MAX_BYTES // 1_000_000} MB; make it smaller")
                out[name] = zf.read(info)
    except zipfile.BadZipFile:
        raise Refused("the files did not arrive whole") from None
    return out


if __name__ == "__main__":  # the workflow's last step: `python -m avc.machines release`, also after a crash
    s = Settings()
    stuck = Machines(s, Outside(dry_run=s.dry_run), Book(s.state)).release_all() if s.colab_credentials else []
    if stuck:
        print("::error::These Colab machines did not stop and use units: " + ", ".join(stuck))
    sys.exit(bool(stuck))
