"""Zero-CDN interactive HTML5 Canvas Web Atlas & Live Companion HUD.

Copyright 2026 FreeRuneScape Contributors
SPDX-License-Identifier: Apache-2.0
"""

from __future__ import annotations

ATLAS_HTML = r"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width,initial-scale=1" />
<title>FreeRuneScape Atlas — Live OSRS World & Cache Reference</title>
<style>
  :root {
    --bg: #0c1017;
    --panel: #131924;
    --panel2: #192231;
    --border: #263247;
    --text: #e6edf7;
    --muted: #8ea0b8;
    --accent: #f0b429;
    --accent2: #38bdf8;
    --green: #34d399;
    --red: #f87171;
    --purple: #c084fc;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, monospace;
    --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif;
  }
  * { box-sizing: border-box; }
  html, body { margin: 0; padding: 0; height: 100%; background: var(--bg); color: var(--text); font-family: var(--sans); overflow: hidden; }
  .app { display: grid; grid-template-rows: 52px 1fr 28px; grid-template-columns: 1fr 410px; height: 100vh; }
  .topbar {
    grid-column: 1 / -1; background: var(--panel); border-bottom: 1px solid var(--border);
    display: flex; align-items: center; gap: 10px; padding: 0 14px; z-index: 20;
  }
  .brand { font-weight: 700; letter-spacing: 0.3px; color: var(--accent); font-size: 15px; white-space: nowrap; }
  .brand span { color: var(--muted); font-weight: 500; font-size: 12px; margin-left: 4px; }
  .search-wrap { position: relative; flex: 1; max-width: 520px; }
  .search-wrap input {
    width: 100%; background: var(--bg); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 7px 72px 7px 12px; font-size: 13px; outline: none;
  }
  .search-wrap input:focus { border-color: var(--accent); }
  .search-kbd {
    position: absolute; right: 8px; top: 50%; transform: translateY(-50%);
    font-family: var(--mono); font-size: 11px; color: var(--muted);
    background: var(--panel2); border: 1px solid var(--border); border-radius: 4px; padding: 1px 6px;
  }
  .search-dropdown {
    position: absolute; left: 0; right: 0; top: 40px; background: var(--panel);
    border: 1px solid var(--border); border-radius: 10px; box-shadow: 0 16px 40px rgba(0,0,0,0.65);
    max-height: 440px; overflow-y: auto; display: none; z-index: 100;
  }
  .search-dropdown.open { display: block; }
  .search-kinds { display: flex; gap: 4px; padding: 6px 8px; border-bottom: 1px solid var(--border); flex-wrap: wrap; }
  .pill {
    font-size: 11px; padding: 3px 8px; border-radius: 99px; border: 1px solid var(--border);
    background: var(--panel2); color: var(--muted); cursor: pointer; user-select: none;
  }
  .pill.active { background: var(--accent); color: #111; border-color: var(--accent); font-weight: 600; }
  .s-item { padding: 8px 12px; border-bottom: 1px solid rgba(38,50,71,0.5); cursor: pointer; display: flex; justify-content: space-between; gap: 8px; }
  .s-item:hover { background: var(--panel2); }
  .s-title { font-size: 13px; font-weight: 600; color: var(--text); }
  .s-sub { font-size: 11px; color: var(--muted); font-family: var(--mono); }
  .badge {
    font-size: 10px; font-family: var(--mono); text-transform: uppercase; padding: 2px 6px;
    border-radius: 4px; background: var(--panel2); border: 1px solid var(--border); color: var(--accent2); height: fit-content; white-space: nowrap;
  }
  .badge.item { color: #fbbf24; }
  .badge.npc { color: #f87171; }
  .badge.loc { color: #34d399; }
  .badge.quest { color: #60a5fa; }
  .badge.varbit, .badge.varp { color: #c084fc; }
  .badge.cs2 { color: #fb923c; }
  .badge.dbrow { color: #94a3b8; }
  select, button {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 7px; padding: 6px 10px; font-size: 12px; cursor: pointer;
  }
  button:hover, select:hover { border-color: var(--accent2); }
  button.primary { background: var(--accent); color: #111; border-color: var(--accent); font-weight: 600; }
  .plane-grp { display: flex; gap: 3px; }
  .plane-grp button { padding: 5px 8px; font-family: var(--mono); }
  .plane-grp button.active { background: var(--accent2); color: #09111a; border-color: var(--accent2); font-weight: 700; }
  .live-chip {
    display: flex; align-items: center; gap: 6px; font-size: 12px; padding: 5px 10px;
    border-radius: 99px; background: rgba(52,211,153,0.12); border: 1px solid rgba(52,211,153,0.35); color: var(--green);
    white-space: nowrap; cursor: pointer;
  }
  .live-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--green); }
  .live-chip.idle { background: var(--panel2); border-color: var(--border); color: var(--muted); }
  .live-chip.idle .live-dot { background: var(--muted); }

  /* Map Canvas Area */
  .map-stage { position: relative; overflow: hidden; background: #070b10; }
  #mapCanvas { width: 100%; height: 100%; display: block; cursor: grab; }
  #mapCanvas:active { cursor: grabbing; }
  .map-controls {
    position: absolute; left: 12px; top: 12px; display: flex; flex-direction: column; gap: 6px;
    background: rgba(19,25,36,0.92); border: 1px solid var(--border); border-radius: 10px; padding: 8px 10px;
    backdrop-filter: blur(6px); font-size: 12px; max-width: 210px;
  }
  .map-controls h4 { margin: 0 0 4px 0; font-size: 11px; text-transform: uppercase; letter-spacing: 0.6px; color: var(--muted); }
  .chk { display: flex; align-items: center; gap: 6px; cursor: pointer; user-select: none; font-size: 12px; }
  .chk input { accent-color: var(--accent); }
  .sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
  .zoom-box {
    position: absolute; left: 12px; bottom: 12px; display: flex; gap: 4px;
    background: rgba(19,25,36,0.9); border: 1px solid var(--border); border-radius: 8px; padding: 4px;
  }
  .zoom-box button { width: 30px; height: 28px; padding: 0; font-weight: 700; }

  /* Right Dockable Sidebar */
  .sidebar { background: var(--panel); border-left: 1px solid var(--border); display: flex; flex-direction: column; overflow: hidden; }
  .tabs { display: grid; grid-template-columns: repeat(6, 1fr); border-bottom: 1px solid var(--border); background: var(--bg); }
  .tab {
    padding: 9px 4px; text-align: center; font-size: 11.5px; font-weight: 600; color: var(--muted);
    cursor: pointer; border-bottom: 2px solid transparent; user-select: none;
  }
  .tab.active { color: var(--accent); border-bottom-color: var(--accent); background: var(--panel); }
  .pane { flex: 1; overflow-y: auto; padding: 12px 14px; display: none; }
  .pane.active { display: block; }
  .card { background: var(--panel2); border: 1px solid var(--border); border-radius: 9px; padding: 10px 12px; margin-bottom: 10px; }
  .card h3 { margin: 0 0 6px 0; font-size: 14px; color: var(--text); display: flex; justify-content: space-between; align-items: center; gap: 6px; }
  .card h4 { margin: 8px 0 4px 0; font-size: 11px; text-transform: uppercase; letter-spacing: 0.5px; color: var(--muted); }
  .kv { display: grid; grid-template-columns: 120px 1fr; gap: 4px 8px; font-size: 12px; }
  .kv .k { color: var(--muted); }
  .kv .v { font-family: var(--mono); color: var(--text); word-break: break-word; }
  .tag {
    display: inline-block; font-size: 11px; font-family: var(--mono); padding: 2px 6px; margin: 2px 3px 2px 0;
    border-radius: 4px; background: rgba(56,189,248,0.14); border: 1px solid rgba(56,189,248,0.3); color: var(--accent2);
  }
  .tag.safe { background: rgba(52,211,153,0.15); border-color: rgba(52,211,153,0.4); color: var(--green); }
  .tag.warn { background: rgba(248,113,113,0.14); border-color: rgba(248,113,113,0.35); color: var(--red); }
  .tag.gold { background: rgba(240,180,41,0.15); border-color: rgba(240,180,41,0.4); color: var(--accent); }
  .row-btn {
    width: 100%; text-align: left; background: var(--bg); border: 1px solid var(--border);
    border-radius: 6px; padding: 6px 9px; margin-bottom: 5px; display: flex; justify-content: space-between; align-items: center; gap: 6px;
  }
  .row-btn:hover { border-color: var(--accent); }
  .skills-grid { display: grid; grid-template-columns: repeat(3, 1fr); gap: 5px; }
  .sk-box { background: var(--bg); border: 1px solid var(--border); border-radius: 6px; padding: 4px 6px; font-size: 11px; display: flex; justify-content: space-between; }
  .sk-box b { font-family: var(--mono); color: var(--accent); }
  .form-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 7px; margin-bottom: 8px; }
  .form-grid label { display: flex; flex-direction: column; gap: 3px; font-size: 11px; color: var(--muted); }
  .form-grid input, .form-grid select { width: 100%; padding: 6px 8px; background: var(--bg); color: var(--text); border: 1px solid var(--border); border-radius: 6px; font-size: 12px; }
  .btn-row { display: flex; gap: 6px; flex-wrap: wrap; margin: 6px 0; }
  .muted { color: var(--muted); font-size: 12px; }
  .statusbar {
    grid-column: 1 / -1; background: var(--bg); border-top: 1px solid var(--border);
    display: flex; align-items: center; justify-content: space-between; padding: 0 12px;
    font-family: var(--mono); font-size: 11px; color: var(--muted);
  }
  table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
  th, td { padding: 4px 5px; border-bottom: 1px solid rgba(38,50,71,0.5); text-align: left; }
  th { color: var(--muted); font-weight: 600; }
  td.num, th.num { text-align: right; font-family: var(--mono); }
</style>
</head>
<body>
<div class="app">
  <div class="topbar">
    <div class="brand">FreeRuneScape Atlas <span id="statsBadge">loading...</span></div>
    <div class="search-wrap">
      <input id="searchInput" type="text" placeholder="Search 140k+ Items, NPCs, Objects, Quests, Varbits, Clues, CS2..." autocomplete="off" />
      <span class="search-kbd">⌘K</span>
      <div id="searchDrop" class="search-dropdown">
        <div class="search-kinds" id="searchKinds"></div>
        <div id="searchResults"></div>
      </div>
    </div>
    <div class="plane-grp" id="planeGrp">
      <button data-p="0" class="active">P0</button>
      <button data-p="1">P1</button>
      <button data-p="2">P2</button>
      <button data-p="3">P3</button>
    </div>
    <select id="landmarkSel" title="Jump to Landmark">
      <option value="">Jump to Landmark...</option>
    </select>
    <div id="liveChip" class="live-chip idle" title="Click to open Live RuneLite Companion tab">
      <span class="live-dot"></span><span id="liveChipText">Live: Idle</span>
    </div>
  </div>

  <div class="map-stage">
    <canvas id="mapCanvas"></canvas>
    <div class="map-controls">
      <h4>Map Layers</h4>
      <label class="chk"><input type="checkbox" id="layTerrain" checked /><span class="sw" style="background:#4f7b38"></span>Terrain RGB</label>
      <label class="chk"><input type="checkbox" id="layWalls" checked /><span class="sw" style="background:#ef4444"></span>Walls &amp; Collision</label>
      <label class="chk"><input type="checkbox" id="laySafe1" /><span class="sw" style="background:#34d399"></span>Safespots (1×1)</label>
      <label class="chk"><input type="checkbox" id="laySafe2" /><span class="sw" style="background:#38bdf8"></span>Safespots (2×2)</label>
      <label class="chk"><input type="checkbox" id="layBanks" checked /><span class="sw" style="background:#f0b429"></span>Banks</label>
      <label class="chk"><input type="checkbox" id="layAltars" checked /><span class="sw" style="background:#c084fc"></span>Altars &amp; Teleports</label>
      <label class="chk"><input type="checkbox" id="laySkill" /><span class="sw" style="background:#fb923c"></span>Anvils / Furnaces / Ranges</label>
      <label class="chk"><input type="checkbox" id="layQuests" checked /><span class="sw" style="background:#60a5fa"></span>Quest Starts</label>
      <label class="chk"><input type="checkbox" id="layLabels" checked /><span class="sw" style="background:#e6edf7"></span>Region Labels</label>
      <label class="chk"><input type="checkbox" id="layLua" checked /><span class="sw" style="background:#34d399"></span>Lua 5.1 &amp; Play HUD</label>
    </div>
    <div class="zoom-box">
      <button id="btnZoomIn" title="Zoom in">+</button>
      <button id="btnZoomOut" title="Zoom out">−</button>
      <button id="btnFitWorld" title="Reset to Lumbridge" style="width:auto;padding:0 8px;font-weight:500;">Lum</button>
      <button id="btnOverview" title="Full Gielinor Overview" style="width:auto;padding:0 8px;font-weight:500;">World</button>
    </div>
  </div>

  <div class="sidebar">
    <div class="tabs">
      <div class="tab active" data-tab="inspector">Inspect</div>
      <div class="tab" data-tab="play">Play/Lua</div>
      <div class="tab" data-tab="live">Live Me</div>
      <div class="tab" data-tab="nearest">Nearest</div>
      <div class="tab" data-tab="router">Route</div>
      <div class="tab" data-tab="tools">DPS/GE</div>
    </div>

    <div class="pane active" id="pane-inspector">
      <div class="card">
        <h3>Welcome to FreeRuneScape Atlas</h3>
        <div class="muted">
          • Press <b>⌘K</b> to search every Item, NPC, Object, Quest, Varbit, Enum, Clue, Boss, and CS2 script.<br/>
          • <b>Click any tile</b> on the map to inspect exact 32-bit OSRS collision flags, C11 safespots, and nearby banks/altars.<br/>
          • Scroll to zoom smoothly from all 2,964 Gielinor regions down to individual 64×64 tiles.
        </div>
      </div>
      <div id="inspectorBody"></div>
    </div>

    <div class="pane" id="pane-play">
      <div class="card">
        <h3>Play Session &amp; Lua 5.1 Sandbox <span class="badge" id="playBackendBadge">idle</span></h3>
        <div class="muted" id="playSummary">Start with <code>python3 -m client serve</code> or <code>tui --hud-port 8765</code> to attach live session &amp; Lua 5.1 plugins.</div>
        <div class="btn-row" style="margin-top:8px;">
          <input id="playCmdInput" type="text" placeholder="go bank | walk 3225 3218 | attack goblin | tp varrock" style="flex:1;padding:6px 8px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:6px;font-size:12px;" />
          <button class="primary" id="btnPlayRun">Run</button>
        </div>
        <div class="btn-row">
          <button id="btnPlayTick">Tick +1</button>
          <button id="btnPlayGoBank">Go Bank</button>
          <button id="btnPlayAttack">Attack</button>
          <button id="btnPlayLoot">Loot</button>
          <button id="btnPlayReloadLua">Reload Lua</button>
          <button id="btnPlayFlyMe">Fly to Me</button>
        </div>
        <div id="playCmdOut" class="muted" style="font-family:var(--mono);font-size:11px;margin-top:4px;"></div>
      </div>
      <div id="playLuaPanels"></div>
      <div class="card">
        <h3>Live Lua 5.1 REPL (<code>osrs.*</code>)</h3>
        <div class="btn-row">
          <input id="luaEvalInput" type="text" value="osrs.Collision.getBitFlags(3222, 3218, 0)" style="flex:1;padding:6px 8px;background:var(--bg);color:var(--text);border:1px solid var(--border);border-radius:6px;font-family:var(--mono);font-size:11.5px;" />
          <button class="primary" id="btnLuaEval">Eval</button>
        </div>
        <pre id="luaEvalOut" style="font-family:var(--mono);font-size:11px;color:var(--green);margin:6px 0 0 0;white-space:pre-wrap;"></pre>
      </div>
      <div class="card">
        <h3>Session Events</h3>
        <div id="playChatLog" class="muted" style="font-family:var(--mono);font-size:11px;"></div>
      </div>
    </div>

    <div class="pane" id="pane-live">
      <div id="liveBody"><div class="muted">Loading live RuneLite telemetry...</div></div>
    </div>

    <div class="pane" id="pane-nearest">
      <div class="card">
        <h3>Nearest World POI Finder</h3>
        <div class="form-grid">
          <label>World X <input id="nearX" type="number" value="3222" /></label>
          <label>World Y <input id="nearY" type="number" value="3218" /></label>
          <label>Category
            <select id="nearCat">
              <option value="">All Categories</option>
              <option value="bank" selected>Bank</option>
              <option value="altar">Altar</option>
              <option value="anvil">Anvil</option>
              <option value="furnace">Furnace</option>
              <option value="range">Cooking Range</option>
              <option value="fairy_ring">Fairy Ring</option>
              <option value="spirit_tree">Spirit Tree</option>
              <option value="teleport">Teleport / Portal</option>
              <option value="shortcut">Agility Shortcut</option>
              <option value="dungeon">Dungeon / Cave</option>
              <option value="stairs_ladder">Stairs / Ladder</option>
              <option value="tree">Tree</option>
              <option value="rock">Mining Rock</option>
              <option value="shop_stall">Stall</option>
              <option value="farming">Farming Patch</option>
            </select>
          </label>
          <label>Name Filter <input id="nearName" type="text" placeholder="optional..." /></label>
        </div>
        <div class="btn-row">
          <button class="primary" id="btnRunNearest">Find Nearest</button>
          <button id="btnNearUseSelected">Use Clicked Tile</button>
        </div>
      </div>
      <div id="nearestResults"></div>
    </div>

    <div class="pane" id="pane-router">
      <div class="card">
        <h3>C11 Multi-Region World Router</h3>
        <div class="form-grid">
          <label>From (landmark or x,y) <input id="rtFrom" value="lumbridge_castle" /></label>
          <label>To (landmark or x,y) <input id="rtTo" value="grand_exchange" /></label>
          <label>Magic Level <input id="rtMagic" type="number" value="1" min="1" max="99" /></label>
          <label>Agility Level <input id="rtAgility" type="number" value="1" min="1" max="99" /></label>
        </div>
        <div class="btn-row">
          <button class="primary" id="btnRunRoute">Compute Fastest Route</button>
          <button id="btnRouteSyncLive">Sync My Live Levels</button>
          <button id="btnClearRoute">Clear</button>
        </div>
      </div>
      <div id="routeResult"></div>
    </div>

    <div class="pane" id="pane-tools">
      <div class="card">
        <h3>Tick-Accurate DPS &amp; TTK</h3>
        <div class="form-grid">
          <label>Style
            <select id="dpsStyle">
              <option value="melee">Melee</option>
              <option value="ranged">Ranged</option>
              <option value="magic">Magic</option>
            </select>
          </label>
          <label>Speed (ticks) <input id="dpsSpeed" type="number" value="4" min="1" max="10" /></label>
          <label>Atk / Rng / Mag Lvl <input id="dpsAtkLvl" type="number" value="40" /></label>
          <label>Str Lvl / Spell Max <input id="dpsStrLvl" type="number" value="40" /></label>
          <label>Equip Atk Bonus <input id="dpsEqAtk" type="number" value="45" /></label>
          <label>Equip Str Bonus <input id="dpsEqStr" type="number" value="44" /></label>
          <label>NPC Def Level <input id="dpsNpcDef" type="number" value="20" /></label>
          <label>NPC HP <input id="dpsNpcHp" type="number" value="35" /></label>
        </div>
        <div class="btn-row">
          <button class="primary" id="btnCalcDps">Calculate DPS</button>
          <button id="btnDpsSyncLive">Sync My Live Stats</button>
        </div>
        <div id="dpsOut" class="muted"></div>
      </div>
      <div class="card">
        <h3>Live GE Flip Scanner (2% Tax)</h3>
        <div class="form-grid">
          <label>Budget (gp) <input id="flipBudget" type="number" value="1000000" /></label>
          <label>Min 1h Vol <input id="flipVol" type="number" value="200" /></label>
        </div>
        <button class="primary" id="btnRunFlips">Scan Live GE Flips</button>
        <div id="flipsOut" style="margin-top:8px;"></div>
      </div>
    </div>
  </div>

  <div class="statusbar">
    <span id="statusCoord">World: (3222, 3218, P0) | Region 50_50</span>
    <span id="statusHint">Drag to pan • Wheel to zoom • Click tile to inspect • ⌘K to search</span>
  </div>
</div>

<script>
const state = {
  plane: 0,
  camX: 3222, camY: 3218, zoom: 5.5, // pixels per world tile
  overview: null,
  regionIndex: new Map(), // "rx_rz" -> summary
  regionCache: new Map(), // "p_rx_rz" -> { detail, terrainCanvas, wallCanvas, safe1Canvas, safe2Canvas }
  inflight: new Set(),
  selectedTile: null,
  selectedEntityPin: null,
  routePath: null,
  liveState: null,
  searchKind: "",
  dragging: false, dragStartX: 0, dragStartY: 0, camStartX: 0, camStartY: 0, moved: false,
};

const canvas = document.getElementById("mapCanvas");
const ctx = canvas.getContext("2d");

function esc(s) {
  return String(s == null ? "" : s).replace(/[&<>"']/g, c => ({ "&":"&amp;","<":"&lt;",">":"&gt;","\"":"&quot;","'":"&#39;" }[c]));
}

async function api(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(await r.text());
  return r.json();
}

function resizeCanvas() {
  const rect = canvas.parentElement.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.max(1, Math.floor(rect.width * dpr));
  canvas.height = Math.max(1, Math.floor(rect.height * dpr));
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  render();
}
window.addEventListener("resize", resizeCanvas);

function worldToScreen(wx, wy) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  return [
    (wx - state.camX) * state.zoom + w / 2,
    (state.camY - wy) * state.zoom + h / 2,
  ];
}

function screenToWorld(sx, sy) {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  return [
    Math.floor((sx - w / 2) / state.zoom + state.camX),
    Math.floor(state.camY - (sy - h / 2) / state.zoom),
  ];
}

function decodeBase64Bytes(b64) {
  const bin = atob(b64);
  const arr = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) arr[i] = bin.charCodeAt(i);
  return arr;
}

function buildRegionCanvases(detail) {
  const rgb = decodeBase64Bytes(detail.terrain_rgb_b64);
  const flagsBytes = decodeBase64Bytes(detail.col_flags_b64);
  const flags = new Uint32Array(flagsBytes.buffer);
  const safe = decodeBase64Bytes(detail.safespot_b64);

  const makeCvs = () => { const c = document.createElement("canvas"); c.width = 64; c.height = 64; return c; };
  const tCvs = makeCvs(), tCtx = tCvs.getContext("2d");
  const wCvs = makeCvs(), wCtx = wCvs.getContext("2d");
  const s1Cvs = makeCvs(), s1Ctx = s1Cvs.getContext("2d");
  const s2Cvs = makeCvs(), s2Ctx = s2Cvs.getContext("2d");

  const tImg = tCtx.createImageData(64, 64);
  const wImg = wCtx.createImageData(64, 64);
  const s1Img = s1Ctx.createImageData(64, 64);
  const s2Img = s2Ctx.createImageData(64, 64);

  const SQ_BLOCKED = 0x01240100;
  const WALL_MASK = 0x000000FF;
  const LOC_BIT = 1 << 8;

  for (let x = 0; x < 64; x++) {
    for (let y = 0; y < 64; y++) {
      const srcIdx = x * 64 + y;
      const py = 63 - y; // North is up
      const dstOff = (py * 64 + x) * 4;

      const r = rgb[srcIdx * 3], g = rgb[srcIdx * 3 + 1], b = rgb[srcIdx * 3 + 2];
      tImg.data[dstOff] = r; tImg.data[dstOff + 1] = g; tImg.data[dstOff + 2] = b;
      tImg.data[dstOff + 3] = (detail.plane > 0 && r === 0 && g === 0 && b === 0) ? 0 : 255;

      const fl = flags[srcIdx];
      if (fl & WALL_MASK) {
        wImg.data[dstOff] = 248; wImg.data[dstOff + 1] = 80; wImg.data[dstOff + 2] = 80; wImg.data[dstOff + 3] = 205;
      } else if (fl & LOC_BIT) {
        wImg.data[dstOff] = 240; wImg.data[dstOff + 1] = 180; wImg.data[dstOff + 2] = 41; wImg.data[dstOff + 3] = 140;
      } else if (fl & SQ_BLOCKED) {
        wImg.data[dstOff] = 56; wImg.data[dstOff + 1] = 189; wImg.data[dstOff + 2] = 248; wImg.data[dstOff + 3] = 75;
      }

      const sb = safe[srcIdx];
      if (sb & 0x01) {
        const alpha = Math.min(230, 85 + ((sb >> 3) & 31) * 6);
        s1Img.data[dstOff] = 52; s1Img.data[dstOff + 1] = 211; s1Img.data[dstOff + 2] = 153; s1Img.data[dstOff + 3] = alpha;
      }
      if (sb & 0x02) {
        const alpha = Math.min(220, 75 + ((sb >> 3) & 31) * 5);
        s2Img.data[dstOff] = 56; s2Img.data[dstOff + 1] = 189; s2Img.data[dstOff + 2] = 248; s2Img.data[dstOff + 3] = alpha;
      }
    }
  }
  tCtx.putImageData(tImg, 0, 0);
  wCtx.putImageData(wImg, 0, 0);
  s1Ctx.putImageData(s1Img, 0, 0);
  s2Ctx.putImageData(s2Img, 0, 0);
  return { detail, tCvs, wCvs, s1Cvs, s2Cvs };
}

function requestRegion(rx, rz, plane) {
  const key = `${plane}_${rx}_${rz}`;
  if (state.regionCache.has(key) || state.inflight.has(key)) return;
  if (!state.regionIndex.has(`${rx}_${rz}`)) return;
  state.inflight.add(key);
  api(`/api/region?rx=${rx}&rz=${rz}&plane=${plane}`)
    .then(d => {
      if (d && !d.error) {
        if (state.regionCache.size > 220) {
          const first = state.regionCache.keys().next().value;
          state.regionCache.delete(first);
        }
        state.regionCache.set(key, buildRegionCanvases(d));
        render();
      }
    })
    .catch(() => {})
    .finally(() => state.inflight.delete(key));
}

const POI_COLORS = {
  bank: "#f0b429", altar: "#c084fc", fairy_ring: "#34d399", spirit_tree: "#22c55e",
  teleport: "#38bdf8", anvil: "#fb923c", furnace: "#f97316", range: "#fb7185",
};

function render() {
  const w = canvas.clientWidth, h = canvas.clientHeight;
  ctx.fillStyle = "#070b10";
  ctx.fillRect(0, 0, w, h);
  if (!state.overview) return;

  const [wx0, wy1] = screenToWorld(0, 0);
  const [wx1, wy0] = screenToWorld(w, h);
  const rxMin = (wx0 >> 6) - 1, rxMax = (wx1 >> 6) + 1;
  const rzMin = (wy0 >> 6) - 1, rzMax = (wy1 >> 6) + 1;

  const layTerrain = document.getElementById("layTerrain").checked;
  const layWalls = document.getElementById("layWalls").checked;
  const laySafe1 = document.getElementById("laySafe1").checked;
  const laySafe2 = document.getElementById("laySafe2").checked;
  const layBanks = document.getElementById("layBanks").checked;
  const layAltars = document.getElementById("layAltars").checked;
  const laySkill = document.getElementById("laySkill").checked;
  const layQuests = document.getElementById("layQuests").checked;
  const layLabels = document.getElementById("layLabels").checked;

  ctx.imageSmoothingEnabled = state.zoom < 1.5;
  const regPx = 64 * state.zoom;
  const detailMode = state.zoom >= 1.1;

  const visibleRegions = [];
  for (const reg of state.overview.regions) {
    if (reg.rx < rxMin || reg.rx > rxMax || reg.rz < rzMin || reg.rz > rzMax) continue;
    visibleRegions.push(reg);
    const [sx, syTop] = worldToScreen(reg.min_x, reg.min_z + 64);
    const cacheKey = `${state.plane}_${reg.rx}_${reg.rz}`;
    const entry = detailMode ? state.regionCache.get(cacheKey) : null;

    if (detailMode && !entry) requestRegion(reg.rx, reg.rz, state.plane);

    if (entry) {
      if (layTerrain) ctx.drawImage(entry.tCvs, sx, syTop, regPx, regPx);
      if (layWalls) ctx.drawImage(entry.wCvs, sx, syTop, regPx, regPx);
      if (laySafe1) ctx.drawImage(entry.s1Cvs, sx, syTop, regPx, regPx);
      if (laySafe2) ctx.drawImage(entry.s2Cvs, sx, syTop, regPx, regPx);
    } else if (layTerrain) {
      ctx.fillStyle = `rgb(${reg.rgb[0]},${reg.rgb[1]},${reg.rgb[2]})`;
      ctx.fillRect(sx, syTop, Math.ceil(regPx), Math.ceil(regPx));
    }

    if (state.zoom >= 1.5) {
      ctx.strokeStyle = "rgba(255,255,255,0.08)";
      ctx.lineWidth = 1;
      ctx.strokeRect(sx, syTop, regPx, regPx);
    }

    // Highlight live player's current region
    if (state.liveState && state.liveState.current_region_id === reg.id) {
      ctx.strokeStyle = "#34d399";
      ctx.lineWidth = 2.5;
      ctx.strokeRect(sx + 1, syTop + 1, regPx - 2, regPx - 2);
    }
  }

  // Tile grid lines at deep zoom
  if (state.zoom >= 12) {
    ctx.strokeStyle = "rgba(255,255,255,0.07)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    for (let x = wx0; x <= wx1; x++) {
      const [sx] = worldToScreen(x, wy0);
      ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    }
    for (let y = wy0; y <= wy1; y++) {
      const [, sy] = worldToScreen(wx0, y);
      ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    }
    ctx.stroke();
  }

  // Draw POIs in loaded visible regions
  if (detailMode && state.zoom >= 2.2) {
    for (const reg of visibleRegions) {
      const entry = state.regionCache.get(`${state.plane}_${reg.rx}_${reg.rz}`);
      if (!entry) continue;
      for (const poi of entry.detail.pois) {
        const c = poi.category;
        const show =
          (layBanks && c === "bank") ||
          (layAltars && (c === "altar" || c === "fairy_ring" || c === "spirit_tree" || c === "teleport")) ||
          (laySkill && (c === "anvil" || c === "furnace" || c === "range"));
        if (!show) continue;
        const [px, py] = worldToScreen(poi.x + 0.5, poi.y + 0.5);
        ctx.fillStyle = POI_COLORS[c] || "#e2e8f0";
        ctx.beginPath();
        ctx.arc(px, py, Math.max(3, Math.min(6, state.zoom * 0.45)), 0, Math.PI * 2);
        ctx.fill();
        ctx.strokeStyle = "#090d14";
        ctx.lineWidth = 1.2;
        ctx.stroke();
      }
    }
  }

  // Draw Quest start pins
  if (layQuests && state.overview.quest_pins && state.zoom >= 0.9) {
    for (const q of state.overview.quest_pins) {
      if (q.x < wx0 - 10 || q.x > wx1 + 10 || q.y < wy0 - 10 || q.y > wy1 + 10) continue;
      const [qx, qy] = worldToScreen(q.x + 0.5, q.y + 0.5);
      ctx.fillStyle = "#2563eb";
      ctx.beginPath();
      ctx.arc(qx, qy, 5, 0, Math.PI * 2);
      ctx.fill();
      ctx.strokeStyle = "#fff";
      ctx.lineWidth = 1.4;
      ctx.stroke();
      if (state.zoom >= 3.2) {
        ctx.font = "600 10.5px sans-serif";
        ctx.fillStyle = "#dbeafe";
        ctx.fillText(q.name, qx + 7, qy + 3);
      }
    }
  }

  // Draw computed route overlay
  if (state.routePath && state.routePath.waypoints && state.routePath.waypoints.length >= 2) {
    ctx.strokeStyle = "#f0b429";
    ctx.lineWidth = 3;
    ctx.setLineDash([7, 4]);
    ctx.beginPath();
    state.routePath.waypoints.forEach((wp, i) => {
      const [rx, ry] = worldToScreen(wp[0] + 0.5, wp[1] + 0.5);
      if (i === 0) ctx.moveTo(rx, ry); else ctx.lineTo(rx, ry);
    });
    ctx.stroke();
    ctx.setLineDash([]);
    state.routePath.waypoints.forEach((wp, i) => {
      const [rx, ry] = worldToScreen(wp[0] + 0.5, wp[1] + 0.5);
      ctx.fillStyle = i === 0 ? "#34d399" : (i === state.routePath.waypoints.length - 1 ? "#f87171" : "#f0b429");
      ctx.beginPath(); ctx.arc(rx, ry, 5, 0, Math.PI * 2); ctx.fill();
    });
  }

  // Draw Region Area Labels
  if (layLabels && state.zoom >= 0.45) {
    ctx.font = state.zoom >= 3 ? "600 12px sans-serif" : "600 10px sans-serif";
    ctx.textAlign = "center";
    for (const reg of visibleRegions) {
      if (!reg.label) continue;
      const [cx, cy] = worldToScreen(reg.min_x + 32, reg.min_z + 32);
      ctx.fillStyle = "rgba(0,0,0,0.75)";
      ctx.fillText(reg.label, cx + 1, cy + 1);
      ctx.fillStyle = "#fef08a";
      ctx.fillText(reg.label, cx, cy);
    }
    ctx.textAlign = "left";
  }

  // Selected tile highlight
  if (state.selectedTile && state.selectedTile.plane === state.plane) {
    const [sx, sy] = worldToScreen(state.selectedTile.x, state.selectedTile.y + 1);
    ctx.strokeStyle = "#f0b429";
    ctx.lineWidth = 2;
    ctx.strokeRect(sx, sy, Math.max(4, state.zoom), Math.max(4, state.zoom));
  }

  // Live Play Session + Lua 5.1 Overlays
  const layLua = document.getElementById("layLua") && document.getElementById("layLua").checked;
  if (layLua && state.playState && state.playState.active) {
    const w = state.playState.world;
    const p = w && w.player;
    const ov = (state.playState.lua && state.playState.lua.overlays) || {};
    // Lua tile overlays (safespots, POIs, custom highlights)
    for (const t of (ov.tiles || [])) {
      const [tx, ty] = worldToScreen(t.x, t.y + 1);
      ctx.fillStyle = (t.color || "#34d399") + "55";
      ctx.fillRect(tx, ty, Math.max(3, state.zoom), Math.max(3, state.zoom));
      ctx.strokeStyle = t.color || "#34d399";
      ctx.lineWidth = 1.2;
      ctx.strokeRect(tx, ty, Math.max(3, state.zoom), Math.max(3, state.zoom));
      if (t.label && state.zoom >= 8) {
        ctx.font = "600 9.5px monospace";
        ctx.fillStyle = t.color || "#34d399";
        ctx.fillText(t.label, tx + 2, ty + Math.max(9, state.zoom - 2));
      }
    }
    // Lua line overlays (LoS rays, POI compass vectors)
    for (const ln of (ov.lines || [])) {
      const [x1, y1] = worldToScreen(ln.x1 + 0.5, ln.y1 + 0.5);
      const [x2, y2] = worldToScreen(ln.x2 + 0.5, ln.y2 + 0.5);
      ctx.strokeStyle = ln.color || "#38bdf8";
      ctx.lineWidth = 1.8;
      ctx.setLineDash([4, 3]);
      ctx.beginPath(); ctx.moveTo(x1, y1); ctx.lineTo(x2, y2); ctx.stroke();
      ctx.setLineDash([]);
    }
    // Queued BFS path
    if (p && p.path_queue && p.path_queue.length) {
      ctx.strokeStyle = "#f0b429";
      ctx.lineWidth = 2.2;
      ctx.beginPath();
      const [sx0, sy0] = worldToScreen(p.x + 0.5, p.y + 0.5);
      ctx.moveTo(sx0, sy0);
      for (const pt of p.path_queue) {
        const [px2, py2] = worldToScreen(pt[0] + 0.5, pt[1] + 0.5);
        ctx.lineTo(px2, py2);
      }
      ctx.stroke();
    }
    // Ground drops
    for (const g of ((w && w.ground_items) || [])) {
      const [gx, gy] = worldToScreen(g.x + 0.5, g.y + 0.5);
      ctx.fillStyle = "#e879f9";
      ctx.beginPath(); ctx.arc(gx, gy, Math.max(3, state.zoom * 0.28), 0, Math.PI * 2); ctx.fill();
    }
    // Live NPCs
    for (const n of ((w && w.npcs) || [])) {
      if (!n.alive) continue;
      const [nx, ny] = worldToScreen(n.x + 0.5, n.y + 0.5);
      ctx.fillStyle = "#f87171";
      ctx.beginPath(); ctx.arc(nx, ny, Math.max(4, state.zoom * 0.35), 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = "#111"; ctx.lineWidth = 1; ctx.stroke();
      if (state.zoom >= 5) {
        ctx.font = "600 10px sans-serif";
        ctx.fillStyle = "#fecaca";
        ctx.fillText(`${n.name} (${n.hp}/${n.max_hp})`, nx + 6, ny + 3);
      }
    }
    // Live Player marker
    if (p && (p.plane || 0) === state.plane) {
      const [pxs, pys] = worldToScreen(p.x + 0.5, p.y + 0.5);
      ctx.fillStyle = "#f0b429";
      ctx.beginPath(); ctx.arc(pxs, pys, Math.max(5, state.zoom * 0.42), 0, Math.PI * 2); ctx.fill();
      ctx.strokeStyle = "#fff"; ctx.lineWidth = 2; ctx.stroke();
    }
  }
}

function flyTo(x, y, plane = null, zoom = null) {
  if (plane !== null && plane !== state.plane) {
    setPlane(plane);
  }
  state.camX = Number(x);
  state.camY = Number(y);
  if (zoom !== null) state.zoom = zoom;
  render();
}

async function setPlane(p) {
  state.plane = Number(p);
  document.querySelectorAll("#planeGrp button").forEach(b => b.classList.toggle("active", Number(b.dataset.p) === state.plane));
  state.overview = await api(`/api/overview?plane=${state.plane}`);
  state.regionIndex = new Map(state.overview.regions.map(r => [`${r.rx}_${r.rz}`, r]));
  render();
}

// Mouse / Wheel Map Interaction
canvas.addEventListener("mousedown", e => {
  state.dragging = true; state.moved = false;
  state.dragStartX = e.clientX; state.dragStartY = e.clientY;
  state.camStartX = state.camX; state.camStartY = state.camY;
});
window.addEventListener("mousemove", e => {
  const rect = canvas.getBoundingClientRect();
  const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
  if (sx >= 0 && sy >= 0 && sx <= rect.width && sy <= rect.height) {
    const [wx, wy] = screenToWorld(sx, sy);
    const rx = wx >> 6, rz = wy >> 6;
    const reg = state.regionIndex.get(`${rx}_${rz}`);
    document.getElementById("statusCoord").textContent =
      `World: (${wx}, ${wy}, P${state.plane}) | Region ${rx}_${rz} (#${(rx<<8)|rz})${reg && reg.label ? " — " + reg.label : ""} | Zoom ${state.zoom.toFixed(1)}x`;
  }
  if (!state.dragging) return;
  const dx = e.clientX - state.dragStartX, dy = e.clientY - state.dragStartY;
  if (Math.abs(dx) > 3 || Math.abs(dy) > 3) state.moved = true;
  state.camX = state.camStartX - dx / state.zoom;
  state.camY = state.camStartY + dy / state.zoom;
  render();
});
window.addEventListener("mouseup", async e => {
  if (!state.dragging) return;
  state.dragging = false;
  if (!state.moved && e.target === canvas) {
    const rect = canvas.getBoundingClientRect();
    const [wx, wy] = screenToWorld(e.clientX - rect.left, e.clientY - rect.top);
    state.selectedTile = { x: wx, y: wy, plane: state.plane };
    render();
    inspectTile(wx, wy, state.plane);
  }
});
canvas.addEventListener("wheel", e => {
  e.preventDefault();
  const rect = canvas.getBoundingClientRect();
  const sx = e.clientX - rect.left, sy = e.clientY - rect.top;
  const [wxBefore, wyBefore] = screenToWorld(sx, sy);
  const factor = e.deltaY < 0 ? 1.22 : 1 / 1.22;
  state.zoom = Math.max(0.22, Math.min(36, state.zoom * factor));
  const [wxAfter, wyAfter] = screenToWorld(sx, sy);
  state.camX += (wxBefore - wxAfter);
  state.camY += (wyBefore - wyAfter);
  render();
}, { passive: false });

// Tab switching
function switchTab(name) {
  document.querySelectorAll(".tab").forEach(t => t.classList.toggle("active", t.dataset.tab === name));
  document.querySelectorAll(".pane").forEach(p => p.classList.toggle("active", p.id === `pane-${name}`));
}
document.querySelectorAll(".tab").forEach(t => t.addEventListener("click", () => switchTab(t.dataset.tab)));
document.getElementById("liveChip").addEventListener("click", () => switchTab("live"));

// Layer checkboxes & zoom buttons
["layTerrain","layWalls","laySafe1","laySafe2","layBanks","layAltars","laySkill","layQuests","layLabels","layLua"]
  .forEach(id => document.getElementById(id).addEventListener("change", render));
document.getElementById("btnZoomIn").addEventListener("click", () => { state.zoom = Math.min(36, state.zoom * 1.4); render(); });
document.getElementById("btnZoomOut").addEventListener("click", () => { state.zoom = Math.max(0.22, state.zoom / 1.4); render(); });
document.getElementById("btnFitWorld").addEventListener("click", () => flyTo(3222, 3218, 0, 5.5));
document.getElementById("btnOverview").addEventListener("click", () => flyTo(2850, 3450, 0, 0.35));
document.querySelectorAll("#planeGrp button").forEach(b => b.addEventListener("click", () => setPlane(b.dataset.p)));
document.getElementById("landmarkSel").addEventListener("change", e => {
  if (!e.target.value) return;
  const [x, y, p] = e.target.value.split(",").map(Number);
  flyTo(x, y, p, Math.max(state.zoom, 5.0));
  e.target.value = "";
});

// Tile Inspector
async function inspectTile(x, y, plane) {
  switchTab("inspector");
  const d = await api(`/api/tile?x=${x}&y=${y}&plane=${plane}`);
  const box = document.getElementById("inspectorBody");
  if (!d.found) {
    box.innerHTML = `<div class="card"><h3>Tile (${x}, ${y}, P${plane})</h3><div class="muted">Region ${esc(d.region_key)} not populated on plane ${plane}.</div></div>`;
    return;
  }
  const flagsHtml = d.collision_flag_names.length
    ? d.collision_flag_names.map(f => `<span class="tag">${esc(f)}</span>`).join("")
    : `<span class="tag safe">NONE (Open)</span>`;
  const sp = d.safespot;
  const safeHtml = (sp.safe_1x1 || sp.safe_2x2)
    ? `${sp.safe_1x1 ? '<span class="tag safe">1×1 Safespot</span>' : ''}${sp.safe_2x2 ? '<span class="tag safe">2×2 Corner Safespot</span>' : ''}<span class="tag gold">Score ${sp.target_score}</span>`
    : `<span class="muted">Not a safespot</span>`;
  const objsHtml = d.nearby_objects.map(o =>
    `<button class="row-btn" onclick="openEntity('loc',${o.loc_id})"><span><b>${esc(o.name)}</b> <span class="muted">(${o.x},${o.y})</span></span><span class="badge loc">${esc(o.category)}</span></button>`
  ).join("") || `<div class="muted">No indexed functional POIs within 4 tiles.</div>`;

  box.innerHTML = `
    <div class="card">
      <h3>Tile (${x}, ${y}, P${plane}) <span class="badge">${esc(d.region_key)}</span></h3>
      <div class="kv">
        <div class="k">Area</div><div class="v">${esc(d.area_label || "Wilds / Unlabeled")}</div>
        <div class="k">Walkable</div><div class="v">${d.player_walkable ? "Yes (Player)" : "Blocked"} / ${d.npc_walkable ? "Yes (NPC)" : "Blocked"}</div>
        <div class="k">Flags</div><div class="v">${esc(d.collision_flags_hex)}</div>
      </div>
      <div style="margin-top:6px;">${flagsHtml}</div>
      <h4>Safespot Analysis (C11)</h4>
      <div>${safeHtml}</div>
      <div class="btn-row" style="margin-top:8px;">
        <button onclick="document.getElementById('rtFrom').value='${x},${y},${plane}';switchTab('router');">Route From Here</button>
        <button onclick="document.getElementById('rtTo').value='${x},${y},${plane}';switchTab('router');">Route To Here</button>
        <button onclick="document.getElementById('nearX').value=${x};document.getElementById('nearY').value=${y};switchTab('nearest');runNearest();">Nearest POIs</button>
      </div>
      <h4>Nearest Essentials</h4>
      <div class="kv">
        <div class="k">Bank</div><div class="v">${d.nearest_bank ? `<a href="#" style="color:var(--accent)" onclick="flyTo(${d.nearest_bank.x},${d.nearest_bank.y},${d.nearest_bank.plane},8);return false;">${esc(d.nearest_bank.name)} (${d.nearest_bank.chebyshev_tiles}t)</a>` : "—"}</div>
        <div class="k">Altar</div><div class="v">${d.nearest_altar ? `<a href="#" style="color:var(--purple)" onclick="flyTo(${d.nearest_altar.x},${d.nearest_altar.y},${d.nearest_altar.plane},8);return false;">${esc(d.nearest_altar.name)} (${d.nearest_altar.chebyshev_tiles}t)</a>` : "—"}</div>
      </div>
      <h4>Nearby Objects (±4 tiles)</h4>
      ${objsHtml}
    </div>`;
}

// Deep Entity Inspector
async function openEntity(kind, id, fetchPrice = false) {
  switchTab("inspector");
  document.getElementById("searchDrop").classList.remove("open");
  const d = await api(`/api/entity?kind=${encodeURIComponent(kind)}&id=${encodeURIComponent(id)}&price=${fetchPrice ? 1 : 0}`);
  const box = document.getElementById("inspectorBody");
  if (!d || d.error) {
    box.innerHTML = `<div class="card"><h3>Not Found</h3><div class="muted">${esc(kind)} #${esc(id)}</div></div>`;
    return;
  }
  let html = `<div class="card"><h3>${esc(d.name || d.primary_label || d.region_key || (kind + " #" + id))} <span class="badge ${esc(kind)}">${esc(kind)} #${esc(d.id)}</span></h3>`;

  if (kind === "item") {
    html += `<div class="muted" style="margin-bottom:6px;">${esc(d.examine)}</div><div class="kv">
      <div class="k">Store Cost</div><div class="v">${d.cost.toLocaleString()} gp</div>
      <div class="k">High / Low Alch</div><div class="v">${d.high_alch.toLocaleString()} / ${d.low_alch.toLocaleString()} gp</div>
      <div class="k">Flags</div><div class="v">${d.members ? "Members" : "F2P"} • ${d.ge_tradeable ? "GE Tradeable" : "Untradeable"}${d.stackable ? " • Stackable" : ""}</div>
      <div class="k">Actions</div><div class="v">${esc((d.actions || []).join(", ") || "—")}</div>
      <div class="k">Weight</div><div class="v">${d.weight_g} g</div>
    </div>`;
    if (d.live_price) {
      html += `<h4>Live GE Price (OSRS Wiki)</h4><div class="kv">
        <div class="k">Insta-Buy (High)</div><div class="v">${(d.live_price.high||0).toLocaleString()} gp</div>
        <div class="k">Insta-Sell (Low)</div><div class="v">${(d.live_price.low||0).toLocaleString()} gp</div>
        <div class="k">2% GE Tax</div><div class="v">${(d.live_price.ge_tax||0).toLocaleString()} gp</div>
        <div class="k">Net Margin</div><div class="v">${(d.live_price.net_margin_gp||0).toLocaleString()} gp</div>
      </div>`;
    } else if (d.ge_tradeable) {
      html += `<div class="btn-row"><button class="primary" onclick="openEntity('item',${d.id},true)">Fetch Live GE Price</button></div>`;
    }
  } else if (kind === "npc") {
    html += `<div class="kv">
      <div class="k">Combat Level</div><div class="v">${d.combat_level > 0 ? d.combat_level : "Non-combat"}</div>
      <div class="k">Footprint Size</div><div class="v">${d.size}×${d.size} tiles</div>
      <div class="k">Actions</div><div class="v">${esc((d.actions || []).join(", ") || "—")}</div>
      <div class="k">Varbit / Varp</div><div class="v">${d.varbit_id >= 0 ? `<a href="#" style="color:var(--purple)" onclick="openEntity('varbit',${d.varbit_id});return false;">varbit:${d.varbit_id}</a>` : "—"} / ${d.varp_id >= 0 ? `varp:${d.varp_id}` : "—"}</div>
    </div>`;
    if (d.transforms && d.transforms.length) {
      html += `<h4>Morph Transforms</h4>` + d.transforms.map(t => `<button class="row-btn" onclick="openEntity('npc',${t.id})"><span>${esc(t.name)}</span><span class="badge npc">#${t.id}</span></button>`).join("");
    }
    if (d.quests_started && d.quests_started.length) {
      html += `<h4>Starts Quests</h4>` + d.quests_started.map(q => `<button class="row-btn" onclick="openEntity('quest',${q.row_id})"><span>${esc(q.name)}</span><span class="badge quest">Quest</span></button>`).join("");
    }
  } else if (kind === "loc") {
    html += `<div class="kv">
      <div class="k">Size</div><div class="v">${d.size_x}×${d.size_y}</div>
      <div class="k">Collision</div><div class="v">interact=${d.interact_type} • ${d.blocks_projectile ? "Blocks Projectiles" : "Shoot-Over"}${d.is_door_or_gate ? " • Door/Gate" : ""}</div>
      <div class="k">Actions</div><div class="v">${esc((d.actions || []).join(", ") || "—")}</div>
      <div class="k">Placements</div><div class="v">${d.world_placements_total.toLocaleString()} indexed across Gielinor</div>
    </div>`;
    if (d.world_placements && d.world_placements.length) {
      html += `<h4>World Placements (click to fly)</h4>` + d.world_placements.slice(0, 20).map(p =>
        `<button class="row-btn" onclick="flyTo(${p.x},${p.y},${p.plane},10);inspectTile(${p.x},${p.y},${p.plane});"><span>(${p.x}, ${p.y}, P${p.plane})</span><span class="badge loc">${esc(p.category)}</span></button>`
      ).join("");
    }
  } else if (kind === "quest") {
    html += `<div class="muted" style="margin-bottom:6px;">${esc(d.description)}</div><div class="kv">
      <div class="k">Tier</div><div class="v">${d.members ? "Members" : "F2P"} • ${d.quest_points} QP • Diff ${d.difficulty}</div>
      <div class="k">Start Tile</div><div class="v">${d.start_coord ? `(${d.start_coord.x}, ${d.start_coord.y}, P${d.start_coord.plane})` : "—"}</div>
      <div class="k">Released</div><div class="v">${esc(d.release_date || "—")}</div>
    </div>`;
    if (d.start_coord) {
      html += `<div class="btn-row"><button class="primary" onclick="flyTo(${d.start_coord.x},${d.start_coord.y},${d.start_coord.plane},9)">Fly to Quest Start</button>
        <button onclick="document.getElementById('rtTo').value='${d.start_coord.x},${d.start_coord.y},${d.start_coord.plane}';switchTab('router');">Route to Start</button></div>`;
    }
    if (d.skill_requirements.length) {
      html += `<h4>Skill Requirements</h4>` + d.skill_requirements.map(r => `<span class="tag gold">${esc(r.skill)} ${r.level}</span>`).join("");
    }
    if (d.prerequisites.length) {
      html += `<h4>Prerequisite Quests</h4>` + d.prerequisites.map(p => `<button class="row-btn" onclick="openEntity('quest',${p.row_id})"><span>${esc(p.name)}</span><span class="badge quest">Prereq</span></button>`).join("");
    }
    if (d.xp_rewards.length) {
      html += `<h4>XP Rewards</h4>` + d.xp_rewards.map(x => `<span class="tag safe">${esc(x.skill)} +${x.xp.toLocaleString()}</span>`).join("");
    }
  } else if (kind === "varbit") {
    html += `<div class="kv">
      <div class="k">Backing Varp</div><div class="v"><a href="#" style="color:var(--purple)" onclick="openEntity('varp',${d.varp_id});return false;">varp:${d.varp_id}</a></div>
      <div class="k">Bit Slice</div><div class="v">bits ${d.lsb}..${d.msb} (${d.bit_width} bits, max ${d.max_value})</div>
    </div>`;
    if (d.cs2_scripts.length) {
      html += `<h4>CS2 Scripts Touching This Varbit (${d.cs2_scripts.length})</h4>` + d.cs2_scripts.slice(0, 15).map(s =>
        `<button class="row-btn" onclick="openEntity('cs2',${s.script_id})"><span>${esc(s.name || "cs2_" + s.script_id)}</span><span class="badge cs2">${esc(s.access)} ×${s.count}</span></button>`
      ).join("");
    }
    if (d.npcs_using.length) {
      html += `<h4>NPC Transforms</h4>` + d.npcs_using.slice(0, 12).map(n => `<button class="row-btn" onclick="openEntity('npc',${n.id})"><span>${esc(n.name)}</span><span class="badge npc">#${n.id}</span></button>`).join("");
    }
    if (d.locs_using.length) {
      html += `<h4>Object Transforms</h4>` + d.locs_using.slice(0, 12).map(l => `<button class="row-btn" onclick="openEntity('loc',${l.id})"><span>${esc(l.name)}</span><span class="badge loc">#${l.id}</span></button>`).join("");
    }
  } else if (kind === "region") {
    html += `<div class="kv">
      <div class="k">Region Key</div><div class="v">${esc(d.region_key)} (#${d.id})</div>
      <div class="k">Area</div><div class="v">${esc(d.area_label || "—")}</div>
      <div class="k">Walk / Water</div><div class="v">${d.walkable_tiles} / ${d.water_tiles}</div>
      <div class="k">Safespots</div><div class="v">1×1: ${d.safespot_1x1_tiles} | 2×2: ${d.safespot_2x2_tiles}</div>
      <div class="k">Doors / Comps</div><div class="v">${d.door_count} doors | ${d.component_count} islands</div>
    </div>
    <div class="btn-row"><button class="primary" onclick="flyTo(${d.center.x},${d.center.y},0,7)">Fly to Region</button></div>`;
    flyTo(d.center.x, d.center.y, 0, Math.max(state.zoom, 6));
  } else {
    html += `<pre style="font-family:var(--mono);font-size:11px;white-space:pre-wrap;color:var(--muted);">${esc(JSON.stringify(d, null, 2))}</pre>`;
  }

  html += `</div>`;
  box.innerHTML = html;
}

// Omnisearch (Cmd+K)
const searchInput = document.getElementById("searchInput");
const searchDrop = document.getElementById("searchDrop");
const KINDS = ["", "item", "npc", "loc", "quest", "varbit", "dbrow", "area", "region", "cs2"];
document.getElementById("searchKinds").innerHTML = KINDS.map(k =>
  `<span class="pill ${k === "" ? "active" : ""}" data-k="${k}">${k || "All"}</span>`
).join("");
document.querySelectorAll("#searchKinds .pill").forEach(p => p.addEventListener("click", () => {
  state.searchKind = p.dataset.k;
  document.querySelectorAll("#searchKinds .pill").forEach(x => x.classList.toggle("active", x.dataset.k === state.searchKind));
  doSearch();
}));

let searchTimer = null;
async function doSearch() {
  const q = searchInput.value.trim();
  if (!q) { searchDrop.classList.remove("open"); return; }
  const rows = await api(`/api/search?q=${encodeURIComponent(q)}&kind=${encodeURIComponent(state.searchKind)}&limit=30`);
  const resEl = document.getElementById("searchResults");
  if (!rows.length) {
    resEl.innerHTML = `<div class="s-item"><span class="muted">No matches for "${esc(q)}"</span></div>`;
  } else {
    resEl.innerHTML = rows.map(r => `
      <div class="s-item" onclick="openEntity('${esc(r.kind)}',${r.id})">
        <div><div class="s-title">${esc(r.title)}</div><div class="s-sub">${esc(r.subtitle)}</div></div>
        <span class="badge ${esc(r.kind)}">${esc(r.kind)}</span>
      </div>`).join("");
  }
  searchDrop.classList.add("open");
}
searchInput.addEventListener("input", () => { clearTimeout(searchTimer); searchTimer = setTimeout(doSearch, 110); });
searchInput.addEventListener("focus", () => { if (searchInput.value.trim()) searchDrop.classList.add("open"); });
document.addEventListener("click", e => { if (!e.target.closest(".search-wrap")) searchDrop.classList.remove("open"); });
window.addEventListener("keydown", e => {
  if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === "k") { e.preventDefault(); searchInput.focus(); searchInput.select(); }
  if (e.key === "Escape") searchDrop.classList.remove("open");
});

// Nearest POI Finder
async function runNearest() {
  const x = document.getElementById("nearX").value;
  const y = document.getElementById("nearY").value;
  const cat = document.getElementById("nearCat").value;
  const nm = document.getElementById("nearName").value;
  const rows = await api(`/api/nearest?x=${x}&y=${y}&plane=${state.plane}&category=${encodeURIComponent(cat)}&name=${encodeURIComponent(nm)}&limit=20`);
  document.getElementById("nearestResults").innerHTML = rows.map(r => `
    <button class="row-btn" onclick="flyTo(${r.x},${r.y},${r.plane},9);inspectTile(${r.x},${r.y},${r.plane});">
      <div><b>${esc(r.name)}</b> <span class="muted">(${r.x},${r.y}) ${esc(r.area_label)}</span></div>
      <span class="tag gold">${r.chebyshev_tiles}t (~${r.est_run_sec}s)</span>
    </button>`).join("") || `<div class="muted">No matching POIs found on plane ${state.plane}.</div>`;
}
document.getElementById("btnRunNearest").addEventListener("click", runNearest);
document.getElementById("btnNearUseSelected").addEventListener("click", () => {
  if (state.selectedTile) {
    document.getElementById("nearX").value = state.selectedTile.x;
    document.getElementById("nearY").value = state.selectedTile.y;
    runNearest();
  }
});

// World Router
document.getElementById("btnRunRoute").addEventListener("click", async () => {
  const f = document.getElementById("rtFrom").value;
  const t = document.getElementById("rtTo").value;
  const m = document.getElementById("rtMagic").value;
  const a = document.getElementById("rtAgility").value;
  const res = await api(`/api/route?from=${encodeURIComponent(f)}&to=${encodeURIComponent(t)}&magic=${m}&agility=${a}`);
  state.routePath = res;
  render();
  if (res.waypoints && res.waypoints.length) {
    flyTo(res.waypoints[0][0], res.waypoints[0][1], res.waypoints[0][2], Math.min(state.zoom, 2.5));
  }
  document.getElementById("routeResult").innerHTML = res.found ? `
    <div class="card">
      <h3>Route Found <span class="badge">${esc(res.backend)}</span></h3>
      <div class="kv">
        <div class="k">Total Time</div><div class="v">${res.total_ticks} ticks (${res.total_seconds}s)</div>
        <div class="k">Portals Used</div><div class="v">${esc((res.portals_used || []).join(" → ") || "Direct walk/run")}</div>
      </div>
      <h4>Waypoints</h4>
      ${res.waypoints.map((w,i) => `<button class="row-btn" onclick="flyTo(${w[0]},${w[1]},${w[2]},7)"><span>Step ${i}: (${w[0]}, ${w[1]}, P${w[2]})</span><span class="badge">Fly</span></button>`).join("")}
    </div>` : `<div class="card"><span class="tag warn">Unreachable</span></div>`;
});
document.getElementById("btnClearRoute").addEventListener("click", () => { state.routePath = null; document.getElementById("routeResult").innerHTML = ""; render(); });
document.getElementById("btnRouteSyncLive").addEventListener("click", () => {
  if (!state.liveState || !state.liveState.skills) return;
  document.getElementById("rtMagic").value = state.liveState.skills.Magic || 1;
  document.getElementById("rtAgility").value = state.liveState.skills.Agility || 1;
  if (state.liveState.current_region && state.liveState.current_region.center) {
    const c = state.liveState.current_region.center;
    document.getElementById("rtFrom").value = `${c.x},${c.y},0`;
  }
});

// DPS & GE Tools
document.getElementById("btnCalcDps").addEventListener("click", async () => {
  const qs = new URLSearchParams({
    style: document.getElementById("dpsStyle").value,
    speed: document.getElementById("dpsSpeed").value,
    atk_lvl: document.getElementById("dpsAtkLvl").value,
    str_lvl: document.getElementById("dpsStrLvl").value,
    eq_atk: document.getElementById("dpsEqAtk").value,
    eq_str: document.getElementById("dpsEqStr").value,
    npc_def: document.getElementById("dpsNpcDef").value,
    npc_hp: document.getElementById("dpsNpcHp").value,
  });
  const d = await api(`/api/dps?${qs}`);
  document.getElementById("dpsOut").innerHTML = `<div class="kv" style="margin-top:8px;">
    <div class="k">DPS</div><div class="v" style="color:var(--green);font-weight:700;">${d.dps}</div>
    <div class="k">Max Hit</div><div class="v">${d.max_hit}</div>
    <div class="k">Hit Chance</div><div class="v">${(d.hit_chance * 100).toFixed(2)}%</div>
    <div class="k">Mean TTK</div><div class="v">${d.mean_ttk_sec != null ? d.mean_ttk_sec + "s" : "∞"}</div>
  </div>`;
});
document.getElementById("btnDpsSyncLive").addEventListener("click", () => {
  if (!state.liveState || !state.liveState.skills) return;
  const s = state.liveState.skills;
  const st = document.getElementById("dpsStyle").value;
  if (st === "ranged") { document.getElementById("dpsAtkLvl").value = s.Ranged || 1; }
  else if (st === "magic") { document.getElementById("dpsAtkLvl").value = s.Magic || 1; }
  else { document.getElementById("dpsAtkLvl").value = s.Attack || 1; document.getElementById("dpsStrLvl").value = s.Strength || 1; }
});
document.getElementById("btnRunFlips").addEventListener("click", async () => {
  const b = document.getElementById("flipBudget").value;
  const v = document.getElementById("flipVol").value;
  document.getElementById("flipsOut").innerHTML = `<div class="muted">Fetching live Wiki Prices...</div>`;
  try {
    const res = await api(`/api/flips?budget=${b}&min_vol=${v}&max=12`);
    document.getElementById("flipsOut").innerHTML = `<table><thead><tr><th>Item</th><th class="num">Buy</th><th class="num">Margin</th><th class="num">4h Profit</th></tr></thead><tbody>` +
      res.flips.map(f => `<tr style="cursor:pointer" onclick="openEntity('item',${f.id},true)"><td>${esc(f.name)}</td><td class="num">${f.buy_price.toLocaleString()}</td><td class="num" style="color:var(--green)">+${f.net_margin_gp.toLocaleString()}</td><td class="num" style="color:var(--accent)">${f.est_profit_4h_limit_gp.toLocaleString()}</td></tr>`).join("") +
      `</tbody></table>`;
  } catch (err) {
    document.getElementById("flipsOut").innerHTML = `<span class="tag warn">Price fetch unavailable offline</span>`;
  }
});

// Live RuneLite Companion Poller (read-only)
async function refreshLive() {
  try {
    const ls = await api("/api/live");
    state.liveState = ls;
    const chip = document.getElementById("liveChip");
    const chipTxt = document.getElementById("liveChipText");
    if (ls.active) {
      chip.classList.remove("idle");
      const rlbl = ls.current_region ? (ls.current_region.area_label || ls.current_region.region_key) : "Live";
      chipTxt.textContent = `Cmb ${ls.combat_level} • ${ls.quest_points} QP • ${rlbl}`;
    } else {
      chip.classList.add("idle");
      chipTxt.textContent = "Live: Waiting";
    }
    renderLivePane(ls);
    render();
  } catch (_) {}
}

function renderLivePane(ls) {
  const el = document.getElementById("liveBody");
  if (!ls.active) {
    el.innerHTML = `<div class="card"><h3>No Live Telemetry Yet</h3><div class="muted">Start RuneLite with Dink / WikiSync pointed at your runs directory and this panel auto-updates every 4s.</div></div>`;
    return;
  }
  const skHtml = Object.entries(ls.skills).map(([k,v]) => `<div class="sk-box"><span>${esc(k)}</span><b>${v}</b></div>`).join("");
  const regBtn = ls.current_region && ls.current_region.center
    ? `<button class="primary" onclick="flyTo(${ls.current_region.center.x},${ls.current_region.center.y},0,7)">Fly to My Region (${esc(ls.current_region.area_label || ls.current_region.region_key)})</button>` : "";
  const readyF2P = (ls.quests_summary.ready_f2p || []).slice(0, 10).map(q =>
    `<button class="row-btn" onclick="openEntity('quest',${q.row_id})"><span>${esc(q.name)}</span><span class="tag safe">${q.qp} QP</span></button>`
  ).join("");
  const recentHtml = (ls.recent_events || []).slice(0, 12).map(e =>
    `<div style="font-size:11.5px;padding:4px 0;border-bottom:1px solid rgba(38,50,71,0.4);"><span class="badge">${esc(e.type)}</span> ${esc(e.summary)}</div>`
  ).join("");

  el.innerHTML = `
    <div class="card">
      <h3>Live RuneLite Account <span class="tag safe">Cmb ${ls.combat_level}</span></h3>
      <div class="kv">
        <div class="k">Total Level</div><div class="v">${ls.total_level}</div>
        <div class="k">Quest Points</div><div class="v">${ls.quest_points} QP (${ls.quests_summary.completed} done / ${ls.quests_summary.ready_to_start} ready)</div>
        <div class="k">Sources</div><div class="v">${esc((ls.sources || []).join(", "))}</div>
      </div>
      <div class="btn-row">${regBtn}</div>
      <h4>Skills</h4>
      <div class="skills-grid">${skHtml}</div>
    </div>
    <div class="card">
      <h3>F2P Quests Ready Now (${(ls.quests_summary.ready_f2p || []).length})</h3>
      ${readyF2P || '<div class="muted">All F2P quests completed or locked!</div>'}
    </div>
    <div class="card">
      <h3>Recent Dink Events (${ls.dink_event_count})</h3>
      ${recentHtml || '<div class="muted">No events recorded yet.</div>'}
    </div>`;
}

// Live Play Session + Lua 5.1 Poller
async function refreshPlay() {
  try {
    const ps = await api("/api/play/state");
    state.playState = ps;
    renderPlayPane(ps);
    if (ps && ps.active) render();
  } catch (_) {}
}

function renderPlayPane(ps) {
  const badge = document.getElementById("playBackendBadge");
  const sum = document.getElementById("playSummary");
  const panelsEl = document.getElementById("playLuaPanels");
  const logEl = document.getElementById("playChatLog");
  if (!ps || !ps.active) {
    badge.textContent = "idle";
    return;
  }
  const w = ps.world || {};
  const p = w.player || {};
  const lua = ps.lua || {};
  badge.textContent = `${w.backend} • t${w.tick || 0}`;
  sum.innerHTML = `Pos <b>(${p.x}, ${p.y}, P${p.plane || 0})</b> [${esc(w.area_label || "")}] • HP <b>${p.hp}/${p.max_hp}</b> • ${esc(lua.lua_version || "Lua off")} (${Object.keys(lua.plugins || {}).length} plugins)`;
  const phtml = (lua.panels || []).map(pan =>
    `<div class="card"><h3>${esc(pan.title)} <span class="badge">${esc(pan.plugin)}</span></h3>` +
    (pan.lines || []).map(l => `<div style="font-family:var(--mono);font-size:11.5px;margin:2px 0;">${esc(l)}</div>`).join("") +
    `</div>`
  ).join("");
  panelsEl.innerHTML = phtml || `<div class="card"><div class="muted">No Lua plugin panels active.</div></div>`;
  logEl.innerHTML = (w.chat_log || []).slice(-8).map(l => `<div>${esc(l)}</div>`).join("") || "No events yet.";
}

async function runPlayCmd(cmd) {
  const r = await fetch("/api/play/cmd", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ cmd }),
  });
  const d = await r.json();
  document.getElementById("playCmdOut").textContent = d.result ? d.result.message : (d.error || "err");
  if (d.state) {
    state.playState = d.state;
    renderPlayPane(d.state);
    render();
  }
}

document.getElementById("btnPlayRun").addEventListener("click", () => {
  const inp = document.getElementById("playCmdInput");
  if (inp.value.trim()) runPlayCmd(inp.value.trim());
});
document.getElementById("playCmdInput").addEventListener("keydown", e => {
  if (e.key === "Enter" && e.target.value.trim()) runPlayCmd(e.target.value.trim());
});
document.getElementById("btnPlayTick").addEventListener("click", () => runPlayCmd("tick 1"));
document.getElementById("btnPlayGoBank").addEventListener("click", () => runPlayCmd("go bank"));
document.getElementById("btnPlayAttack").addEventListener("click", () => runPlayCmd("attack goblin"));
document.getElementById("btnPlayLoot").addEventListener("click", () => runPlayCmd("loot"));
document.getElementById("btnPlayReloadLua").addEventListener("click", () => runPlayCmd("lua reload"));
document.getElementById("btnPlayFlyMe").addEventListener("click", () => {
  const p = state.playState && state.playState.world && state.playState.world.player;
  if (p) flyTo(p.x, p.y, p.plane || 0, Math.max(state.zoom, 10));
});
document.getElementById("btnLuaEval").addEventListener("click", async () => {
  const code = document.getElementById("luaEvalInput").value.trim();
  const r = await fetch("/api/play/lua/eval", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ code }),
  });
  const d = await r.json();
  document.getElementById("luaEvalOut").textContent = d.ok ? `=> ${d.result_str}` : `ERROR: ${d.error}`;
});

// Bootstrap
(async function init() {
  const stats = await api("/api/stats");
  document.getElementById("statsBadge").textContent =
    `${(stats.regions_decoded||0).toLocaleString()} regions • ${(stats.items||0).toLocaleString()} items • ${(stats.npcs||0).toLocaleString()} NPCs • ${(stats.world_pois_stored||0).toLocaleString()} POIs`;
  await setPlane(0);
  const lsel = document.getElementById("landmarkSel");
  Object.entries(state.overview.landmarks || {}).sort().forEach(([k, v]) => {
    const opt = document.createElement("option");
    opt.value = v.join(",");
    opt.textContent = k.replace(/_/g, " ").replace(/\b\w/g, c => c.toUpperCase());
    lsel.appendChild(opt);
  });
  resizeCanvas();
  await refreshLive();
  await refreshPlay();
  if (state.playState && state.playState.active) {
    switchTab("play");
    const p = state.playState.world && state.playState.world.player;
    if (p) flyTo(p.x, p.y, p.plane || 0, 12);
  }
  setInterval(refreshLive, 4000);
  setInterval(refreshPlay, 600);
})();
</script>
</body>
</html>
"""
