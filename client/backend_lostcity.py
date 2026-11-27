"""Clean-room LostCityRS (rev 274) `:43594` TCP protocol backend (`lostcity`).

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0

Connects exclusively to a local self-hosted MIT LostCityRS/Engine-TS server
(`127.0.0.1` / `localhost` only — hard-refuses non-loopback hosts).
Includes an offline loopback `MockLostCityServer` for zero-network unit tests.
"""

from __future__ import annotations

import secrets
import socket
import struct
import threading
import time
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from atlas.query import AtlasDB
from sim.pathfinding import Coord, TileMap, has_line_of_sight, has_line_of_walk

from .backend_base import ActionResult, WorldBackend

# LostCityRS rev 274 ClientGameProt opcode table
CLIENT_NO_TIMEOUT = 120
CLIENT_OPNPC1 = 236
CLIENT_OPLOC1 = 215
CLIENT_OPOBJ1 = 247
CLIENT_MOVE_GAMECLICK = 207
CLIENT_CLIENT_CHEAT = 224
CLIENT_MESSAGE_PUBLIC = 253

# LostCityRS rev 274 ServerGameProt lengths (-1 = VAR_BYTE, -2 = VAR_SHORT)
SERVER_PROT_LENGTHS: Dict[int, int] = {
    3: -2,    # UPDATE_IGNORELIST
    10: 3,    # IF_SETHIDE
    15: 4,    # MIDI_JINGLE
    16: 2,    # IF_OPENSIDE
    17: -1,   # SET_PLAYER_OP
    23: 2,    # MIDI_SONG
    28: 6,    # IF_SETOBJECT
    32: 2,    # UPDATE_ZONE_PARTIAL_FOLLOWS
    34: 5,    # SYNTH_SOUND
    44: -2,   # IF_SETTEXT
    47: 0,    # RESET_ANIMS
    54: 4,    # IF_SETSCROLLPOS
    64: 4,    # CAM_SHAKE
    67: 2,    # UPDATE_RUNWEIGHT
    77: 6,    # IF_SETPOSITION
    83: 1,    # UPDATE_RUNENERGY
    88: 0,    # LOGOUT
    89: 2,    # UPDATE_REBOOT_TIMER
    90: 1,    # TUT_FLASH
    91: 10,   # LAST_LOGIN_INFO
    101: 0,   # CAM_RESET
    105: 6,   # UPDATE_STAT
    106: -2,  # UPDATE_INV_FULL
    114: 3,   # CHAT_FILTER_SETTINGS
    115: 0,   # UNSET_MAP_FLAG
    129: 4,   # IF_SETMODEL
    130: 2,   # TUT_OPEN
    133: 3,   # UPDATE_PID
    134: 4,   # IF_SETANIM
    142: 4,   # IF_SETNPCHEAD
    153: 2,   # UPDATE_ZONE_FULL_FOLLOWS
    156: 6,   # HINT_ARROW
    158: 4,   # IF_OPENMAIN_SIDE
    161: -1,  # MESSAGE_GAME
    166: 2,   # IF_OPENCHAT
    167: -2,  # PLAYER_INFO
    171: 0,   # IF_CLOSE
    172: -2,  # UPDATE_INV_PARTIAL
    183: 4,   # IF_SETCOLOUR
    185: 1,   # FRIENDLIST_LOADED
    190: 0,   # RESET_CLIENT_VARCACHE
    192: 2,   # IF_SETPLAYERHEAD
    194: 1,   # MINIMAP_TOGGLE
    195: -2,  # UPDATE_ZONE_PARTIAL_ENCLOSED
    197: -2,  # NPC_INFO
    200: 6,   # CAM_MOVETO
    203: 3,   # VARP_SMALL
    207: 1,   # SET_MULTIWAY
    210: 0,   # P_COUNTDIALOG
    211: 2,   # IF_OPENMAIN
    215: 3,   # IF_SETTAB
    227: 2,   # UPDATE_INV_STOP_TRANSMIT
    231: 4,   # REBUILD_NORMAL
    233: 6,   # CAM_LOOKAT
    235: -1,  # MESSAGE_PRIVATE
    240: 2,   # IF_OPENOVERLAY
    241: 1,   # IF_SETTAB_ACTIVE
    245: 6,   # VARP_LARGE
    247: 9,   # UPDATE_FRIENDLIST
}

SKILL_NAMES_2004 = [
    "Attack", "Defence", "Strength", "Hitpoints", "Ranged", "Prayer", "Magic",
    "Cooking", "Woodcutting", "Fletching", "Fishing", "Firemaking", "Crafting",
    "Smithing", "Mining", "Herblore", "Agility", "Thieving", "Slayer", "Farming",
    "Runecraft",
]


def _u32(v: int) -> int:
    return v & 0xFFFFFFFF


class Isaac32:
    """Bit-exact 32-bit ISAAC stream cipher matching RS2 / LostCityRS `Isaac.ts`."""

    def __init__(self, seed: Optional[List[int]] = None) -> None:
        self.count = 0
        self.rsl = [0] * 256
        self.mem = [0] * 256
        self.a = 0
        self.b = 0
        self.c = 0
        if seed:
            for i, v in enumerate(seed[:256]):
                self.rsl[i] = _u32(v)
        self._init()

    def _init(self) -> None:
        a = b = c = d = e = f = g = h = 0x9E3779B9
        for _ in range(4):
            a = _u32(a ^ _u32(b << 11)); d = _u32(d + a); b = _u32(b + c)
            b = _u32(b ^ (c >> 2)); e = _u32(e + b); c = _u32(c + d)
            c = _u32(c ^ _u32(d << 8)); f = _u32(f + c); d = _u32(d + e)
            d = _u32(d ^ (e >> 16)); g = _u32(g + d); e = _u32(e + f)
            e = _u32(e ^ _u32(f << 10)); h = _u32(h + e); f = _u32(f + g)
            f = _u32(f ^ (g >> 4)); a = _u32(a + f); g = _u32(g + h)
            g = _u32(g ^ _u32(h << 8)); b = _u32(b + g); h = _u32(h + a)
            h = _u32(h ^ (a >> 9)); c = _u32(c + h); a = _u32(a + b)

        for pass_idx in range(2):
            src = self.rsl if pass_idx == 0 else self.mem
            for i in range(0, 256, 8):
                a = _u32(a + src[i]); b = _u32(b + src[i + 1])
                c = _u32(c + src[i + 2]); d = _u32(d + src[i + 3])
                e = _u32(e + src[i + 4]); f = _u32(f + src[i + 5])
                g = _u32(g + src[i + 6]); h = _u32(h + src[i + 7])

                a = _u32(a ^ _u32(b << 11)); d = _u32(d + a); b = _u32(b + c)
                b = _u32(b ^ (c >> 2)); e = _u32(e + b); c = _u32(c + d)
                c = _u32(c ^ _u32(d << 8)); f = _u32(f + c); d = _u32(d + e)
                d = _u32(d ^ (e >> 16)); g = _u32(g + d); e = _u32(e + f)
                e = _u32(e ^ _u32(f << 10)); h = _u32(h + e); f = _u32(f + g)
                f = _u32(f ^ (g >> 4)); a = _u32(a + f); g = _u32(g + h)
                g = _u32(g ^ _u32(h << 8)); b = _u32(b + g); h = _u32(h + a)
                h = _u32(h ^ (a >> 9)); c = _u32(c + h); a = _u32(a + b)

                self.mem[i : i + 8] = [a, b, c, d, e, f, g, h]

        self._isaac()
        self.count = 256

    def _isaac(self) -> None:
        self.c = _u32(self.c + 1)
        self.b = _u32(self.b + self.c)
        for i in range(256):
            x = self.mem[i]
            m = i & 3
            if m == 0:
                self.a = _u32(self.a ^ _u32(self.a << 13))
            elif m == 1:
                self.a = _u32(self.a ^ (self.a >> 6))
            elif m == 2:
                self.a = _u32(self.a ^ _u32(self.a << 2))
            else:
                self.a = _u32(self.a ^ (self.a >> 16))
            self.a = _u32(self.a + self.mem[(i + 128) & 0xFF])
            y = _u32(self.mem[(x >> 2) & 0xFF] + self.a + self.b)
            self.mem[i] = y
            self.b = _u32(self.mem[((y >> 8) >> 2) & 0xFF] + x)
            self.rsl[i] = self.b

    def next_int(self) -> int:
        if self.count == 0:
            self._isaac()
            self.count = 255
        else:
            self.count -= 1
        return self.rsl[self.count]


def _recv_exact(sock: socket.socket, n: int) -> bytes:
    buf = bytearray()
    while len(buf) < n:
        chunk = sock.recv(n - len(buf))
        if not chunk:
            raise ConnectionError("LostCityRS socket closed")
        buf.extend(chunk)
    return bytes(buf)


def _encode_rsa_block(plain: bytes, rsa_exp: Optional[int], rsa_mod: Optional[int]) -> bytes:
    """Apply textbook RSA encryption when a local sandbox public key is provided, else raw."""
    if rsa_exp is None or rsa_mod is None:
        return bytes([len(plain)]) + plain
    m = int.from_bytes(plain, "big")
    if m >= rsa_mod:
        raise ValueError(f"RSA login payload ({len(plain)} B) exceeds modulus capacity ({(rsa_mod.bit_length() + 7) // 8} B)")
    c = pow(m, rsa_exp, rsa_mod)
    c_len = max(1, (c.bit_length() + 7) // 8)
    raw = c.to_bytes(c_len, "big")
    if raw[0] & 0x80:
        # Java/BigInteger signed positive prefix parity
        raw = b"\x00" + raw
    return bytes([len(raw)]) + raw


class LostCityBackend(WorldBackend):
    """Real localhost `:43594` RS2 protocol backend for self-hosted LostCityRS."""

    backend_name = "lostcity"

    def __init__(
        self,
        *,
        host: str = "127.0.0.1",
        port: int = 43594,
        web_port: int = 8888,
        username: str = "frspoc",
        password: str = "localdev",
        revision: int = 274,
        rsa_exp: Optional[int] = None,
        rsa_mod: Optional[int] = None,
        crc_bytes: Optional[bytes] = None,
        atlas: Optional[AtlasDB] = None,
    ) -> None:
        if host not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError(f"LostCityBackend only allows localhost connections, refused host={host!r}")
        self.host = host
        self.port = int(port)
        self.web_port = int(web_port)
        self.username = username[:12]
        self.password = password[:20]
        self.revision = int(revision)
        self.rsa_exp = rsa_exp
        self.rsa_mod = rsa_mod
        self.crc_bytes = crc_bytes
        self.atlas = atlas

        self._sock: Optional[socket.socket] = None
        self._enc: Optional[Isaac32] = None
        self._dec: Optional[Isaac32] = None
        self._lock = threading.RLock()

        self.connected = False
        self.tick = 0
        self.pid = -1
        self.staff_mod_level = 0
        self.zone_x = 50
        self.zone_z = 50
        self.x = 3222
        self.y = 3218
        self.plane = 0
        self.run_energy = 100
        self.skills: Dict[str, int] = {s: 1 for s in SKILL_NAMES_2004}
        self.skills["Hitpoints"] = 10
        self.xp: Dict[str, float] = {s.lower(): 0.0 for s in SKILL_NAMES_2004}
        self.xp["hitpoints"] = 1154.0
        self.varps: Dict[int, int] = {}
        self.chat_log: List[str] = []
        self.packets_rx = 0
        self.packets_tx = 0
        self.last_error: Optional[str] = None

    def _fetch_crc_bytes(self) -> bytes:
        if self.crc_bytes is not None and len(self.crc_bytes) >= 36:
            return self.crc_bytes[:36]
        url = f"http://{self.host}:{self.web_port}/crc0"
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                data = resp.read()
                if len(data) >= 36:
                    return data[:36]
        except Exception:
            pass
        return bytes(36)

    def connect(self, timeout_sec: float = 5.0) -> ActionResult:
        """Perform the full rev-274 `:43594` login handshake and ISAAC stream setup."""
        with self._lock:
            self.close()
            try:
                sock = socket.create_connection((self.host, self.port), timeout=timeout_sec)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)

                # Step 1: Opcode 14 + login server routing byte
                sock.sendall(bytes([14, 0]))
                _pad = _recv_exact(sock, 8)
                status = _recv_exact(sock, 1)[0]
                if status != 0:
                    sock.close()
                    self.last_error = f"Handshake rejected with status={status}"
                    return ActionResult(False, "connect", self.last_error)
                server_seed = _recv_exact(sock, 8)
                s_hi, s_lo = struct.unpack(">II", server_seed)

                # Step 2: Build ISAAC seeds & RSA login payload
                c_hi = secrets.randbits(31)
                c_lo = secrets.randbits(31)
                seeds = [c_hi, c_lo, s_hi, s_lo]
                rsa_plain = bytearray()
                rsa_plain.append(10)  # RS2 RSA magic byte
                for s in seeds:
                    rsa_plain.extend(struct.pack(">I", s))
                rsa_plain.extend(struct.pack(">I", 0))  # uid
                rsa_plain.extend(self.username.encode("latin-1") + b"\n")
                rsa_plain.extend(self.password.encode("latin-1") + b"\n")
                rsa_encoded = _encode_rsa_block(bytes(rsa_plain), self.rsa_exp, self.rsa_mod)

                crcs = self._fetch_crc_bytes()
                body = bytearray()
                if self.revision >= 255:
                    body.append(0xFF)
                    body.extend(struct.pack(">H", self.revision))
                else:
                    body.append(self.revision)
                body.append(0)  # info byte (highmem)
                body.extend(crcs)
                body.extend(rsa_encoded)

                # Opcode 16 (new login) + 1-byte length + body
                sock.sendall(bytes([16, len(body)]) + bytes(body))
                reply = _recv_exact(sock, 1)[0]
                if reply != 2:
                    sock.close()
                    self.last_error = f"Login refused with code={reply}"
                    return ActionResult(False, "connect", self.last_error, {"reply_code": reply})

                # Logged in! Read staffModLevel (1 byte) on rev 274 login response
                meta = _recv_exact(sock, 1)
                self.staff_mod_level = meta[0]

                self._enc = Isaac32(seeds)
                self._dec = Isaac32([_u32(s + 50) for s in seeds])
                self._sock = sock
                self._sock.settimeout(0.15)
                self.connected = True
                self.last_error = None
                self.chat_log.append(f"Connected to LostCityRS {self.host}:{self.port} as {self.username} (rev {self.revision}).")
                self.poll_packets(max_packets=64)
                return ActionResult(
                    True,
                    "connect",
                    f"Connected to LostCityRS {self.host}:{self.port} as {self.username}",
                    {"host": self.host, "port": self.port, "revision": self.revision, "packets_rx": self.packets_rx},
                )
            except Exception as exc:
                self.last_error = str(exc)
                self.connected = False
                return ActionResult(False, "connect", f"LostCityRS connect failed: {exc}")

    def _send_packet(self, opcode: int, payload: bytes = b"", *, var_byte: bool = False) -> None:
        if not self.connected or self._sock is None or self._enc is None:
            raise RuntimeError("Not connected to LostCityRS server")
        enc_op = (opcode + self._enc.next_int()) & 0xFF
        frame = bytearray([enc_op])
        if var_byte:
            frame.append(len(payload) & 0xFF)
        frame.extend(payload)
        self._sock.sendall(bytes(frame))
        self.packets_tx += 1

    def poll_packets(self, max_packets: int = 64) -> List[Dict[str, Any]]:
        """Drain available incoming packets from the live `:43594` TCP socket."""
        events: List[Dict[str, Any]] = []
        if not self.connected or self._sock is None or self._dec is None:
            return events
        with self._lock:
            for _ in range(max_packets):
                try:
                    raw_op = self._sock.recv(1)
                    if not raw_op:
                        self.connected = False
                        break
                except socket.timeout:
                    break
                except OSError:
                    self.connected = False
                    break

                op = (raw_op[0] - self._dec.next_int()) & 0xFF
                length = SERVER_PROT_LENGTHS.get(op)
                if length is None:
                    self.last_error = f"Unknown ServerGameProt opcode {op}"
                    break
                if length == -1:
                    length = _recv_exact(self._sock, 1)[0]
                elif length == -2:
                    length = struct.unpack(">H", _recv_exact(self._sock, 2))[0]
                payload = _recv_exact(self._sock, length) if length > 0 else b""
                self.packets_rx += 1
                ev = self._decode_server_packet(op, payload)
                if ev:
                    events.append(ev)
        return events

    def _decode_server_packet(self, op: int, payload: bytes) -> Optional[Dict[str, Any]]:
        if op == 231 and len(payload) == 4:  # REBUILD_NORMAL
            zx, zz = struct.unpack(">HH", payload)
            self.zone_x, self.zone_z = zx, zz
            self.x, self.y = zx * 8, zz * 8
            return {"event": "ON_MAP_REBUILD_POST", "zone_x": zx, "zone_z": zz, "x": self.x, "y": self.y}
        if op == 105 and len(payload) == 6:  # UPDATE_STAT
            stat_id = payload[0]
            xp_val = struct.unpack(">I", payload[1:5])[0]
            lvl = payload[5]
            name = SKILL_NAMES_2004[stat_id] if stat_id < len(SKILL_NAMES_2004) else f"Skill{stat_id}"
            self.skills[name] = lvl
            self.xp[name.lower()] = float(xp_val)
            return {"event": "ON_STAT_TRANSMIT", "skill": name, "level": lvl, "xp": xp_val}
        if op == 161:  # MESSAGE_GAME
            msg = payload.split(b"\n", 1)[0].decode("latin-1", errors="replace")
            self.chat_log.append(f"[server] {msg}")
            self.chat_log = self.chat_log[-40:]
            return {"event": "ON_CHAT_TRANSMIT", "message": msg}
        if op == 83 and len(payload) == 1:  # UPDATE_RUNENERGY
            self.run_energy = payload[0]
            return {"event": "ON_RUN_ENERGY_TRANSMIT", "energy": self.run_energy}
        if op == 133 and len(payload) == 3:  # UPDATE_PID
            self.pid = struct.unpack(">H", payload[:2])[0]
            return {"event": "UPDATE_PID", "pid": self.pid}
        if op == 203 and len(payload) == 3:  # VARP_SMALL
            vid, val = struct.unpack(">Hb", payload)
            self.varps[vid] = val
            return {"event": "ON_VAR_TRANSMIT", "varp": vid, "value": val}
        if op == 245 and len(payload) == 6:  # VARP_LARGE
            vid, val = struct.unpack(">Hi", payload)
            self.varps[vid] = val
            return {"event": "ON_VAR_TRANSMIT", "varp": vid, "value": val}
        if op == 167:  # PLAYER_INFO (syncs tick heartbeat)
            self.tick += 1
            return {"event": "ON_GAME_TICK", "tick": self.tick, "x": self.x, "y": self.y, "plane": self.plane}
        return None

    def walk_to(self, x: int, y: int, *, run: bool = True) -> ActionResult:
        if not self.connected:
            return ActionResult(False, "walk", "Not connected to LostCityRS server")
        payload = struct.pack(">BHH", 1 if run else 0, x & 0xFFFF, y & 0xFFFF)
        self._send_packet(CLIENT_MOVE_GAMECLICK, payload, var_byte=True)
        self.x, self.y = int(x), int(y)
        self.chat_log.append(f"[tx] MOVE_GAMECLICK -> ({x}, {y}) run={run}")
        return ActionResult(True, "walk", f"Sent MOVE_GAMECLICK ({x}, {y}) to LostCityRS", {"x": x, "y": y})

    def attack(self, target: str) -> ActionResult:
        if not self.connected:
            return ActionResult(False, "attack", "Not connected to LostCityRS server")
        try:
            nid = int(target)
        except ValueError:
            return ActionResult(False, "attack", "LostCityRS OPNPC1 requires numeric NPC nid (e.g. `attack 12`)")
        self._send_packet(CLIENT_OPNPC1, struct.pack(">H", nid & 0xFFFF))
        self.chat_log.append(f"[tx] OPNPC1 -> nid={nid}")
        return ActionResult(True, "attack", f"Sent OPNPC1 nid={nid} to LostCityRS", {"nid": nid})

    def loot(self) -> ActionResult:
        if not self.connected:
            return ActionResult(False, "loot", "Not connected to LostCityRS server")
        self._send_packet(CLIENT_OPOBJ1, struct.pack(">HHH", self.x & 0xFFFF, self.y & 0xFFFF, 526))
        return ActionResult(True, "loot", f"Sent OPOBJ1 at ({self.x}, {self.y}) to LostCityRS")

    def say(self, text: str) -> ActionResult:
        if not self.connected:
            return ActionResult(False, "say", "Not connected to LostCityRS server")
        msg = text.strip()
        if msg.startswith("::"):
            cheat = msg[2:].encode("latin-1", errors="replace") + b"\n"
            self._send_packet(CLIENT_CLIENT_CHEAT, cheat, var_byte=True)
            self.chat_log.append(f"[tx] CLIENT_CHEAT ::{msg[2:]}")
            return ActionResult(True, "say", f"Sent CLIENT_CHEAT ::{msg[2:]}")
        # Send as client cheat say or log note
        cheat = ("say " + msg).encode("latin-1", errors="replace") + b"\n"
        self._send_packet(CLIENT_CLIENT_CHEAT, cheat, var_byte=True)
        return ActionResult(True, "say", f"Sent to LostCityRS: {msg}")

    def step_ticks(self, n: int = 1) -> List[Dict[str, Any]]:
        events: List[Dict[str, Any]] = []
        if not self.connected:
            return events
        for _ in range(max(1, int(n))):
            try:
                self._send_packet(CLIENT_NO_TIMEOUT)
            except Exception as exc:
                self.last_error = str(exc)
                self.connected = False
                break
            polled = self.poll_packets(max_packets=64)
            events.extend(polled)
            if not any(e.get("event") == "ON_GAME_TICK" for e in polled):
                self.tick += 1
                events.append({"event": "ON_GAME_TICK", "tick": self.tick, "x": self.x, "y": self.y, "plane": self.plane})
        return events

    def get_collision_flag(self, x: int, y: int, plane: int = 0) -> int:
        if self.atlas is None:
            return 0
        d = self.atlas.inspect_tile(x, y, plane)
        return int(d.get("collision_flags", 0)) if d.get("found") else 0

    def line_of_sight(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        if self.atlas is None:
            return True
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        rad = min(24, max(8, abs(x2 - x1) + 4, abs(y2 - y1) + 4))
        ox, oy = cx - rad, cy - rad
        tm = TileMap(width=rad * 2 + 1, height=rad * 2 + 1)
        for dy in range(tm.height):
            for dx in range(tm.width):
                fl = self.get_collision_flag(ox + dx, oy + dy, plane)
                if fl:
                    tm.set_flags(dx, dy, fl)
        return has_line_of_sight(tm, (x1 - ox, y1 - oy), (x2 - ox, y2 - oy))

    def line_of_walk(self, x1: int, y1: int, x2: int, y2: int, plane: int = 0) -> bool:
        if self.atlas is None:
            return True
        cx, cy = (x1 + x2) // 2, (y1 + y2) // 2
        rad = min(24, max(8, abs(x2 - x1) + 4, abs(y2 - y1) + 4))
        ox, oy = cx - rad, cy - rad
        tm = TileMap(width=rad * 2 + 1, height=rad * 2 + 1)
        for dy in range(tm.height):
            for dx in range(tm.width):
                fl = self.get_collision_flag(ox + dx, oy + dy, plane)
                if fl:
                    tm.set_flags(dx, dy, fl)
        return has_line_of_walk(tm, (x1 - ox, y1 - oy), (x2 - ox, y2 - oy))

    def is_safespot(self, x: int, y: int, plane: int = 0) -> Dict[str, Any]:
        if self.atlas is None:
            return {"safe_1x1": False, "safe_2x2": False, "target_score": 0}
        d = self.atlas.inspect_tile(x, y, plane)
        return dict(d.get("safespot", {"safe_1x1": False, "safe_2x2": False, "target_score": 0}))

    def get_state(self) -> Dict[str, Any]:
        rx, rz = self.x >> 6, self.y >> 6
        return {
            "backend": self.backend_name,
            "connected": self.connected,
            "server": f"{self.host}:{self.port}",
            "revision": self.revision,
            "tick": self.tick,
            "region_key": f"{rx}_{rz}",
            "area_label": f"LostCity Zone ({self.zone_x},{self.zone_z})",
            "packets_rx": self.packets_rx,
            "packets_tx": self.packets_tx,
            "last_error": self.last_error,
            "player": {
                "name": self.username,
                "pid": self.pid,
                "x": self.x,
                "y": self.y,
                "plane": self.plane,
                "hp": self.skills.get("Hitpoints", 10),
                "max_hp": self.skills.get("Hitpoints", 10),
                "run_energy": self.run_energy,
                "running": True,
                "kills": 0,
                "target_npc_id": None,
                "path_queue": [],
                "skills": dict(self.skills),
                "xp": dict(self.xp),
                "inventory": [],
            },
            "npcs": [],
            "ground_items": [],
            "chat_log": list(self.chat_log[-15:]),
        }

    def close(self) -> None:
        with self._lock:
            self.connected = False
            if self._sock is not None:
                try:
                    self._sock.close()
                except Exception:
                    pass
                self._sock = None


class MockLostCityServer:
    """Offline loopback rev-274 `:43594`-compatible mock server for unit & CI tests."""

    def __init__(self, *, host: str = "127.0.0.1", port: int = 0) -> None:
        self.host = host
        self._srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind((host, port))
        self._srv.listen(4)
        self.port = int(self._srv.getsockname()[1])
        self._stop = threading.Event()
        self.received_packets: List[Tuple[int, bytes]] = []
        self._thread = threading.Thread(target=self._accept_loop, daemon=True)

    def start(self) -> None:
        self._thread.start()

    def _accept_loop(self) -> None:
        self._srv.settimeout(0.2)
        while not self._stop.is_set():
            try:
                conn, _ = self._srv.accept()
            except socket.timeout:
                continue
            except OSError:
                break
            threading.Thread(target=self._handle_client, args=(conn,), daemon=True).start()

    def _handle_client(self, conn: socket.socket) -> None:
        conn.settimeout(2.0)
        try:
            op14 = _recv_exact(conn, 2)
            if op14[0] != 14:
                return
            conn.sendall(bytes(8) + bytes([0]) + struct.pack(">II", 0x112233, 0x44556677))
            hdr = _recv_exact(conn, 2)
            if hdr[0] not in (16, 18):
                return
            body = _recv_exact(conn, hdr[1])
            pos = 3 if body[0] == 0xFF else 1
            pos += 1 + 36  # info + 9 CRCs
            rsa_len = body[pos]
            rsa_plain = body[pos + 1 : pos + 1 + rsa_len]
            if rsa_plain[0] != 10:
                conn.sendall(bytes([6]))
                return
            seeds = list(struct.unpack(">IIII", rsa_plain[1:17]))
            dec = Isaac32(seeds)
            enc = Isaac32([_u32(s + 50) for s in seeds])
            conn.sendall(bytes([2, 0]))  # Login OK + staffModLevel=0

            def send_srv(op: int, data: bytes, var_kind: int = 0) -> None:
                out = bytearray([(op + enc.next_int()) & 0xFF])
                if var_kind == -1:
                    out.append(len(data) & 0xFF)
                elif var_kind == -2:
                    out.extend(struct.pack(">H", len(data)))
                out.extend(data)
                conn.sendall(bytes(out))

            # Initial packets: REBUILD_NORMAL (Lumbridge 402,402), UPDATE_STAT (Attack lvl 5), MESSAGE_GAME
            send_srv(231, struct.pack(">HH", 402, 402))
            send_srv(105, struct.pack(">BIB", 0, 388, 5))
            send_srv(161, b"Welcome to Mock LostCityRS (rev 274).\n", var_kind=-1)

            conn.settimeout(0.3)
            while not self._stop.is_set():
                try:
                    raw = conn.recv(1)
                    if not raw:
                        break
                except socket.timeout:
                    continue
                cop = (raw[0] - dec.next_int()) & 0xFF
                if cop in (CLIENT_MOVE_GAMECLICK, CLIENT_CLIENT_CHEAT, CLIENT_MESSAGE_PUBLIC):
                    ln = _recv_exact(conn, 1)[0]
                    pl = _recv_exact(conn, ln)
                elif cop == CLIENT_OPNPC1:
                    pl = _recv_exact(conn, 2)
                elif cop == CLIENT_OPOBJ1:
                    pl = _recv_exact(conn, 6)
                elif cop == CLIENT_NO_TIMEOUT:
                    pl = b""
                else:
                    pl = b""
                self.received_packets.append((cop, pl))
                if cop == CLIENT_MOVE_GAMECLICK and len(pl) >= 5:
                    _, wx, wy = struct.unpack(">BHH", pl[:5])
                    send_srv(161, f"Moved to ({wx},{wy})\n".encode("latin-1"), var_kind=-1)
                elif cop == CLIENT_CLIENT_CHEAT:
                    txt = pl.decode("latin-1", errors="replace").strip()
                    send_srv(161, f"Cheat ack: {txt}\n".encode("latin-1"), var_kind=-1)
                send_srv(167, b"\x00", var_kind=-2)  # PLAYER_INFO heartbeat
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def close(self) -> None:
        self._stop.set()
        try:
            self._srv.close()
        except Exception:
            pass
        self._thread.join(timeout=1.0)
