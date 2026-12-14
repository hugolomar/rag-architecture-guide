"""Unit tests for Langfuse prompt seeding and scripts/up.sh startup mode flags."""

import json
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest

from src.domain.prompts import (
    DEFAULT_PROMPT_NAME,
    DEFAULT_SYSTEM_TEMPLATE,
    DEFAULT_USER_TEMPLATE,
)

pytestmark = pytest.mark.unit

ROOT = Path(__file__).resolve().parents[2]
UP_SCRIPT = ROOT / "scripts" / "up.sh"


# ==========================================
# PROMPT SEEDER PARITY & IDEMPOTENCY
# ==========================================


def test_seed_langfuse_prompts_baseline_matches_domain_fallback_verbatim() -> None:
    """Seeder baseline prompt text matches DEFAULT_SYSTEM_TEMPLATE and DEFAULT_USER_TEMPLATE."""
    from scripts.seed_langfuse_prompts import BASELINE_SYSTEM_TEMPLATE, BASELINE_USER_TEMPLATE

    assert BASELINE_SYSTEM_TEMPLATE == DEFAULT_SYSTEM_TEMPLATE
    assert BASELINE_USER_TEMPLATE == DEFAULT_USER_TEMPLATE


def test_seed_langfuse_prompts_creates_once_and_skips_when_already_present() -> None:
    """Seeder creates v1 with staging/production labels once and is a no-op on re-run."""
    from scripts.seed_langfuse_prompts import seed_baseline_prompt

    created_payloads: list[dict[str, Any]] = []
    prompt_exists = [False]

    class _Handler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:
            _ = (format, args)

        def do_GET(self) -> None:
            if prompt_exists[0]:
                body = json.dumps({"name": DEFAULT_PROMPT_NAME, "version": 1}).encode("utf-8")
                self.send_response(200)
            else:
                body = json.dumps({"message": "Not found"}).encode("utf-8")
                self.send_response(404)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_POST(self) -> None:
            length = int(self.headers.get("Content-Length", "0"))
            payload = json.loads(self.rfile.read(length).decode("utf-8"))
            created_payloads.append(payload)
            prompt_exists[0] = True
            body = json.dumps({"name": DEFAULT_PROMPT_NAME, "version": 1}).encode("utf-8")
            self.send_response(201)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.server_address[1]}"

    try:
        first_created = seed_baseline_prompt(
            langfuse_url=base_url,
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            prompt_name=DEFAULT_PROMPT_NAME,
        )
        second_created = seed_baseline_prompt(
            langfuse_url=base_url,
            public_key="pk-lf-test",
            secret_key="sk-lf-test",
            prompt_name=DEFAULT_PROMPT_NAME,
        )
    finally:
        server.shutdown()

    assert first_created is True
    assert second_created is False
    assert len(created_payloads) == 1
    assert created_payloads[0]["name"] == DEFAULT_PROMPT_NAME
    assert created_payloads[0]["type"] == "chat"
    assert created_payloads[0]["labels"] == ["staging", "production"]


def test_seed_langfuse_prompts_main_exits_nonzero_when_unreachable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """CLI entrypoint returns exit code 1 when Langfuse cannot be reached."""
    from scripts.seed_langfuse_prompts import main

    monkeypatch.setenv("LANGFUSE_URL", "http://127.0.0.1:9")
    monkeypatch.setenv("LANGFUSE_PUBLIC_KEY", "pk-lf-test")
    monkeypatch.setenv("LANGFUSE_SECRET_KEY", "sk-lf-test")
    assert main() == 1


# ==========================================
# STARTUP SCRIPT MODE FLAGS
# ==========================================


@pytest.mark.parametrize(
    "flags",
    [
        ["--core-only", "--ai-observability"],
        ["--core-only", "--all"],
        ["--ai-observability", "--all"],
    ],
)
def test_up_script_rejects_conflicting_mode_flags(flags: list[str]) -> None:
    """scripts/up.sh exits 1 with usage error when conflicting mode flags are passed."""
    proc = subprocess.run(
        ["bash", str(UP_SCRIPT), *flags],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 1
    assert (
        "mutually exclusive" in proc.stderr.lower()
        or "usage" in proc.stdout.lower() + proc.stderr.lower()
    )


def test_up_script_help_lists_all_four_modes() -> None:
    """scripts/up.sh --help documents --core-only, --ai-observability, --all, and --ingest."""
    proc = subprocess.run(
        ["bash", str(UP_SCRIPT), "--help"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    for flag in ("--ingest", "--core-only", "--ai-observability", "--all"):
        assert flag in proc.stdout
