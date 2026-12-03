-- Load ~/.config/rex/rex-pr-emoji/config.lua with Rex's own Lua and return
-- the table it builds, which `rex do ... --json` prints for the daemon:
--
--   rex do load_config.lua --args '{"path":"/Users/me/.config/rex/rex-pr-emoji/config.lua"}' --json
--
-- The file runs in an empty environment: it is a table of settings, not a
-- script, so it has nothing to call. A missing file is an empty table.

local path = rex.args and rex.args.path
if type(path) ~= "string" or path == "" then
  error("load_config: no path", 0)
end

local file = io.open(path, "r")
if not file then
  return {}
end
local text = file:read("*a")
file:close()

local chunk, err = load(text, "@" .. path, "t", {})
if not chunk then
  error(err, 0)
end
local table_value = chunk()
if type(table_value) ~= "table" then
  error(path .. " does not return a table", 0)
end
return table_value
