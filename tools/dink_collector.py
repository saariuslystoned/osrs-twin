#!/usr/bin/env python3
"""Localhost-only (127.0.0.1) sanitized webhook collector for unmodified RuneLite Dink events.

Strictly read-only passive telemetry recorder:
  - Refuses non-loopback bind addresses fail-closed (127.0.0.1 / ::1 only).
  - Accepts both `application/json` and `multipart/form-data` (`payload_json`) POSTs from Dink.
  - Strips sensitive fields (tokens, cookies, webhooks, IPs, emails, account hashes, raw image bytes).
  - Optionally pseudonymizes player names via truncated SHA-256 (enabled by default).
  - Appends sanitized JSONL golden traces for offline replay/evaluation.
  - Zero game input automation, zero credential access.
"""

from __future__ import annotations

import argparse
import datetime as dt
import email.parser
import email.policy
import hashlib
import json
import os
import re
import sys
import threading
import urllib.parse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, TextIO

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})
DEFAULT_OUTPUT_JSONL = Path(os.environ.get("FREERUNESCAPE_RUNS_DIR", "/tmp/freerunescape-runs")) / "dink-traces.jsonl"
# Dink captures Retina PNG screenshots up to 8 MB before downscaling; allow 16 MiB envelope.
MAX_BODY_BYTES = 16 * 1024 * 1024

SENSITIVE_KEY_RE = re.compile(
    r"(?:token|secret|password|cookie|authorization|webhook|api[_-]?key|session|"
    r"account[_-]?hash|client[_-]?ip|ip[_-]?address|^ip$|email|discord[_-]?id|user[_-]?id|^jx_)",
    re.I,
)

SENSITIVE_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bey" + r"J[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"https?://(?:discord(?:app)?\.com)/api/webhooks/[^\s\"']+"),
    re.compile(r"(?:\b\d{1,3}\.){3}\d{1,3}\b"),
)


def _pseudonymize(value: str) -> str:
    digest = hashlib.sha256(value.encode("utf-8")).hexdigest()[:12]
    return f"player_{digest}"


def _scrub_string(value: str) -> str:
    out = value
    for pat in SENSITIVE_VALUE_PATTERNS:
        out = pat.sub("<redacted>", out)
    return out


def sanitize_dink_payload(
    payload: dict[str, Any],
    *,
    redact_player: bool = True,
    received_at_utc: str | None = None,
) -> dict[str, Any]:
    """Recursively strip tokens/IPs/webhooks/PII from a Dink webhook event dict."""
    if not isinstance(payload, dict):
        raise ValueError("Dink payload must be a JSON object")

    def clean(obj: Any) -> Any:
        if isinstance(obj, dict):
            result: dict[str, Any] = {}
            for k, v in obj.items():
                key = str(k)
                if SENSITIVE_KEY_RE.search(key):
                    continue
                if redact_player and key.lower() in {"playername", "player_name", "rsn", "displayname"}:
                    if isinstance(v, str) and v.strip():
                        result[key] = _pseudonymize(v.strip())
                    continue
                result[key] = clean(v)
            return result
        if isinstance(obj, list):
            return [clean(item) for item in obj]
        if isinstance(obj, str):
            return _scrub_string(obj)
        if isinstance(obj, (int, float, bool)) or obj is None:
            return obj
        return str(obj)

    sanitized = clean(payload)
    return {
        "schema_version": "freerunescape.dink.v1",
        "received_at_utc": received_at_utc or dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z"),
        "event_type": sanitized.get("type", "UNKNOWN"),
        "event": sanitized,
    }


def extract_dink_json(content_type: str, body: bytes) -> dict[str, Any]:
    """Parse either plain JSON or Dink multipart/form-data (`payload_json`) webhook bodies."""
    ctype = (content_type or "").lower()
    if "multipart/form-data" in ctype:
        raw_msg = f"Content-Type: {content_type}\r\nMIME-Version: 1.0\r\n\r\n".encode("utf-8") + body
        msg = email.parser.BytesParser(policy=email.policy.default).parsebytes(raw_msg)
        for part in msg.iter_parts():
            if part.get_param("name", header="content-disposition") == "payload_json":
                payload_bytes = part.get_payload(decode=True) or b""
                parsed = json.loads(payload_bytes.decode("utf-8"))
                if not isinstance(parsed, dict):
                    raise ValueError("payload_json must decode to a JSON object")
                return parsed
        raise ValueError("multipart body missing payload_json field")

    parsed = json.loads(body.decode("utf-8"))
    if not isinstance(parsed, dict):
        raise ValueError("JSON body must decode to an object")
    return parsed


def _read_chunked_body(rfile: Any, max_bytes: int) -> bytes:
    """Decode an HTTP/1.1 Transfer-Encoding: chunked request body with a strict size cap."""
    chunks: list[bytes] = []
    total = 0
    while True:
        size_line = rfile.readline(1024)
        if not size_line:
            raise ValueError("unexpected EOF reading chunk size")
        size_token = size_line.split(b";", 1)[0].strip()
        try:
            chunk_size = int(size_token, 16)
        except ValueError as exc:
            raise ValueError("invalid chunk size") from exc
        if chunk_size < 0:
            raise ValueError("negative chunk size")
        if chunk_size == 0:
            # Consume trailing headers up to blank line
            while True:
                trailer = rfile.readline(4096)
                if not trailer or trailer in (b"\r\n", b"\n"):
                    break
            break
        total += chunk_size
        if total > max_bytes:
            raise OverflowError("chunked payload exceeds max_bytes")
        data = rfile.read(chunk_size)
        if len(data) != chunk_size:
            raise ValueError("truncated chunk body")
        chunks.append(data)
        crlf = rfile.read(2)
        if crlf != b"\r\n":
            raise ValueError("missing chunk CRLF terminator")
    return b"".join(chunks)


def create_dink_server(
    output_jsonl: Path,
    *,
    host: str = "127.0.0.1",
    port: int = 8765,
    redact_player: bool = True,
    log_stream: TextIO | None = None,
) -> ThreadingHTTPServer:
    """Create a loopback-only HTTP server that appends sanitized Dink events to JSONL."""
    if host not in LOOPBACK_HOSTS:
        raise ValueError(f"Refusing non-loopback bind host '{host}'; only 127.0.0.1/localhost/::1 allowed")

    output_jsonl = Path(output_jsonl)
    output_jsonl.parent.mkdir(parents=True, exist_ok=True)
    write_lock = threading.Lock()
    stream = log_stream if log_stream is not None else sys.stderr

    def log_sanitized(method: str, path_only: str, content_type: str, body_len: int, status: int, detail: str) -> None:
        ts = dt.datetime.now(dt.timezone.utc).isoformat().replace("+00:00", "Z")
        ct_clean = (content_type or "-").split(";", 1)[0].strip() or "-"
        entry = {
            "ts": ts,
            "method": method,
            "path": path_only,
            "content_type": ct_clean,
            "bytes": body_len,
            "status": status,
            "detail": detail,
        }
        with write_lock:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")
            stream.flush()

    class DinkWebhookHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # Suppressed; we emit sanitized structured logs without client IPs

        def _send_json(self, status: int, data: dict[str, Any]) -> None:
            raw = json.dumps(data).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def do_GET(self) -> None:  # noqa: N802
            path_only = urllib.parse.urlsplit(self.path).path
            if path_only == "/health":
                self._send_json(200, {"ok": True, "bind": host, "read_only": True, "redact_player": redact_player})
                log_sanitized("GET", path_only, "", 0, 200, "health")
            else:
                self._send_json(404, {"ok": False, "error": "not_found"})
                log_sanitized("GET", path_only, "", 0, 404, "not_found")

        def do_POST(self) -> None:  # noqa: N802
            path_only = urllib.parse.urlsplit(self.path).path
            ctype = self.headers.get("Content-Type", "")
            if path_only not in ("/", "/webhook", "/dink"):
                self._send_json(404, {"ok": False, "error": "not_found"})
                log_sanitized("POST", path_only, ctype, 0, 404, "not_found")
                return

            transfer_encoding = (self.headers.get("Transfer-Encoding") or "").lower()
            if "chunked" in transfer_encoding:
                try:
                    body = _read_chunked_body(self.rfile, MAX_BODY_BYTES)
                except OverflowError:
                    self._send_json(413, {"ok": False, "error": "payload_size_out_of_bounds"})
                    log_sanitized("POST", path_only, ctype, 0, 413, "chunked_too_large")
                    return
                except ValueError as exc:
                    self._send_json(400, {"ok": False, "error": f"invalid_chunked_body: {exc}"})
                    log_sanitized("POST", path_only, ctype, 0, 400, "invalid_chunked_body")
                    return
            else:
                try:
                    length = int(self.headers.get("Content-Length", "0"))
                except ValueError:
                    self._send_json(400, {"ok": False, "error": "invalid_content_length"})
                    log_sanitized("POST", path_only, ctype, 0, 400, "invalid_content_length")
                    return
                if length <= 0 or length > MAX_BODY_BYTES:
                    self._send_json(413, {"ok": False, "error": "payload_size_out_of_bounds"})
                    log_sanitized("POST", path_only, ctype, length, 413, "payload_size_out_of_bounds")
                    return
                body = self.rfile.read(length)

            try:
                raw_event = extract_dink_json(ctype, body)
                record = sanitize_dink_payload(raw_event, redact_player=redact_player)
            except (ValueError, json.JSONDecodeError, UnicodeDecodeError) as exc:
                self._send_json(400, {"ok": False, "error": f"invalid_payload: {exc}"})
                log_sanitized("POST", path_only, ctype, len(body), 400, "invalid_payload")
                return

            line = json.dumps(record, sort_keys=True) + "\n"
            with write_lock:
                with output_jsonl.open("a", encoding="utf-8") as fh:
                    fh.write(line)

            self._send_json(200, {"ok": True, "event_type": record["event_type"]})
            log_sanitized("POST", path_only, ctype, len(body), 200, f"event:{record['event_type']}")

    return ThreadingHTTPServer((host, port), DinkWebhookHandler)


def mock_dink_event(*, redact_player: bool = True) -> dict[str, Any]:
    """Return an offline sanitized mock Dink event for testing and demos."""
    raw = {
        "type": "LOOT",
        "playerName": "MockLumbridgeTester",
        "accountType": "NORMAL",
        "world": 301,
        "extra": {
            "source": "Chicken",
            "category": "NPC",
            "items": [
                {"id": 526, "name": "Bones", "quantity": 1, "priceEach": 95},
                {"id": 314, "name": "Feather", "quantity": 12, "priceEach": 3},
            ],
        },
    }
    return sanitize_dink_payload(raw, redact_player=redact_player, received_at_utc="2026-01-01T00:00:00Z")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Localhost-only sanitized RuneLite Dink webhook trace collector")
    parser.add_argument("--host", default="127.0.0.1", help="Loopback bind host (127.0.0.1 only)")
    parser.add_argument("--port", type=int, default=8765, help="Local TCP port")
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT_JSONL, help="Output JSONL trace file")
    parser.add_argument("--mock", action="store_true", help="Emit an offline sanitized mock Dink event and exit")
    parser.add_argument(
        "--keep-player-name",
        action="store_true",
        help="Keep raw playerName instead of SHA-256 pseudonymizing it",
    )
    args = parser.parse_args(argv)

    if args.mock:
        print(json.dumps(mock_dink_event(redact_player=not args.keep_player_name), indent=2))
        return 0

    server = create_dink_server(
        args.output,
        host=args.host,
        port=args.port,
        redact_player=not args.keep_player_name,
    )
    print(f"Listening on http://{args.host}:{server.server_port}/webhook -> {args.output} (loopback read-only)")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
