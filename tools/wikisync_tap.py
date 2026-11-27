#!/usr/bin/env python3
"""Read-only localhost client for the RuneLite WikiSync plugin (127.0.0.1:37767..37776).

Strictly READ-ONLY observation while a human plays manually:
- Connects ONLY to loopback (127.0.0.1) on WikiSync's local WebSocket port range.
- Performs zero input synthesis, zero client mutation, and reads zero credentials.
- Strips plaintext player names and any unexpected token/IP fields by default.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import os
import secrets
import socket
import struct
import sys
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

WIKISYNC_HOST = "127.0.0.1"
WIKISYNC_PORT_START = 37767
WIKISYNC_PORT_END = 37776
WS_MAGIC_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

FORBIDDEN_KEY_SUBSTRINGS = (
    "token",
    "cookie",
    "secret",
    "password",
    "session",
    "authorization",
    "auth",
    "webhook",
    "email",
    "ip_addr",
    "ipaddress",
    "account_hash",
)

IDENTITY_KEYS = {
    "username",
    "rsn",
    "display_name",
    "displayname",
    "player_name",
    "playername",
    "player",
    "account",
    "ip",
}


def _salted_hash(value: str, salt: str) -> str:
    digest = hashlib.sha256(f"{salt}:{value}".encode("utf-8")).hexdigest()
    return digest[:16]


def sanitize_wikisync_payload(
    payload: Any,
    *,
    include_player_hash: bool = False,
    salt: Optional[str] = None,
) -> Any:
    """Recursively strip plaintext player identity and sensitive keys from a payload."""
    active_salt = salt if salt is not None else secrets.token_hex(8)
    return _sanitize_node(payload, include_player_hash=include_player_hash, salt=active_salt)


def _sanitize_node(node: Any, *, include_player_hash: bool, salt: str) -> Any:
    if isinstance(node, list):
        return [_sanitize_node(item, include_player_hash=include_player_hash, salt=salt) for item in node]
    if not isinstance(node, dict):
        return node

    cleaned: Dict[str, Any] = {}
    for key, value in node.items():
        lower_key = str(key).lower()
        if any(bad in lower_key for bad in FORBIDDEN_KEY_SUBSTRINGS):
            continue
        if lower_key in IDENTITY_KEYS:
            if include_player_hash and isinstance(value, str) and value.strip():
                cleaned["player_hash"] = _salted_hash(value.strip(), salt)
            continue
        cleaned[str(key)] = _sanitize_node(value, include_player_hash=include_player_hash, salt=salt)
    return cleaned


def build_handshake_request(host: str, port: int, path: str = "/") -> Tuple[bytes, str]:
    """Build a minimal RFC 6455 WebSocket HTTP Upgrade request.

    Uses ``Origin: http://localhost`` because RuneLite WikiSync's WebSocketManager
    allowlists the literal hostname ``localhost`` (not ``127.0.0.1``).
    """
    sec_key = base64.b64encode(os.urandom(16)).decode("ascii")
    lines = [
        f"GET {path} HTTP/1.1",
        f"Host: {host}:{port}",
        "Upgrade: websocket",
        "Connection: Upgrade",
        f"Sec-WebSocket-Key: {sec_key}",
        "Sec-WebSocket-Version: 13",
        "Origin: http://localhost",
        "",
        "",
    ]
    return "\r\n".join(lines).encode("ascii"), sec_key


def compute_accept_key(sec_key: str) -> str:
    """Compute the expected Sec-WebSocket-Accept header per RFC 6455."""
    digest = hashlib.sha1((sec_key + WS_MAGIC_GUID).encode("ascii")).digest()
    return base64.b64encode(digest).decode("ascii")


def verify_handshake_response(raw_response: bytes, sec_key: str) -> bool:
    """Validate an HTTP 101 Switching Protocols response and accept key."""
    try:
        header_text = raw_response.decode("latin-1")
    except Exception:
        return False
    lines = header_text.split("\r\n")
    if not lines or "101" not in lines[0]:
        return False
    headers: Dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    expected = compute_accept_key(sec_key)
    return (
        headers.get("upgrade", "").lower() == "websocket"
        and headers.get("sec-websocket-accept", "") == expected
    )


def encode_ws_frame(payload: bytes, *, opcode: int = 0x1, masked: bool = True) -> bytes:
    """Encode a single FIN WebSocket frame (client-to-server frames MUST be masked)."""
    first_byte = 0x80 | (opcode & 0x0F)
    mask_bit = 0x80 if masked else 0x00
    length = len(payload)

    header = bytearray([first_byte])
    if length < 126:
        header.append(mask_bit | length)
    elif length < 65536:
        header.append(mask_bit | 126)
        header.extend(struct.pack("!H", length))
    else:
        header.append(mask_bit | 127)
        header.extend(struct.pack("!Q", length))

    if masked:
        mask_key = os.urandom(4)
        header.extend(mask_key)
        masked_payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
        return bytes(header) + masked_payload
    return bytes(header) + payload


def _recv_exact(sock: socket.socket, count: int, leftover: Optional[bytearray] = None) -> bytes:
    chunks = bytearray()
    if leftover:
        take = min(count, len(leftover))
        chunks.extend(leftover[:take])
        del leftover[:take]
    while len(chunks) < count:
        chunk = sock.recv(count - len(chunks))
        if not chunk:
            raise ConnectionError("Unexpected EOF while reading WebSocket frame")
        chunks.extend(chunk)
    return bytes(chunks)


def recv_ws_frame(sock: socket.socket, leftover: Optional[bytearray] = None) -> Tuple[int, bytes]:
    """Read a single WebSocket frame from a connected socket, consuming any buffered prefix first."""
    b1, b2 = _recv_exact(sock, 2, leftover)
    opcode = b1 & 0x0F
    is_masked = bool(b2 & 0x80)
    length = b2 & 0x7F
    if length == 126:
        (length,) = struct.unpack("!H", _recv_exact(sock, 2, leftover))
    elif length == 127:
        (length,) = struct.unpack("!Q", _recv_exact(sock, 8, leftover))

    mask_key = _recv_exact(sock, 4, leftover) if is_masked else b""
    payload = _recv_exact(sock, length, leftover) if length > 0 else b""
    if is_masked:
        payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return opcode, payload


def _read_http_header_and_leftover(sock: socket.socket) -> Tuple[bytes, bytearray]:
    """Read an HTTP header block and return ``(header_bytes, leftover_bytes)`` without dropping coalesced frames."""
    buf = bytearray()
    while b"\r\n\r\n" not in buf:
        chunk = sock.recv(4096)
        if not chunk:
            break
        buf.extend(chunk)
        if len(buf) > 16384:
            raise ConnectionError("HTTP handshake header exceeded 16 KiB limit")
    idx = buf.find(b"\r\n\r\n")
    if idx == -1:
        return bytes(buf), bytearray()
    end = idx + 4
    return bytes(buf[:end]), bytearray(buf[end:])


def _read_http_header(sock: socket.socket) -> bytes:
    header, _ = _read_http_header_and_leftover(sock)
    return header


def probe_wikisync_ports(
    ports: Iterable[int] = range(WIKISYNC_PORT_START, WIKISYNC_PORT_END + 1),
    *,
    timeout: float = 0.25,
) -> List[int]:
    """Return listening localhost ports in WikiSync's range (127.0.0.1 only)."""
    open_ports: List[int] = []
    for port in ports:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            if sock.connect_ex((WIKISYNC_HOST, int(port))) == 0:
                open_ports.append(int(port))
    return open_ports


def fetch_wikisync_snapshot(
    port: int,
    *,
    timeout: float = 2.0,
    include_player_hash: bool = False,
) -> Dict[str, Any]:
    """Connect to a local WikiSync WebSocket on 127.0.0.1:<port> and fetch one player snapshot."""
    with socket.create_connection((WIKISYNC_HOST, int(port)), timeout=timeout) as sock:
        sock.settimeout(timeout)
        req, sec_key = build_handshake_request(WIKISYNC_HOST, int(port))
        sock.sendall(req)
        raw_resp, leftover = _read_http_header_and_leftover(sock)
        if not verify_handshake_response(raw_resp, sec_key):
            raise ConnectionError(f"Port {port} did not complete a valid WebSocket handshake")

        # WikiSync responds to GetPlayer (with sequenceId) with current skills/loadout/state JSON.
        query = json.dumps({"_wsType": "GetPlayer", "sequenceId": 1}).encode("utf-8")
        sock.sendall(encode_ws_frame(query, opcode=0x1, masked=True))

        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            opcode, payload = recv_ws_frame(sock, leftover)
            if opcode == 0x9:  # Ping -> reply Pong
                sock.sendall(encode_ws_frame(payload, opcode=0xA, masked=True))
                continue
            if opcode == 0x8:  # Close
                raise ConnectionError("WikiSync server closed the WebSocket before sending data")
            if opcode == 0x1:  # Text JSON frame
                parsed = json.loads(payload.decode("utf-8"))
                # Ignore unsolicited immediate post-connect UsernameChanged announcements.
                if isinstance(parsed, dict) and parsed.get("_wsType") == "UsernameChanged":
                    continue
                sanitized = sanitize_wikisync_payload(
                    parsed,
                    include_player_hash=include_player_hash,
                )
                return {
                    "schema": "freerunescape.wikisync.v1",
                    "source": "wikisync",
                    "host": WIKISYNC_HOST,
                    "port": int(port),
                    "ts_ms": int(time.time() * 1000),
                    "data": sanitized,
                }
        raise TimeoutError(f"Timed out waiting for WikiSync JSON payload on 127.0.0.1:{port}")


def mock_wikisync_snapshot(*, include_player_hash: bool = False) -> Dict[str, Any]:
    """Return an offline sanitized mock WikiSync snapshot for testing and demos."""
    raw_mock = {
        "_wsType": "Player",
        "username": "MockLumbridgeTester",
        "world_type": "STANDARD",
        "skills": {
            "Attack": 10,
            "Strength": 10,
            "Defence": 10,
            "Hitpoints": 15,
            "Ranged": 1,
            "Prayer": 1,
            "Magic": 1,
        },
        "equipment": {
            "weapon": {"id": 1323, "name": "Iron scimitar", "attack_speed_ticks": 4},
            "shield": {"id": 1173, "name": "Bronze sq shield"},
        },
        "quests": {
            "Cook's Assistant": "FINISHED",
            "Sheep Shearer": "IN_PROGRESS",
        },
        "achievement_diaries": {
            "Lumbridge & Draynor": {"easy": False},
        },
    }
    return {
        "schema": "freerunescape.wikisync.v1",
        "source": "wikisync_mock",
        "host": WIKISYNC_HOST,
        "port": WIKISYNC_PORT_START,
        "ts_ms": 1700000000000,
        "data": sanitize_wikisync_payload(
            raw_mock,
            include_player_hash=include_player_hash,
            salt="mock-fixed-salt",
        ),
    }


def format_dink_setup_guide(collector_url: str = "http://127.0.0.1:8765/dink") -> str:
    """Return the Tier 1 zero-code RuneLite Dink -> dink_collector.py setup guide."""
    return "\n".join(
        [
            "=== Tier 1 Zero-Code Live Telemetry Setup (Dink + WikiSync) ===",
            "Strictly read-only while playing manually in unmodified RuneLite.",
            "",
            "1. Start the localhost Dink collector in a terminal:",
            "     python3 -m tools.dink_collector --port 8765",
            "",
            "2. In RuneLite -> Plugin Hub (wrench icon -> Plugin Hub):",
            "   a) Install & enable 'WikiSync' (exposes local read-only WS on 127.0.0.1:37767..37776).",
            "   b) Install & enable 'Dink'.",
            "",
            "3. Configure Dink -> Settings:",
            f"   - Primary Webhook URL: {collector_url}",
            "   - Enable event types you want traced (Loot, Level Up, Quest, Combat Achievement, Death).",
            "   - Keep 'Send Image' OFF for lean JSON-only traces.",
            "",
            "4. Verify live WikiSync read-only tap:",
            "     python3 -m tools.wikisync_tap --probe",
            "     python3 -m tools.wikisync_tap --out /tmp/freerunescape-runs/wikisync.jsonl",
        ]
    )


def append_ndjson(path: Path, record: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, separators=(",", ":")) + "\n")


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only localhost WikiSync client (127.0.0.1:37767..37776) + Dink setup guide."
    )
    parser.add_argument("--probe", action="store_true", help="Scan 127.0.0.1:37767..37776 for WikiSync")
    parser.add_argument("--port", type=int, default=None, help="Connect to a specific localhost WikiSync port")
    parser.add_argument("--mock", action="store_true", help="Use offline mock snapshot (zero network)")
    parser.add_argument("--out", type=Path, default=None, help="Append sanitized snapshot to an NDJSON file")
    parser.add_argument(
        "--include-player-hash",
        action="store_true",
        help="Opt-in salted SHA-256 prefix instead of omitting player identity entirely",
    )
    parser.add_argument("--dink-guide", action="store_true", help="Print Tier 1 Dink + WikiSync setup guide")
    parser.add_argument("--timeout", type=float, default=2.0, help="Socket timeout in seconds")
    args = parser.parse_args(argv)

    if args.dink_guide:
        print(format_dink_setup_guide())
        return 0

    if args.mock:
        snapshot = mock_wikisync_snapshot(include_player_hash=args.include_player_hash)
        if args.out is not None:
            append_ndjson(args.out.expanduser(), snapshot)
        print(json.dumps(snapshot, indent=2))
        return 0

    if args.probe:
        ports = probe_wikisync_ports(timeout=min(args.timeout, 0.5))
        print(json.dumps({"host": WIKISYNC_HOST, "open_ports": ports}, indent=2))
        return 0

    target_port = args.port
    if target_port is None:
        ports = probe_wikisync_ports(timeout=min(args.timeout, 0.5))
        if not ports:
            print(
                json.dumps(
                    {
                        "ok": False,
                        "error": "No WikiSync WebSocket listening on 127.0.0.1:37767..37776",
                        "hint": "Enable the WikiSync plugin in RuneLite or pass --mock for offline testing.",
                    },
                    indent=2,
                ),
                file=sys.stderr,
            )
            return 1
        target_port = ports[0]

    try:
        snapshot = fetch_wikisync_snapshot(
            target_port,
            timeout=args.timeout,
            include_player_hash=args.include_player_hash,
        )
    except Exception as exc:
        print(json.dumps({"ok": False, "port": target_port, "error": str(exc)}, indent=2), file=sys.stderr)
        return 1

    if args.out is not None:
        append_ndjson(args.out.expanduser(), snapshot)
    print(json.dumps(snapshot, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
