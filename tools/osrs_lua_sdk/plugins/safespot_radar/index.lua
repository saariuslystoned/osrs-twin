-- Safespot Radar — Real Lua 5.1 OSRS Plugin Example
-- Scans a 5-tile radius around the player using C11 `osrs.Collision.isSafespot`
-- and `osrs.Collision.lineOfSight` to highlight live safespots & NPC LoS rays.

local E = osrs.Events.LuaEventType

osrs.Utils.printf("Safespot Radar loaded (%s)", _VERSION)

osrs.Events.subscribe(function(ev)
  local st = osrs.World.getState()
  if not st or not st.player then return end

  local px = st.player.x
  local py = st.player.y
  local plane = st.player.plane or 0

  osrs.Overlay.clear()

  local safe1 = 0
  local safe2 = 0
  for dx = -4, 4 do
    for dy = -4, 4 do
      local tx = px + dx
      local ty = py + dy
      local sp = osrs.Collision.isSafespot(tx, ty, plane)
      if sp and sp.safe_1x1 then
        safe1 = safe1 + 1
        osrs.Overlay.drawTile(tx, ty, "#34d399", "1x1")
      elseif sp and sp.safe_2x2 then
        safe2 = safe2 + 1
        osrs.Overlay.drawTile(tx, ty, "#38bdf8", "2x2")
      end
    end
  end

  local los_hits = 0
  if st.npcs then
    for _, npc in ipairs(st.npcs) do
      if npc.alive then
        local d = math.max(math.abs(npc.x - px), math.abs(npc.y - py))
        if d <= 10 then
          local clear = osrs.Collision.lineOfSight(px, py, npc.x, npc.y, plane)
          if clear then
            los_hits = los_hits + 1
            osrs.Overlay.drawLine(px, py, npc.x, npc.y, "#f87171", npc.name)
          end
        end
      end
    end
  end

  local flags = osrs.Collision.getBitFlags(px, py, plane)
  osrs.Overlay.setPanel("Safespot Radar (Lua 5.1)", {
    string.format("Pos: (%d, %d, P%d) flags=0x%08X", px, py, plane, flags or 0),
    string.format("Nearby Safespots: %d (1x1) | %d (2x2)", safe1, safe2),
    string.format("Active NPC LoS rays: %d (tick %d)", los_hits, ev.tick or st.tick or 0),
  })
end, E.ON_GAME_TICK)
