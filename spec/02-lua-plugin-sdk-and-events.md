# Embedded Lua 5.1 Plugin SDK, Watchdog, Persistence & Event Registry Specification

Clean-room architectural specification paired with [`lua-event-registry.json`](lua-event-registry.json), [`../include/freerunescape.h`](../include/freerunescape.h), and [`../tools/osrs_lua_sdk/`](../tools/osrs_lua_sdk/).

## Part I — Plugin Engine, Execution Watchdog & SQLite `Persistence.db`

Clean-room architectural specification derived from static function-level analysis of `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`).

## 1. Runtime Stack & Module Layout

Static RTTI and `sol2` compile-time type-name (`sol::detail::ctti_get_type_name`) evidence establishes the exact embedded stack:

- **VM**: Embedded **Lua 5.1** (`"Lua 5.1"`, `"Copyright (C) 1994-2012 Lua.org, PUC-Rio"`, `0x1010e0013`) bound via **`sol2`** (`sol::detail::ctti_get_type_name`, `sol.*_user` metatable naming observed in `fn_10005f820`).
- **UI**: Embedded **Dear ImGui** wrapped behind a typed Lua UI hierarchy (`jag::oldscape::lui::*`, `LuaImGuiBinding`).
- **Source Module Topology** (9 observed translation units under `projects/osclient/lua/`):
  - `LuaEngine.cpp` — VM lifecycle, `LUA_ENGINE` registry, watchdog hook, event dispatch, remote debugger
  - `LuaGraphicsPrimitive.cpp` — 2D overlay primitive drawing (`LuaGraphics`, `LuaGraphicsPrimitive`)
  - `LuaIfTypeBinding.cpp` — Widget/interface query bindings (`osrs.IfType`, `osrs.InterfaceQuery`, `osrs.ComponentList`)
  - `LuaPersistenceBinding.cpp` — SQLite `Persistence.db` / `PluginData` key-value store
  - `ScriptOpsLuaBinding.h` — High-level game-state & highlight channel operations (`ScriptOpsBinding`)
  - `binding/CommonBinding.cpp` — Config decoders (`LuaObjType`, `LuaNpcType`, `LuaLocType`, etc.)
  - `binding/HelpersBinding.cpp` — Geometry, regex, collision, minimenu, picking helpers
  - `ui/InputText.cpp`, `ui/UiPrimitive.h` — ImGui widget primitives

## 2. Beta-World & Feature Gate (`0x10078bf30`)

Decompilation of `fn_10078bf30` (`size=0xc90`) establishes the exact three-condition architectural gate governing developer/plugin console commands:

```text
if (client->privilege_level (+0x3260) < 2)
   AND ((client->env_flags (+0x30c4) & 0x08) == 0)
   AND ((client->world_flags (+0x2fb4) & 0x40000) == 0):
    log(level=5, "lua commands not enabled outside of beta worlds")
    return
if client->lua_engine (+0x4185a0) == nullptr:
    return
// Register Lua console commands
```

- Bit `0x40000` (bit 18) of the world-flags bitmask at `client + 0x2fb4` is the **Beta World** flag.
- When admitted (beta world, dev/QA flag, or privilege >= 2) and `LuaEngine` is initialized, the command dispatcher registers 13+ Lua management commands (`0x1010e8bdd..0x1010e8ef3`):
  `runlua`, `luaplugin`, `luavar`, `luapath`, `luaextract`, `luadebug`, `luavm`, `luatoggle`, `luadevtoggle`, `luareset`, `luaclear`, `restrictunverified`, `disableplugins`, `listversion`.

## 3. Complete `osrs.*` Binding Architecture (56 Usertypes / 105 `sol2` Classes)

### 3.1 Core Engine, Entities, World & Config Decoders
- **Coordinates & Math**: `osrs.Vector2`, `osrs.MapCoord`, `osrs.FineCoord`, `osrs.InterfaceCoordinates`, `osrs.Colour`, `osrs.Colour4`, `osrs.IntArray`, `LuaBitwiseBinding`, `LuaRegexBinding::LuaRegex`.
- **Entities & Game Types**: `osrs.EntityBase`, `osrs.Entity`, `osrs.Npc`, `osrs.NpcType`, `osrs.Player`, `osrs.LocType`, `osrs.ObjType`, `osrs.ObjPileType`, `osrs.Typecode`, `rs2lib::CoordGrid`, `rs2lib::StockPlayerOffer`, `HintArrow` (`ArrowMode`).
- **Interfaces / Widgets**: `osrs.IfType` (`ModelTypes`), `osrs.InterfaceQuery`, `osrs.ComponentList`.
- **Cache Config Decoders (`LuaConfigDecoders`, `0x1010d98b6..0x1010d992f`)**: Direct read-only Lua accessors for `objtypes`, `npctypes`, `questtypes`, `loctypes`, `seqtypes`, `spottypes`, `soundtypes`, `spritetypes`, `varctypes`, `sfxtypes`, `miditypes`, `jingletypes`, `ambientsoundtypes`.
- **Collision & Picking**: `LuaCollisionMap` (`WALK_BLOCK_FLAGS`, `BLOCK_NPC_AND_PLAYERS`, `lineOfSight`, `lineOfWalk`, `getBitFlags`), `MinimenuBinding`, `MousePickingHelperBinding`, `LuaClientStateBinding::ProfileType`.

### 3.2 `ScriptOpsBinding` (`0x10030d560`, `0x10032b090`, `0x10033ec80`)
Exposes entity/tile/object highlighting channels, projectile visibility, friends chat, and entity queries:
- **Queries**: `getNpcIdByNameAll`, `getPlayerIdByName`, `friendsChatGetDisplayName`, `friendsChatGetChatCount`, `npcCreationCycle`, `playerRouteLength`, `areProjectilesRendered`, `renderProjectiles`.
- **Highlight Channel API**: `highlightNpcChannelActive`, `highlightNpcTypeOn`/`Off`/`ChannelActive`, `highlightTileOff`/`ChannelActive`, `highlightPlayerOn`/`Off`/`ChannelActive`, `highlightObjChannelActive`, `highlightObjTypeOn`/`Off`/`ChannelActive`, plus `*ChannelsGetActive`, `highlightChannelConfigure`, `highlightChannelConfigGet`, `highlightCategoryEnabledConfigGet`.
- **`osrs.ClientOp.HighlightConfig` (`LuaHighlightConfig`)** fields: `highlightColour`, `outlineWidth`, `enableModelOutline`, `enableTileOutline`, `enableModelFill`, `enableTileFill`, `alwaysOnTop`, `showInsideEdges`, `saveToFile`, `snapToGrid`, `swOnly`, `ignoreRebuild`, `disableModel`, `isEnabled`.

### 3.3 `UtilsBinding` (`0x1002f9a40`)
Exposes runtime helpers: `getTime`, `printf`, `message`, `messagef`, `getPluginDirectory`, `getPluginRootDirectory`, `getPluginSharedDirectory`, `setAnimationOverride`, `clearAnimationOverride`, `clearAnimationOverridesAll`, `isAnimationOverridden`, `getAnimationOverride`, `setClipboard`, `sendNotification`, `registerDisableCallback`, `consoleCommand`, `getCollisionMaps`, `Screenshot`, `PlatformType`, `TypecodeEntityType`.

### 3.4 ImGui UI Toolkit (`osrs.Ui.*`, 33 Usertypes)
- **Containers & Layout**: `osrs.Ui.WindowHolder`, `osrs.Ui.Window`, `osrs.Ui.Pane`, `osrs.Ui.Container`, `osrs.Ui.Grid`, `osrs.Ui.TabBox`, `osrs.Ui.PopUp`, `osrs.Ui.CollapsingHeader`, `osrs.Ui.Tooltip`, `LayoutMode` (`luadefault`, `canvas`, `leftPanel`).
- **Controls**: `osrs.Ui.Button`, `osrs.Ui.TextButton`, `osrs.Ui.ImageButton`, `osrs.Ui.Checkbox`, `osrs.Ui.RadioButtonGroup`, `osrs.Ui.Dropdown`, `osrs.Ui.Selectable`, `osrs.Ui.SliderInt`, `osrs.Ui.VSliderInt`, `osrs.Ui.InputText`, `osrs.Ui.TextBox`, `osrs.Ui.ColourPicker`, `osrs.Ui.Image`, `osrs.Ui.Dummy`.
- **Mixins & Primitives**: `osrs.Ui.Renderable`, `osrs.Ui.Interactable`, `osrs.Ui.Styled`, `osrs.Ui.Positioned`, `osrs.Ui.AutoPositioned`, `osrs.Ui.ProportionPositioned`, `osrs.Ui.Sized`, `osrs.Ui.AutoSized`, `osrs.Ui.ProportionSized`, `osrs.Ui.Rect`, `osrs.Ui.ValueListener`.
- **2D Canvas (`LuaGraphicsPrimitive`)**: `Shape`, `PrimitiveType`, `ShadingType`, `TextHAlign`, `TextVAlign`, `Font`, `BlendMode`, `worldToScreenCoord`, `clientDimensions`, z-ordering (`sortAbove`, `sortAt`, `sortBelow`).

## 4. Event Hook Dispatch & Execution Sandbox

### 4.1 Event Subscription & Callback Table (`0x1004e2a80`, `0x10053adb0`)
- Global Lua state maintains `LUA_ENGINE`, `sys_PluginId`, and `sys_CallbackTable` (`0x1010d97fa..0x1010d9812`).
- `fn_10053adb0` implements `subscribe(eventType, callback)`:
  1. Rejects `nil` callbacks (`"Attempted to subscribe a nil method to event type %i"`).
  2. Resolves event hook slot via `0x10053ab10(eventRegistry, eventType)`; rejects unexposed event IDs (`"Failed to subscribe to event type %i, no associated hooks are exposed for this type"`).
  3. Reads the active plugin's numeric ID from the Lua registry (`*(engine + 0x130)` -> `sys_PluginId`) using `llround` integer validation.
  4. Registers the Lua function reference against `(eventType, pluginId)` inside the callback table via `0x1004ede90`.
- `osrs.HookReq` (`fn_10005f820`) represents hook request objects (e.g., `isMouseEvent`).

### 4.2 Execution Time Watchdog (`0x10048c440`)
- Installed as a Lua debug hook; on each hook invocation, `fn_10048c440` reads `std::chrono::steady_clock::now()`, converts nanoseconds to milliseconds (`now / 1_000_000`), and checks:
  `(now_ms - *(engine + 0x110)) < *(engine + 0x120)` (configured max pcall budget in ms).
- When exceeded, inspects the Lua activation record with `lua_getinfo(L, "fSnl", &ar)` (`0x100fdb430`) and aborts execution with `"Max pcall time of %d ms exceeded in %s method [%s], line: %d"`.

### 4.3 Security & Integrity Boundaries
- **Mod.io Distribution & Dependency Resolution (`0x1002c6bb0`, `0x1002cc0c0`, `0x1002e3590`)**:
  - Downloads are restricted to plugin IDs present in the client's Mod.io catalog hash map (`"Provided plugin id was not pulled from Mod.io and should not be accessible..."`).
  - Parses `modfile.download.binary_url`, recursively downloads and executes all `"dependency"` IDs before running the target plugin's entry point (`index.lua`), and checks `api_version` (`%d.%d.%d` major/minor compatibility).
  - Supports local `"In-Development Plugin"` registration (`fn_1002e67a0`) and internal `"Synthetic Plugin"` (`author="OSRSClient"`, `api_version="1.99.99"`, `fn_1002e71c0`).
- **File Integrity & Custom `require` (`0x1005f69c0`)**:
  - Replaces standard Lua module loading with manifest-validated file loading (`file_manifest`, `"require validated_file_load error: %s"`, `"Plugin File [%s] for Plugin %s has been modified. Please reinstall."`).
- **HTTP Domain Whitelist (`0x100507630`)**:
  - `LuaHTTPBinding` (`HTTPRequestMethods`, `HTTPRequestBodyDataType`, `application/json`, `image/png`, `multipart/form-data`) checks every target URL against the plugin manifest's `http_urls` allowlist (`"URL [%s] not in Whitelist."`).
- **Remote Lua Debugger (`0x1010dff38..0x1010e00e7`)**:
  - Embedded standalone Asio TCP JSON-RPC debugger (`kqueue` reactor, `protocol_version`) supporting `add_breakpoint`, `clear_breakpoints`, `continue`, `pause`, `step`, `step_in`, `step_out`, `get_stacktrace`, `get_local_variable` (`global`/`upvalue`/`local`), and `eval`.

## 5. SQLite `PluginData` Persistence Contract (`0x1002f6ef0`, `0x1002f7720`, `0x1002e14e0`)

Decompilation proves a **dual-scope** asynchronous SQLite persistence model backed by `Persistence.db` (`osrs.sqlResult`: `getRows`, `isEmpty`, `getColumns`, `isSuccess`, `getError`):

### 5.1 Database Scope Routing (`fn_1002f7720`)
- **`is_global == 0` (Per-Account / Profile Scope)**: Calls `fn_1002f6ef0`, opening `<account_profile_dir>/<plugin_subdir>/Persistence.db`. Reuses the cached `0x138`-byte `SqliteDB` object when the resolved path matches; otherwise tears down and reopens.
- **`is_global != 0` (Global Scope)**: Opens `<client_data_root>/Old School Runescape/<plugin_subdir>/Persistence.db`.

### 5.2 Schema & Parameterized Operations (`fn_1002e14e0`, `0x1010cdb65..0x1010cdcf6`)

```sql
CREATE TABLE IF NOT EXISTS PluginData (
    pluginName TEXT,
    plugKey    TEXT,
    plugValue  TEXT,
    PRIMARY KEY(pluginName, plugKey)
);
```

| Operation | Exact Prepared SQL | Notes |
|---|---|---|
| Upsert (`fn_1002e14e0`) | `INSERT INTO PluginData (pluginName, plugKey, plugValue) VALUES (?, ?, ?) ON CONFLICT(pluginName, plugKey) DO UPDATE SET plugValue = excluded.plugValue` | `pluginId == 2` maps to reserved namespace `"EnginePersistence"`; other IDs resolve plugin name via `0x1002e9630` |
| Read | `SELECT plugValue FROM PluginData WHERE pluginName = ? AND plugKey = ?` | Parameterized 2-arg binding |
| Delete key | `DELETE FROM PluginData WHERE pluginName = ? AND plugKey= ?` | Scoped to owning plugin |
| Delete plugin | `DELETE FROM PluginData WHERE pluginName = ?` | Used on plugin uninstall/reset |
| Wipe all | `DELETE from PluginData;` | Used by `luareset` |

Settings schemas (`settings.json`) are stored under key `__sys__plugin_settings__akin1257` and support typed UI widgets: `checkbox`, `radiogroup`, `number_range` (`min`/`max`), `colour`, `options`, and `label`.

---

## Part II — Complete 65-Entry Event Registry, `GameStateTrigger` & `ClientTriggerType`

Clean-room architectural and registry specification derived from read-only static analysis of `osclient` (Mach-O `x86_64`, UUID `7215D2F8-C98E-3A9E-AA17-1244C2FDD823`). Machine-readable companion: [lua-event-registry.json](lua-event-registry.json).

---

## 1. Dual Event Subscription Architecture

Static analysis of `fn_1004e2a80`, `fn_1004ea260`, `fn_1004ed110`, `fn_1005141c0`, `fn_10053ab10`, `fn_10053adb0`, and `fn_10053b1d0` establishes that `osclient`'s embedded Lua 5.1 (`sol2`) plugin engine operates **two distinct event subscription rails** sharing the same canonical 65-entry **`LuaEventType`** enum (`-1..63`):

1. **Global Event Bus (`osrs.Events.subscribe` / `osrs.Events.unsubscribe`)** — bound by `fn_1004ea260`:
   - Accepts **every** valid event ID `0..62` (`<= 0x3E`, rejecting `> 0x3E` via `"Invalid event: %d"` in `fn_1004ed110`).
   - Returns a monotonic 64-bit subscription handle (`uint64`) and supports unsubscribing by either `(callback, eventType)` (`fn_1004ed690`) or `(subscriptionHandle)` (`fn_1004ed820`).
   - Serves global lifecycle, input, world-op, minimenu, client-script, tick, entity-load, transmit, and profiling events.
2. **Component / Interface Hook Registry (`IfType` / `Component:subscribe` / `unsubscribe`)** — bound by `fn_1005141c0`, invoked through `sol2` thunks `fn_10064f2f0` / `fn_100650de0` into `fn_10053adb0` (`subscribe`) and `fn_10053b1d0` (`unsubscribe`):
   - Resolves an event ID to an in-object hook vector slot via `fn_10053ab10(componentRegistry, eventType)`.
   - Bounded strictly to **`2..60`** (`0x02..0x3C`, 59 switch-table slots at `0x10053acb8`): **36 exposed event IDs** map to member offsets `component + 0x350 .. + 0xA58`; **23 unexposed IDs** inside `2..60` (plus 6 IDs outside `2..60`) return `nullptr` and log `"Failed to subscribe to event type %i, no associated hooks are exposed for this type"`.

---

## 2. Core Native Functions & Runtime Contracts

### 2.1 Engine Initialization & `sys_CallbackTable` (`fn_1004e2a80`)

Allocates the `0x158`-byte `LuaEngine` object, creates a fresh Lua 5.1 state, and registers core globals and subsystems:

- **Global Keys**: `LUA_ENGINE` (userdata pointer to `LuaEngine`), `osrs` (root API table), `sys_PluginId` (per-plugin numeric ID key stored at `engine + 0x130`), and `sys_CallbackTable` (callback table global at `engine + 0x150`).
- **Execution Watchdog Defaults**:
  - `engine + 0x120`: `0x3E8` (`1000` ms) default maximum `pcall` wall-clock budget.
  - `engine + 0x128`: `10_000_000` Lua debug-hook instruction count cadence (`mask = 8`, `LUA_MASKCOUNT`).
  - `engine + 0x140`: developer/privilege flag (`client->privilege_level (+0x3260) > 1`).
- **Module Loaders**: Replaces/extends `package.loaders` (slots `3` and `4`) with manifest-validated plugin loaders.
- **Subsystem Bindings**: Instantiates and binds `HookReq` (`fn_10005f820`), `Utils` (`fn_1002f9a40`), `ScriptOps` (`fn_10030d560`), `Events` (`fn_1004ea260`), `Collision` (`fn_1004cdce0`), `CollisionFlag` (`fn_1004c5520`), `IfType` (`fn_1005141c0`), and persistence/UI/config modules into the subsystem vector at `engine + 0x40..0x48`.

### 2.2 `osrs.Events` Binding & `GameStateTrigger` (`fn_1004ea260`)

1. **Bidirectional `LuaEventType` Enum Table**: Iterates the 65-entry static read-only table at `0x1011C4CE8..0x1011C52F8` (stride `0x18`: `{int32 id, pad32, const char* name, uint64 len}`), inserting **both** `osrs.Events[name] = id` and `osrs.Events[id] = name`.
2. **`osrs.Events.GameStateTrigger` Sub-table** (bidirectional `name <-> id`):

| ID | Enum Name | Meaning |
|---:|---|---|
| `0` | `ENTER_TITLE_STATE` | Client entered login/title screen |
| `1` | `ENTER_LOADING_STATE` | Client entered map/region loading state |
| `2` | `ENTER_WORLD_STATE` | Client entered live game world |
| `3` | `LEAVE_WORLD_STATE` | Client exited live game world (logout/disconnect) |
| `4` | `ENTER_WORLD_HOP_STATE` | Client initiated world hop transition |

3. **`osrs.Events.subscribe(callback, eventType) -> uint64`** (`fn_1004ed110`, `sol2` wrapper `fn_1005f8440`):
   - First checks if `(callback, eventType)` is already registered via `fn_1004edab0` (iterates event's callback hash buckets and compares Lua functions with `lua_rawequal` / `0x100fd6080`). If already present, returns the existing subscription handle without duplicating.
   - Validates `eventType <= 0x3E` (`62`, `ON_PERF_CAPTURE_END`). If `eventType > 62`, formats `"Invalid event: %d"` and raises a Lua error (`lua_error`). (Note: negative IDs such as `-1` `NULL_EVENT` are checked as signed `int32` against `0x3E` in `fn_1004ed110`; only `> 0x3E` triggers the `"Invalid event: %d"` branch.)
   - Reads active plugin ID from Lua global `sys_PluginId` with `llround` integer validation (defaults to `0xFFFFFFFFFFFFFFFF` if absent/non-integral).
   - Allocates a `0x38`-byte subscription record `{handle, lua_ref_1, lua_ref_2, plugin_id, next_ptr}`, inserts into the per-event hash map (`this + 0x10`), and returns monotonic handle `*(this + 0x70)++`.
4. **`osrs.Events.unsubscribe`** (overloaded via `sol2` dispatcher `fn_1005f93f0`):
   - **2-arg overload** `(callback, eventType)` (`fn_1004ed690`): Looks up existing handle via `fn_1004edab0`, unlinks and unrefs (`luaL_unref`) the node from the event's bucket.
   - **1-arg overload** `(handle)` (`fn_1004ed820`): Scans registered event tables to remove the matching handle across buckets.

### 2.3 Component Event Slot Resolver (`fn_10053ab10`)

- **Signature**: `HookSlot* resolve_component_hook_slot(ComponentEventRegistry* reg, int32 event_id)`
- **Range Guard**: Computes `idx = (uint32)(event_id - 2)`; if `idx > 0x3A` (`58`, i.e., `event_id < 2 || event_id > 60`), returns `nullptr`.
- **Jump Table**: 59 `int32` PC-relative entries at `0x10053ACB8`. Each exposed case returns `reg + offset`; unexposed cases jump to `0x10053ACB6` returning `0` (`nullptr`).
- **Hook Slot Struct Layout**:
  - Standard hook slots have stride `0x30` (48 bytes), containing a `std::vector<uint32_t>` of central callback IDs at `{slot + 0x18 (begin), slot + 0x20 (end), slot + 0x28 (cap)}`.
  - Three transmit hook slots (`ON_VAR_TRANSMIT` `+0x590`, `ON_INV_TRANSMIT` `+0x5D8`, `ON_STAT_TRANSMIT` `+0x620`) have stride `0x48` (72 bytes), adding a 24-byte transmit-trigger ID filter array (`varp` / `inv` / `stat` watch list) matching CS2's `if_seton*transmit` semantics.

### 2.4 Component `subscribe` (`fn_10053adb0`), `unsubscribe` (`fn_10053b1d0`), & Callback Table (`fn_1004ede90`)

- **`subscribe(self, eventType, componentReg, callbackRef)`** (`fn_10053adb0`, invoked by `fn_10064f2f0` and `fn_100650de0`):
  1. Rejects `nil` / invalid Lua refs (`ref >= 0xFFFFFFFE`), logging `"Attempted to subscribe a nil method to event type %i"`.
  2. Calls `fn_10053b1d0` first to deduplicate (removes any prior registration of the exact same Lua function on this component event).
  3. Calls `fn_10053ab10(componentReg, eventType)`. If `nullptr`, logs `"Failed to subscribe to event type %i, no associated hooks are exposed for this type"` and returns.
  4. Locates the central callback-table subsystem (vtable type ID `== 3`) in `engine->subsystems` (`engine + 0x40..0x48`).
  5. Reads `sys_PluginId` from Lua global table (validated with `llround`), registers the callback into the central callback hash map via `fn_1004ede90` (assigning monotonic 32-bit `callbackId` from the global counter at `0x101256158`), and appends `callbackId` to the hook slot's `std::vector<uint32_t>` at `slot + 0x18..0x28`.
- **`unsubscribe(self, eventType, componentReg, callbackRef)`** (`fn_10053b1d0`):
  1. Rejects `nil` refs, logging `"Attempted to unsubscribe a nil method from event type %i"`.
  2. Resolves `slot = fn_10053ab10(componentReg, eventType)`.
  3. Iterates `slot`'s `callbackId` vector, looks up each entry in subsystem-3's hash table, compares stored Lua function against `callbackRef` via `lua_rawequal` (`0x100fd6080`), unlinks/unrefs the match, and removes `callbackId` from `slot`'s vector via **swap-with-last** (`*it = *(end - 1); --end`).

### 2.5 `osrs.HookReq` & `ClientTriggerType` (`fn_10005f820`)

`osrs.HookReq` wraps CS2/client event hook request metadata for Lua handlers:
- **Properties**: `isMouseEvent`, `eventOpBase`, `trigger`.
- **`ClientTriggerType` Enum** (39 entries from static table at `0x1011B77B8..0x1011B7B5F`, IDs `10..86`):
  - World map ops/hover (`10..17`): `OPWORLDMAPELEMENT1..5`, `WORLDMAPELEMENTMOUSEOVER/LEAVE/REPEAT`
  - Inventory (`18`): `INV_CHANGED`
  - Client click/entity lifecycle (`30..46`): `GCLIENTCLICK{NPC,LOC,OBJ,PLAYER,TILE}`, `LOAD/UNLOAD{NPC,LOC,OBJ,PLAYER}`, `LOCCHANGE`, `UPDATEOBJSTACK`, `UPDATEOBJCOUNT`
  - Routing/coords (`47..50`): `COORDDESTINATION`, `COORDMOUSEOVER`, `PLAYERROUTEUPDATE`, `NPCROUTEUPDATE`
  - Scripts/UI/minimenu (`73, 76..86`): `PROC`, `CLIENTSCRIPT`, `HELDOBJOVERLAY`, `ONCLICK{LOC,OBJ,NPC,PLAYER}`, `ONMINIMENUOPEN/CLOSE`, `GROUPCHANGE`, `INTERPOLATE`

---

## 3. Complete `LuaEventType` Registry (`-1..63`, 65 Entries)

Every entry below is extracted directly from `0x1011C4CE8..0x1011C52F8` and cross-joined against `fn_10053ab10`'s 59-entry jump table (`0x10053ACB8`).

- **Total enum entries**: **65** (`-1` `NULL_EVENT`, `0..62` active event types, `63` `COUNT`)
- **`osrs.Events.subscribe` valid range**: `0..62` (63 event types; `> 62` throws `"Invalid event: %d"`)
- **Component hook resolver (`fn_10053ab10`) range**: `2..60` (59 slots)
  - **Exposed on components**: **36** event IDs (`offset 0x350..0xA58`)
  - **Unexposed inside `2..60`**: **23** event IDs (`nullptr`)
  - **Outside `2..60` range**: **6** entries (`-1, 0, 1, 61, 62, 63`)

| ID | Hex | Enum Name | Exposed (`fn_10053ab10`) | Registry Offset | Case VA | Category | Payload / Contract Notes |
|---:|---:|---|:---:|---:|---:|---|---|
| `-1` | `-0x01` | `NULL_EVENT` | No (out of range) | `nullptr` | — | `sentinel` | Null/unset event sentinel |
| `0` | `0x00` | `POINTER_MOVE` | No (out of range) | `nullptr` | — | `input_pointer` | Global bus only; cursor/touch motion |
| `1` | `0x01` | `POINTER_PRESS` | No (out of range) | `nullptr` | — | `input_pointer` | Global bus only; mouse/touch press |
| `2` | `0x02` | `POINTER_RELEASE` | **Yes** | `+0x3E0` | `0x10053ab32` | `input_pointer` | Component + global; pointer release (`0x30` slot) |
| `3` | `0x03` | `POINTER_DRAG` | No | `nullptr` | `0x10053acb6` | `input_pointer` | Global bus only (components use `ON_IF_DRAG` id 54) |
| `4` | `0x04` | `POINTER_CANCEL` | No | `nullptr` | `0x10053acb6` | `input_pointer` | Global bus only; touch/pointer cancel |
| `5` | `0x05` | `KEYBOARD_INPUT_FOCUS_CHANGE` | No | `nullptr` | `0x10053acb6` | `input_keyboard` | Global bus only; keyboard focus change |
| `6` | `0x06` | `TEXT_COMMAND_RECEIVED` | No | `nullptr` | `0x10053acb6` | `input_keyboard` | Global bus only; text/console command input |
| `7` | `0x07` | `WHEEL_SCROLL` | **Yes** | `+0x6F8` | `0x10053ac0a` | `input_pointer` | Component + global; scroll wheel (`0x30` slot) |
| `8` | `0x08` | `KEY_DOWN` | **Yes** | `+0x788` | `0x10053abc2` | `input_keyboard` | Component + global; key press (`0x30` slot) |
| `9` | `0x09` | `KEY_UP` | **Yes** | `+0x7B8` | `0x10053ac49` | `input_keyboard` | Component + global; key release (`0x30` slot) |
| `10` | `0x0A` | `KEY_TYPE` | **Yes** | `+0x758` | `0x10053ac52` | `input_keyboard` | Component + global; character typed (`0x30` slot) |
| `11` | `0x0B` | `ON_VAR_TRANSMIT` | **Yes** | `+0x590` | `0x10053abe6` | `state_transmit` | Component + global; varp update (`0x48` filtered slot) |
| `12` | `0x0C` | `ON_INV_TRANSMIT` | **Yes** | `+0x5D8` | `0x10053ac16` | `state_transmit` | Component + global; inventory update (`0x48` filtered slot; payload keys: `slot`, `items`, `fn_1004d3c40`) |
| `13` | `0x0D` | `ON_STAT_TRANSMIT` | **Yes** | `+0x620` | `0x10053ac22` | `state_transmit` | Component + global; skill/stat update (`0x48` filtered slot; payload key: `xp`, `fn_1004d5290`) |
| `14` | `0x0E` | `ON_CHAT_TRANSMIT` | **Yes** | `+0x728` | `0x10053ac64` | `social_chat` | Component + global; chat message (`0x30` slot; payload keys: `tick`, `sender`, `fn_1004d2980`) |
| `15` | `0x0F` | `ON_FRIEND_TRANSMIT` | **Yes** | `+0x7E8` | `0x10053ac5b` | `social_chat` | Component + global; friends list update (`0x30` slot; payload keys: `user`, `node`, `lastSeen`, `fn_1004d78c0`) |
| `16` | `0x10` | `ON_STOCK_TRANSMIT` | **Yes** | `+0x9F8` | `0x10053ab7a` | `economy_ge` | Component + global; Grand Exchange offer update (`0x30` slot; payload key: `offer`, `fn_1004d78c0`) |
| `17` | `0x11` | `ON_ACTIVE_OFFERS_TRANSMIT` | **Yes** | `+0xA28` | `0x10053abf2` | `economy_ge` | Component + global; active GE offers refresh (`0x30` slot) |
| `18` | `0x12` | `ON_CLAN_RECORD_TRANSMIT` | **Yes** | `+0x848` | `0x10053abaa` | `social_chat` | Component + global; clan settings/record update (`0x30` slot) |
| `19` | `0x13` | `ON_CLAN_CHANNEL_TRANSMIT` | **Yes** | `+0x878` | `0x10053ab56` | `social_chat` | Component + global; clan channel update (`0x30` slot) |
| `20` | `0x14` | `ON_FRIEND_CHANNEL_TRANSMIT` | **Yes** | `+0x818` | `0x10053ac2e` | `social_chat` | Component + global; friends-chat channel update (`0x30` slot) |
| `21` | `0x15` | `ON_TARGET_ENTER` | **Yes** | `+0x530` | `0x10053ac37` | `interface_ui` | Component + global; spell/item target cursor enters component (`0x30` slot) |
| `22` | `0x16` | `ON_TARGET_LEAVE` | **Yes** | `+0x560` | `0x10053ac7f` | `interface_ui` | Component + global; spell/item target cursor leaves component (`0x30` slot) |
| `23` | `0x17` | `ON_NPC_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; NPC interaction op triggered |
| `24` | `0x18` | `ON_LOC_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; scenery/loc interaction op triggered |
| `25` | `0x19` | `ON_TILE_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; ground tile interaction op triggered |
| `26` | `0x1A` | `ON_PLAYER_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; player interaction op triggered |
| `27` | `0x1B` | `ON_OBJ_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; ground item/obj interaction op triggered |
| `28` | `0x1C` | `ON_COMPONENT_OP` | No | `nullptr` | `0x10053acb6` | `world_op` | Global bus only; widget op triggered globally (components use `ON_IF_OP` id 56) |
| `29` | `0x1D` | `ON_RUN_ENERGY_TRANSMIT` | No | `nullptr` | `0x10053acb6` | `state_transmit` | Global bus only; run energy value updated |
| `30` | `0x1E` | `ON_RUN_WEIGHT_TRANSMIT` | No | `nullptr` | `0x10053acb6` | `state_transmit` | Global bus only; carried weight updated |
| `31` | `0x1F` | `ON_REBOOT_TIMER_TRANSMIT` | No | `nullptr` | `0x10053acb6` | `state_transmit` | Global bus only; system update countdown tick |
| `32` | `0x20` | `ON_DIALOG_ABORT` | **Yes** | `+0x8D8` | `0x10053ac6d` | `interface_ui` | Component + global; dialog closed/aborted (`0x30` slot) |
| `33` | `0x21` | `ON_SUB_CHANGE` | **Yes** | `+0x908` | `0x10053ab3e` | `interface_ui` | Component + global; sub-interface mounted/unmounted (`0x30` slot) |
| `34` | `0x22` | `ON_MAP_REBUILD_PRE` | **Yes** | `+0x968` | `0x10053abb6` | `world_lifecycle` | Component + global; fired before scene/map region rebuild (`0x30` slot) |
| `35` | `0x23` | `ON_MAP_REBUILD_POST` | **Yes** | `+0x998` | `0x10053ac88` | `world_lifecycle` | Component + global; fired after scene/map region rebuild (`0x30` slot) |
| `36` | `0x24` | `ON_MINIMENU_REBUILD` | No | `nullptr` | `0x10053acb6` | `minimenu_script` | Global bus only; right-click minimenu entries rebuilt |
| `37` | `0x25` | `ON_MINIMENU_CLICK` | No | `nullptr` | `0x10053acb6` | `minimenu_script` | Global bus only; minimenu entry clicked |
| `38` | `0x26` | `ON_CLIENTSCRIPT` | No | `nullptr` | `0x10053acb6` | `minimenu_script` | Global bus only; CS2 clientscript invocation hook |
| `39` | `0x27` | `ON_GAME_STATE_CHANGED` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; carries `GameStateTrigger` (`0..4`) |
| `40` | `0x28` | `ON_LOC_LOAD` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; scenery/loc loaded into scene |
| `41` | `0x29` | `ON_LOC_UNLOAD` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; scenery/loc unloaded from scene |
| `42` | `0x2A` | `ON_NPC_LOAD` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; NPC spawned/entered view |
| `43` | `0x2B` | `ON_NPC_UNLOAD` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; NPC despawned/left view |
| `44` | `0x2C` | `ON_GAME_TICK` | No | `nullptr` | `0x10053acb6` | `world_lifecycle` | Global bus only; 600ms server game tick boundary |
| `45` | `0x2D` | `ON_SCREEN_RESIZE` | **Yes** | `+0x938` | `0x10053ab4a` | `interface_ui` | Component + global; viewport/client resize (`0x30` slot) |
| `46` | `0x2E` | `ON_VARBIT_UPDATE` | No | `nullptr` | `0x10053acb6` | `state_transmit` | Global bus only; varbit value mutated (components use `ON_VAR_TRANSMIT` id 11) |
| `47` | `0x2F` | `ON_IF_LOAD` | **Yes** | `+0x350` | `0x10053ab9e` | `interface_ui` | Component + global; interface/component loaded (`0x30` slot; first offset in registry) |
| `48` | `0x30` | `ON_IF_CLICK` | **Yes** | `+0x380` | `0x10053ab6e` | `interface_ui` | Component + global; component clicked (`0x30` slot) |
| `49` | `0x31` | `ON_IF_CLICK_REPEAT` | **Yes** | `+0x3B0` | `0x10053abfe` | `interface_ui` | Component + global; component click held repeat (`0x30` slot) |
| `50` | `0x32` | `ON_IF_HOLD` | **Yes** | `+0x410` | `0x10053ab62` | `interface_ui` | Component + global; pointer held on component (`0x30` slot) |
| `51` | `0x33` | `ON_IF_MOUSEOVER` | **Yes** | `+0x440` | `0x10053ac9a` | `interface_ui` | Component + global; cursor entered component (`0x30` slot) |
| `52` | `0x34` | `ON_IF_MOUSEREPEAT` | **Yes** | `+0x470` | `0x10053ac91` | `interface_ui` | Component + global; cursor hovering repeat on component (`0x30` slot) |
| `53` | `0x35` | `ON_IF_MOUSELEAVE` | **Yes** | `+0x4A0` | `0x10053ab92` | `interface_ui` | Component + global; cursor left component (`0x30` slot) |
| `54` | `0x36` | `ON_IF_DRAG` | **Yes** | `+0x4D0` | `0x10053abce` | `interface_ui` | Component + global; component drag step (`0x30` slot) |
| `55` | `0x37` | `ON_IF_DRAG_COMPLETE` | **Yes** | `+0x500` | `0x10053ac40` | `interface_ui` | Component + global; component drag dropped (`0x30` slot) |
| `56` | `0x38` | `ON_IF_OP` | **Yes** | `+0x698` | `0x10053abda` | `interface_ui` | Component + global; component option invoked (`0x30` slot) |
| `57` | `0x39` | `ON_IF_OPT` | **Yes** | `+0x6C8` | `0x10053acac` | `interface_ui` | Component + global; component target-option invoked (`0x30` slot) |
| `58` | `0x3A` | `ON_IF_TIMER` | **Yes** | `+0x668` | `0x10053ab86` | `interface_ui` | Component + global; per-frame component timer hook (`0x30` slot) |
| `59` | `0x3B` | `ON_IF_MISC_TRANSMIT` | **Yes** | `+0x8A8` | `0x10053ac76` | `interface_ui` | Component + global; miscellaneous transmit hook (`0x30` slot) |
| `60` | `0x3C` | `ON_IF_COMPONENT_CHANGED` | **Yes** | `+0xA58` | `0x10053aca3` | `interface_ui` | Component + global; component property/state mutated (`0x30` slot; highest offset in registry) |
| `61` | `0x3D` | `ON_PERF_CAPTURE_START` | No (out of range) | `nullptr` | — | `diagnostics` | Global bus only; performance capture started |
| `62` | `0x3E` | `ON_PERF_CAPTURE_END` | No (out of range) | `nullptr` | — | `diagnostics` | Global bus only; performance capture ended (max valid ID in `fn_1004ed110`) |
| `63` | `0x3F` | `COUNT` | No (out of range) | `nullptr` | — | `sentinel` | Enum count sentinel (`> 0x3E` triggers `"Invalid event: %d"`) |

---

## 4. Component Registry Memory Map (Sorted by Offset)

Ordering the 36 exposed component hook slots by their struct offset reveals the exact field layout of the native `IfType` / `Component` event hook block (`+0x350..+0xA58`):

- `+0x350..+0x560` (12 x `0x30`-byte slots): Core pointer/drag/target UI hooks (`ON_IF_LOAD`, `ON_IF_CLICK`, `ON_IF_CLICK_REPEAT`, `POINTER_RELEASE`, `ON_IF_HOLD`, `ON_IF_MOUSEOVER`, `ON_IF_MOUSEREPEAT`, `ON_IF_MOUSELEAVE`, `ON_IF_DRAG`, `ON_IF_DRAG_COMPLETE`, `ON_TARGET_ENTER`, `ON_TARGET_LEAVE`)
- `+0x590..+0x668` (3 x `0x48`-byte filtered transmit slots): `ON_VAR_TRANSMIT` (`+0x590`), `ON_INV_TRANSMIT` (`+0x5D8`), `ON_STAT_TRANSMIT` (`+0x620`)
- `+0x668..+0x998` (17 x `0x30`-byte slots): Timer/op/input/social/dialog/sub/resize/map-rebuild hooks (`ON_IF_TIMER`, `ON_IF_OP`, `ON_IF_OPT`, `WHEEL_SCROLL`, `ON_CHAT_TRANSMIT`, `KEY_TYPE`, `KEY_DOWN`, `KEY_UP`, `ON_FRIEND_TRANSMIT`, `ON_FRIEND_CHANNEL_TRANSMIT`, `ON_CLAN_RECORD_TRANSMIT`, `ON_CLAN_CHANNEL_TRANSMIT`, `ON_IF_MISC_TRANSMIT`, `ON_DIALOG_ABORT`, `ON_SUB_CHANGE`, `ON_SCREEN_RESIZE`, `ON_MAP_REBUILD_PRE`, `ON_MAP_REBUILD_POST`)
- `+0x9C8`: 1 unexposed `0x30`-byte gap between `+0x998` (`ON_MAP_REBUILD_POST`) and `+0x9F8` (`ON_STOCK_TRANSMIT`)
- `+0x9F8..+0xA58` (3 x `0x30`-byte slots): `ON_STOCK_TRANSMIT` (`+0x9F8`), `ON_ACTIVE_OFFERS_TRANSMIT` (`+0xA28`), `ON_IF_COMPONENT_CHANGED` (`+0xA58`)
