-- Installed only into the private lab. No evaluation or world mutation.
commands.add_command("ydev-probe", "YDev RCON smoke test", function(event)
  if event.player_index then return end
  local req = helpers.json_to_table(event.parameter or "")
  if not req or req.op ~= "status" or type(req.token) ~= "string" then return end
  local active = {}
  for name, version in pairs(script.active_mods) do active[name] = version end
  rcon.print(helpers.table_to_json{
    token=req.token, tick=game.tick, ok=true,
    result={mods=active, surface=game.surfaces[1].name}
  })
end)
