-- XP & Session Tracker — Real Lua 5.1 OSRS Plugin Example
-- Demonstrates `osrs.Persistence` (SQLite PluginData) surviving hot-reloads.

local E = osrs.Events.LuaEventType

local reloads = tonumber(osrs.Persistence.get("reload_count", "0", "account")) or 0
reloads = reloads + 1
osrs.Persistence.set("reload_count", tostring(reloads), "account")
osrs.Utils.printf("XP & Session Tracker started (reload #%d)", reloads)

local start_xp = nil

osrs.Events.subscribe(function(ev)
  local st = osrs.World.getState()
  if not st or not st.player then return end

  local tick = ev.tick or st.tick or 0
  local total_xp = 0
  if st.player.xp then
    for _, v in pairs(st.player.xp) do
      total_xp = total_xp + (tonumber(v) or 0)
    end
  end
  if start_xp == nil then
    start_xp = total_xp
  end

  local peak_xp = tonumber(osrs.Persistence.get("peak_xp", "0", "account")) or 0
  if total_xp > peak_xp then
    peak_xp = total_xp
    osrs.Persistence.set("peak_xp", string.format("%.1f", peak_xp), "account")
  end

  local kills = st.player.kills or 0
  local inv_count = st.player.inventory and #st.player.inventory or 0
  local sec = math.max(0.6, tick * 0.6)
  local gained = math.max(0, total_xp - start_xp)
  local xp_hr = math.floor(gained / sec * 3600)

  osrs.Overlay.setPanel("XP & Persistence (Lua 5.1)", {
    string.format("Tick: %d | Kills: %d | Inv: %d/28", tick, kills, inv_count),
    string.format("Total XP: %.1f (Peak: %.1f)", total_xp, peak_xp),
    string.format("Est Rate: %d XP/hr | Reloads: %d", xp_hr, reloads),
  })
end, E.ON_GAME_TICK)
