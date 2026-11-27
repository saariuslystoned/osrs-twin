-- POI Compass — Real Lua 5.1 OSRS Plugin Example
-- Queries nearest Bank & Altar from the OpenRS2 Atlas and renders live HUD overlays.

local E = osrs.Events.LuaEventType

osrs.Utils.printf("POI Compass ready")

osrs.Events.subscribe(function(ev)
  local st = osrs.World.getState()
  if not st or not st.player then return end

  local px = st.player.x
  local py = st.player.y
  osrs.Overlay.clear()

  local banks = osrs.World.nearestPoi("bank", 1) or {}
  local altars = osrs.World.nearestPoi("altar", 1) or {}
  local lines = {}

  if banks[1] then
    local b = banks[1]
    osrs.Overlay.drawTile(b.x, b.y, "#f0b429", "Bank")
    osrs.Overlay.drawLine(px, py, b.x, b.y, "#f0b429", b.name)
    lines[#lines + 1] = string.format("Bank: %s (%d,%d) %dt", b.name, b.x, b.y, b.chebyshev_tiles or 0)
  else
    lines[#lines + 1] = "Bank: none indexed on plane"
  end

  if altars[1] then
    local a = altars[1]
    osrs.Overlay.drawTile(a.x, a.y, "#c084fc", "Altar")
    osrs.Overlay.drawLine(px, py, a.x, a.y, "#c084fc", a.name)
    lines[#lines + 1] = string.format("Altar: %s (%d,%d) %dt", a.name, a.x, a.y, a.chebyshev_tiles or 0)
  else
    lines[#lines + 1] = "Altar: none indexed on plane"
  end

  osrs.Overlay.setPanel("POI Compass (Lua 5.1)", lines)
end, E.ON_GAME_TICK)
