-- Run a Rex Lua file under a host Lua interpreter, with the Rex API it calls
-- mocked, and print what happened as JSON:
--
--   lua fixtures/lua/rex_host.lua module|script <file.lua> <scenario.json>
--
-- The scenario names the session labels Rex shows ("labels"), an error for
-- set_label to answer with ("set_label_error"), the script's arguments
-- ("args") and, in module mode, the arguments of update ("update").
-- The output carries the file's result or error, every set_label call and the
-- labels Rex shows afterwards.

local here = arg[0]:match("^(.*)/[^/]*$") or "."
local json = dofile(here .. "/json.lua")

local mode, path, scenario_path = arg[1], arg[2], arg[3]
local handle = assert(io.open(scenario_path, "r"))
local scenario = json.decode(handle:read("*a"))
handle:close()

local labels = scenario.labels or {}
local calls = {}

rex = {
  args = scenario.args,
  json = { encode = json.encode, decode = json.decode },
  exec = function(argv)
    local quoted = {}
    for i, word in ipairs(argv) do
      quoted[i] = "'" .. word:gsub("'", "'\\''") .. "'"
    end
    local ok = os.execute(table.concat(quoted, " "))
    return { ok = ok == true or ok == 0, stdout = "", stderr = "" }
  end,
  session = {
    view = function(options)
      local label = labels[options.session_id]
      if label == nil then
        return nil, "session not found"
      end
      return { session_id = options.session_id, label = label }
    end,
    set_label = function(options)
      calls[#calls + 1] = { session_id = options.session_id, label = options.label }
      if scenario.set_label_error then
        return nil, scenario.set_label_error
      end
      labels[options.session_id] = options.label
      return {}
    end,
  },
}

local ok, result, err
if mode == "module" then
  local module = dofile(path)
  local update = scenario.update
  ok, result, err = pcall(module.update, update[1], update[2], update[3])
else
  ok, result = pcall(dofile, path)
end
if not ok then
  result, err = nil, result
end

print(json.encode({
  result = result,
  error = err,
  calls = calls,
  labels = labels,
}))
