-- Clean-room Lua 5.1 Sandbox & Plugin Runtime Host for FreeRuneScape.
-- Speaks newline-delimited JSON (NDJSON) over stdin/stdout with Python host.
--
-- Copyright 2026 FreeRuneScape Contributors
-- SPDX-License-Identifier: Apache-2.0

local stdin = io.stdin
local stdout = io.stdout
local stderr = io.stderr
stdout:setvbuf("line")

-- =============================================================================
-- Minimal Clean-Room JSON Encoder / Decoder (Pure Lua 5.1, Zero Dependencies)
-- =============================================================================

local json = {}

local escape_map = {
  ['"'] = '\\"',
  ['\\'] = '\\\\',
  ['\b'] = '\\b',
  ['\f'] = '\\f',
  ['\n'] = '\\n',
  ['\r'] = '\\r',
  ['\t'] = '\\t',
}

local function encode_str(s)
  return '"' .. s:gsub('[%z\1-\31\\"]', function(c)
    return escape_map[c] or string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function is_array(t)
  local max_i = 0
  local count = 0
  for k, _ in pairs(t) do
    if type(k) ~= "number" or k <= 0 or math.floor(k) ~= k then
      return false
    end
    if k > max_i then max_i = k end
    count = count + 1
  end
  return count > 0 and max_i == count
end

function json.encode(v)
  local tv = type(v)
  if v == nil then
    return "null"
  elseif tv == "boolean" then
    return v and "true" or "false"
  elseif tv == "number" then
    if v ~= v or v == math.huge or v == -math.huge then
      return "null"
    end
    if math.floor(v) == v and math.abs(v) < 2^52 then
      return string.format("%.0f", v)
    end
    return tostring(v)
  elseif tv == "string" then
    return encode_str(v)
  elseif tv == "table" then
    if is_array(v) then
      local out = {}
      for i = 1, #v do
        out[i] = json.encode(v[i])
      end
      return "[" .. table.concat(out, ",") .. "]"
    else
      local out = {}
      for k, val in pairs(v) do
        if type(k) == "string" or type(k) == "number" then
          out[#out + 1] = encode_str(tostring(k)) .. ":" .. json.encode(val)
        end
      end
      return "{" .. table.concat(out, ",") .. "}"
    end
  end
  return "null"
end

local function skip_ws(s, i)
  local _, j = s:find("^[ \t\r\n]*", i)
  return j + 1
end

local parse_val

local function parse_str(s, i)
  i = i + 1
  local out = {}
  local len = #s
  while i <= len do
    local c = s:sub(i, i)
    if c == '"' then
      return table.concat(out), i + 1
    elseif c == "\\" then
      local nxt = s:sub(i + 1, i + 1)
      if nxt == '"' or nxt == "\\" or nxt == "/" then
        out[#out + 1] = nxt; i = i + 2
      elseif nxt == "b" then out[#out + 1] = "\b"; i = i + 2
      elseif nxt == "f" then out[#out + 1] = "\f"; i = i + 2
      elseif nxt == "n" then out[#out + 1] = "\n"; i = i + 2
      elseif nxt == "r" then out[#out + 1] = "\r"; i = i + 2
      elseif nxt == "t" then out[#out + 1] = "\t"; i = i + 2
      elseif nxt == "u" then
        local hex = s:sub(i + 2, i + 5)
        local code = tonumber(hex, 16) or 32
        if code < 128 then
          out[#out + 1] = string.char(code)
        else
          out[#out + 1] = "?"
        end
        i = i + 6
      else
        out[#out + 1] = nxt; i = i + 2
      end
    else
      out[#out + 1] = c
      i = i + 1
    end
  end
  error("unterminated json string")
end

local function parse_arr(s, i)
  i = skip_ws(s, i + 1)
  local res = {}
  if s:sub(i, i) == "]" then return res, i + 1 end
  while true do
    local v
    v, i = parse_val(s, i)
    res[#res + 1] = v
    i = skip_ws(s, i)
    local c = s:sub(i, i)
    if c == "]" then return res, i + 1 end
    if c ~= "," then error("expected ',' or ']' in json array at " .. i) end
    i = skip_ws(s, i + 1)
  end
end

local function parse_obj(s, i)
  i = skip_ws(s, i + 1)
  local res = {}
  if s:sub(i, i) == "}" then return res, i + 1 end
  while true do
    if s:sub(i, i) ~= '"' then error("expected string key at " .. i) end
    local k
    k, i = parse_str(s, i)
    i = skip_ws(s, i)
    if s:sub(i, i) ~= ":" then error("expected ':' at " .. i) end
    local v
    v, i = parse_val(s, skip_ws(s, i + 1))
    res[k] = v
    i = skip_ws(s, i)
    local c = s:sub(i, i)
    if c == "}" then return res, i + 1 end
    if c ~= "," then error("expected ',' or '}' in json object at " .. i) end
    i = skip_ws(s, i + 1)
  end
end

parse_val = function(s, i)
  i = skip_ws(s, i)
  local c = s:sub(i, i)
  if c == '"' then return parse_str(s, i)
  elseif c == "{" then return parse_obj(s, i)
  elseif c == "[" then return parse_arr(s, i)
  elseif s:sub(i, i + 3) == "true" then return true, i + 4
  elseif s:sub(i, i + 4) == "false" then return false, i + 5
  elseif s:sub(i, i + 3) == "null" then return nil, i + 4
  else
    local num_s = s:match("^-?%d+%.?%d*[eE]?[+-]?%d*", i)
    if num_s and #num_s > 0 then
      return tonumber(num_s), i + #num_s
    end
    error("invalid json token at " .. i .. ": " .. s:sub(i, i + 12))
  end
end

function json.decode(s)
  local v, _ = parse_val(s, 1)
  return v
end

-- =============================================================================
-- Pure Lua 5.1 32-bit Bitwise Operations (osrs.Bit)
-- =============================================================================

local Bit = {}

function Bit.band(a, b)
  a = math.floor(a or 0) % 4294967296
  b = math.floor(b or 0) % 4294967296
  local res, bitval = 0, 1
  while a > 0 and b > 0 do
    local ra, rb = a % 2, b % 2
    if ra == 1 and rb == 1 then res = res + bitval end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bitval = bitval * 2
  end
  return res
end

function Bit.bor(a, b)
  a = math.floor(a or 0) % 4294967296
  b = math.floor(b or 0) % 4294967296
  local res, bitval = 0, 1
  while a > 0 or b > 0 do
    local ra, rb = a % 2, b % 2
    if ra == 1 or rb == 1 then res = res + bitval end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bitval = bitval * 2
  end
  return res
end

function Bit.bxor(a, b)
  a = math.floor(a or 0) % 4294967296
  b = math.floor(b or 0) % 4294967296
  local res, bitval = 0, 1
  while a > 0 or b > 0 do
    local ra, rb = a % 2, b % 2
    if ra ~= rb then res = res + bitval end
    a = (a - ra) / 2
    b = (b - rb) / 2
    bitval = bitval * 2
  end
  return res
end

function Bit.btest(a, b)
  return Bit.band(a, b) ~= 0
end

-- =============================================================================
-- Host RPC Bridge & Execution Watchdog (Real Lua 5.1 debug.sethook)
-- =============================================================================

local rpc_seq = 0
local function send_msg(tbl)
  stdout:write(json.encode(tbl) .. "\n")
  stdout:flush()
end

local function host_call(method, params)
  rpc_seq = rpc_seq + 1
  local id = rpc_seq
  send_msg({ kind = "host_call", id = id, method = method, params = params or {} })
  local line = stdin:read("*l")
  if not line then
    error("host closed stdin during host_call " .. tostring(method))
  end
  local resp = json.decode(line)
  if resp.error then
    error("host_call error (" .. tostring(method) .. "): " .. tostring(resp.error))
  end
  return resp.result
end

local WATCHDOG_DEFAULT_MS = 1000
local current_plugin_name = "eval"
local plugin_state = {} -- name -> { subs, disable_cbs, overlays, panels, logs }
local event_subs = {}   -- event_id -> { { handle, plugin, cb } }
local next_sub_handle = 1

local function run_with_watchdog(fn, timeout_ms, ...)
  local budget_ms = timeout_ms or WATCHDOG_DEFAULT_MS
  local budget_sec = budget_ms / 1000.0
  local start_cpu = os.clock()
  local args = { ... }
  local n_args = select("#", ...)

  local function hook()
    if (os.clock() - start_cpu) > budget_sec then
      error(string.format("Max pcall time of %d ms exceeded", budget_ms))
    end
  end

  debug.sethook(hook, "", 4000)
  local ok, res1, res2 = pcall(function()
    return fn(unpack(args, 1, n_args))
  end)
  debug.sethook()
  return ok, res1, res2
end

-- =============================================================================
-- Canonical Constants (Populated from Host Handshake)
-- =============================================================================

local CONSTS = {
  LuaEventType = {},
  GameStateTrigger = {},
  ClientTriggerType = {},
  CollisionFlag = {},
}

local function ensure_plugin_record(name)
  if not plugin_state[name] then
    plugin_state[name] = {
      name = name,
      enabled = true,
      disable_cbs = {},
      overlays = { tiles = {}, lines = {}, paths = {} },
      panels = {},
      logs = {},
      errors = {},
    }
  end
  return plugin_state[name]
end

local function build_plugin_env(plugin_name)
  local rec = ensure_plugin_record(plugin_name)

  local function add_log(msg)
    rec.logs[#rec.logs + 1] = tostring(msg)
    if #rec.logs > 50 then
      table.remove(rec.logs, 1)
    end
  end

  local osrs_api = {
    WATCHDOG_DEFAULT_MS = WATCHDOG_DEFAULT_MS,
    Bit = Bit,
    CollisionFlag = CONSTS.CollisionFlag,
    ClientTriggerType = CONSTS.ClientTriggerType,
  }

  osrs_api.Events = {
    LuaEventType = CONSTS.LuaEventType,
    GameStateTrigger = CONSTS.GameStateTrigger,
    subscribe = function(callback, event_id)
      if type(callback) ~= "function" then
        error("osrs.Events.subscribe requires a function callback")
      end
      if type(event_id) ~= "number" or event_id < 0 or event_id > 62 then
        error("Invalid event: " .. tostring(event_id))
      end
      local bucket = event_subs[event_id]
      if not bucket then
        bucket = {}
        event_subs[event_id] = bucket
      end
      for _, entry in ipairs(bucket) do
        if entry.plugin == plugin_name and entry.cb == callback then
          return entry.handle
        end
      end
      local handle = next_sub_handle
      next_sub_handle = next_sub_handle + 1
      bucket[#bucket + 1] = { handle = handle, plugin = plugin_name, cb = callback }
      return handle
    end,
    unsubscribe = function(handle)
      for _, bucket in pairs(event_subs) do
        for idx, entry in ipairs(bucket) do
          if entry.handle == handle and entry.plugin == plugin_name then
            table.remove(bucket, idx)
            return true
          end
        end
      end
      return false
    end,
  }

  osrs_api.Collision = {
    getBitFlags = function(x, y, plane)
      return host_call("collision.getBitFlags", { x = x, y = y, plane = plane or 0 })
    end,
    lineOfSight = function(x1, y1, x2, y2, plane)
      return host_call("collision.lineOfSight", { x1 = x1, y1 = y1, x2 = x2, y2 = y2, plane = plane or 0 })
    end,
    lineOfWalk = function(x1, y1, x2, y2, plane)
      return host_call("collision.lineOfWalk", { x1 = x1, y1 = y1, x2 = x2, y2 = y2, plane = plane or 0 })
    end,
    isSafespot = function(x, y, plane)
      return host_call("collision.isSafespot", { x = x, y = y, plane = plane or 0 })
    end,
  }

  osrs_api.Persistence = {
    get = function(key, default_val, scope)
      local val = host_call("persistence.get", {
        plugin = plugin_name,
        key = tostring(key),
        scope = scope or "account",
      })
      if val == nil then return default_val end
      return val
    end,
    set = function(key, value, scope)
      return host_call("persistence.set", {
        plugin = plugin_name,
        key = tostring(key),
        value = tostring(value),
        scope = scope or "account",
      })
    end,
    delete = function(key, scope)
      return host_call("persistence.delete", {
        plugin = plugin_name,
        key = tostring(key),
        scope = scope or "account",
      })
    end,
    keys = function(prefix, scope)
      return host_call("persistence.keys", {
        plugin = plugin_name,
        prefix = prefix,
        scope = scope or "account",
      })
    end,
  }

  osrs_api.World = {
    getState = function()
      return host_call("world.getState", {})
    end,
    nearestPoi = function(category, limit)
      return host_call("world.nearestPoi", { category = category, limit = limit or 5 })
    end,
    inspectTile = function(x, y, plane)
      return host_call("world.inspectTile", { x = x, y = y, plane = plane or 0 })
    end,
  }

  osrs_api.Overlay = {
    clear = function()
      rec.overlays = { tiles = {}, lines = {}, paths = {} }
    end,
    drawTile = function(x, y, color, label)
      rec.overlays.tiles[#rec.overlays.tiles + 1] = {
        x = x, y = y, color = color or "#34d399", label = label or "",
      }
    end,
    drawLine = function(x1, y1, x2, y2, color, label)
      rec.overlays.lines[#rec.overlays.lines + 1] = {
        x1 = x1, y1 = y1, x2 = x2, y2 = y2, color = color or "#38bdf8", label = label or "",
      }
    end,
    drawPath = function(points, color, label)
      rec.overlays.paths[#rec.overlays.paths + 1] = {
        points = points or {}, color = color or "#f0b429", label = label or "",
      }
    end,
    setPanel = function(title, lines)
      rec.panels[tostring(title)] = lines or {}
    end,
  }

  osrs_api.Utils = {
    getTime = function()
      return math.floor(os.clock() * 1000)
    end,
    printf = function(fmt, ...)
      local ok, s = pcall(string.format, tostring(fmt), ...)
      add_log(ok and s or tostring(fmt))
    end,
    registerDisableCallback = function(cb)
      if type(cb) == "function" then
        rec.disable_cbs[#rec.disable_cbs + 1] = cb
      end
    end,
  }

  local env = {
    _VERSION = _VERSION,
    assert = assert,
    error = error,
    ipairs = ipairs,
    next = next,
    pairs = pairs,
    pcall = pcall,
    select = select,
    tonumber = tonumber,
    tostring = tostring,
    type = type,
    unpack = unpack,
    xpcall = xpcall,
    math = math,
    string = string,
    table = table,
    print = function(...)
      local parts = {}
      local n = select("#", ...)
      for i = 1, n do
        parts[i] = tostring(select(i, ...))
      end
      add_log(table.concat(parts, "\t"))
    end,
    osrs = osrs_api,
  }
  env._G = env
  return env
end

local function unload_plugin(name)
  local rec = plugin_state[name]
  if rec then
    for _, cb in ipairs(rec.disable_cbs) do
      pcall(run_with_watchdog, cb, 250)
    end
  end
  for _, bucket in pairs(event_subs) do
    for idx = #bucket, 1, -1 do
      if bucket[idx].plugin == name then
        table.remove(bucket, idx)
      end
    end
  end
  plugin_state[name] = nil
end

local function collect_snapshot()
  local out = {}
  for name, rec in pairs(plugin_state) do
    local sub_count = 0
    for _, bucket in pairs(event_subs) do
      for _, entry in ipairs(bucket) do
        if entry.plugin == name then sub_count = sub_count + 1 end
      end
    end
    out[name] = {
      name = name,
      enabled = rec.enabled,
      subscriptions = sub_count,
      overlays = rec.overlays,
      panels = rec.panels,
      logs = rec.logs,
      errors = rec.errors,
    }
  end
  return out
end

-- =============================================================================
-- Main NDJSON Command Loop
-- =============================================================================

send_msg({ kind = "ready", lua_version = _VERSION })

while true do
  local line = stdin:read("*l")
  if not line then break end
  if #line > 0 then
    local ok_dec, req = pcall(json.decode, line)
    if not ok_dec or type(req) ~= "table" then
      send_msg({ kind = "reply", id = 0, ok = false, error = "invalid_json" })
    else
      local cmd = req.cmd
      local id = req.id or 0

      if cmd == "init" then
        CONSTS.LuaEventType = req.lua_events or {}
        CONSTS.GameStateTrigger = req.game_state_triggers or {}
        CONSTS.ClientTriggerType = req.client_triggers or {}
        CONSTS.CollisionFlag = req.collision_flags or {}
        if req.watchdog_ms then WATCHDOG_DEFAULT_MS = tonumber(req.watchdog_ms) or 1000 end
        send_msg({ kind = "reply", id = id, ok = true, lua_version = _VERSION })

      elseif cmd == "load_plugin" then
        local name = tostring(req.name or "unnamed")
        local source = tostring(req.source or "")
        local timeout_ms = tonumber(req.timeout_ms) or WATCHDOG_DEFAULT_MS
        unload_plugin(name)
        local env = build_plugin_env(name)
        local chunk, lerr = loadstring(source, "@" .. name .. "/index.lua")
        if not chunk then
          ensure_plugin_record(name).errors[1] = tostring(lerr)
          send_msg({ kind = "reply", id = id, ok = false, error = tostring(lerr) })
        else
          setfenv(chunk, env)
          current_plugin_name = name
          local ok, res = run_with_watchdog(chunk, timeout_ms)
          if not ok then
            ensure_plugin_record(name).errors[1] = tostring(res)
            send_msg({ kind = "reply", id = id, ok = false, error = tostring(res) })
          else
            send_msg({ kind = "reply", id = id, ok = true, snapshot = collect_snapshot()[name] })
          end
        end

      elseif cmd == "unload_plugin" then
        unload_plugin(tostring(req.name or ""))
        send_msg({ kind = "reply", id = id, ok = true })

      elseif cmd == "emit" then
        local event_id = tonumber(req.event_id)
        local payload = req.payload or {}
        local timeout_ms = tonumber(req.timeout_ms) or WATCHDOG_DEFAULT_MS
        local fired = 0
        local errs = {}
        local bucket = event_subs[event_id]
        if bucket then
          -- Copy list in case a handler unsubscribes itself
          local snapshot_subs = {}
          for i, e in ipairs(bucket) do snapshot_subs[i] = e end
          for _, entry in ipairs(snapshot_subs) do
            current_plugin_name = entry.plugin
            local ok, err = run_with_watchdog(entry.cb, timeout_ms, payload)
            fired = fired + 1
            if not ok then
              local rec = ensure_plugin_record(entry.plugin)
              rec.errors[#rec.errors + 1] = tostring(err)
              if #rec.errors > 20 then table.remove(rec.errors, 1) end
              errs[#errs + 1] = { plugin = entry.plugin, error = tostring(err) }
            end
          end
        end
        send_msg({
          kind = "reply",
          id = id,
          ok = true,
          fired = fired,
          errors = errs,
          plugins = collect_snapshot(),
        })

      elseif cmd == "eval" then
        local code = tostring(req.code or "")
        local name = tostring(req.plugin or "__repl__")
        local ephemeral = (plugin_state[name] == nil)
        local timeout_ms = tonumber(req.timeout_ms) or WATCHDOG_DEFAULT_MS
        local env = build_plugin_env(name)
        -- Support both expression ("return ...") and statement chunks
        local chunk, lerr = loadstring("return " .. code, "@repl")
        if not chunk then
          chunk, lerr = loadstring(code, "@repl")
        end
        if not chunk then
          if ephemeral then unload_plugin(name) end
          send_msg({ kind = "reply", id = id, ok = false, error = tostring(lerr) })
        else
          setfenv(chunk, env)
          current_plugin_name = name
          local ok, res = run_with_watchdog(chunk, timeout_ms)
          local rec_logs = ensure_plugin_record(name).logs
          if ephemeral then unload_plugin(name) end
          if not ok then
            send_msg({ kind = "reply", id = id, ok = false, error = tostring(res) })
          else
            send_msg({
              kind = "reply",
              id = id,
              ok = true,
              result = res,
              result_str = tostring(res),
              logs = rec_logs,
            })
          end
        end

      elseif cmd == "snapshot" then
        send_msg({ kind = "reply", id = id, ok = true, plugins = collect_snapshot() })

      elseif cmd == "shutdown" then
        send_msg({ kind = "reply", id = id, ok = true })
        break

      else
        send_msg({ kind = "reply", id = id, ok = false, error = "unknown_cmd: " .. tostring(cmd) })
      end
    end
  end
end
