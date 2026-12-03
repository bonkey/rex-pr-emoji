-- Run a Rex Lua file under a host Lua interpreter, with the Rex API it calls
-- mocked, and print what happened as JSON:
--
--   lua fixtures/lua/rex_host.lua module|script|plugin <file.lua> <scenario.json>
--
-- The scenario names the session labels Rex shows ("labels"), an error for
-- set_label to answer with ("set_label_error"), the script's arguments
-- ("args"), the clock os.time reads ("now") and, in module mode, the
-- arguments of update ("update"). With "lua51" set, a host Lua 5.2+ takes on
-- the Lua 5.1 that Rex runs: load takes only a reader function, and
-- loadstring and setfenv exist.
--
-- In module mode "updates" instead lists several updates to run interleaved,
-- each in its own coroutine: one runs until it reads a session view or sleeps,
-- then the next takes a turn, round and round until all are done. Their
-- outcomes come back in "results", in the order given.
--
-- `sleep` passed to rex.exec returns at once, so a wait costs no time.
--
-- In plugin mode <file.lua> is the directory the plugin is installed in, the
-- way package.path finds it: the scenario names the module ("module"), the
-- options setup gets ("setup") and the actions to run after it ("run").
-- rex.exec.start runs its argv to the end before it returns, unless the
-- scenario names an error for it to answer with ("start_error").
--
-- The output carries the file's result or error, every set_label call and the
-- labels Rex shows afterwards, and in plugin mode every action registered,
-- every rex.exec.start call and the error each action run raised.

local here = arg[0]:match("^(.*)/[^/]*$") or "."
local json = dofile(here .. "/json.lua")

local mode, path, scenario_path = arg[1], arg[2], arg[3]
local handle = assert(io.open(scenario_path, "r"))
local scenario = json.decode(handle:read("*a"))
handle:close()

-- Lua 5.1 compile functions on a host Lua 5.2+; a host Lua 5.1 or LuaJIT
-- already has them.
if scenario.lua51 and setfenv == nil then
  local host_load = load
  load = function(reader, name)
    if type(reader) ~= "function" then
      error("bad argument #1 to 'load' (function expected, got " .. type(reader) .. ")", 2)
    end
    return host_load(reader, name)
  end
  loadstring = function(text, name)
    return host_load(text, name)
  end
  setfenv = function(chunk, env)
    local index = 1
    while debug.getupvalue(chunk, index) ~= nil do
      if debug.getupvalue(chunk, index) == "_ENV" then
        debug.setupvalue(chunk, index, env)
      end
      index = index + 1
    end
    return chunk
  end
end

local labels = scenario.labels or {}
local calls = {}
local actions = {}
local starts = {}

local function execute(argv)
  local quoted = {}
  for i, word in ipairs(argv) do
    quoted[i] = "'" .. word:gsub("'", "'\\''") .. "'"
  end
  local ok = os.execute(table.concat(quoted, " "))
  return ok == true or ok == 0
end

if scenario.now then
  os.time = function()
    return scenario.now
  end
end

-- Hands the turn to the next interleaved update, if this is one.
local function pause()
  if coroutine.isyieldable() then
    coroutine.yield()
  end
end

rex = {
  args = scenario.args,
  json = { encode = json.encode, decode = json.decode },
  exec = setmetatable({
    start = function(argv, options)
      starts[#starts + 1] = { argv = argv, options = options }
      if scenario.start_error then
        return nil, scenario.start_error
      end
      execute(argv)
      return { pid = 1 }
    end,
  }, {
    __call = function(_, argv)
      if argv[1] == "sleep" then
        pause()
        return { ok = true, stdout = "", stderr = "" }
      end
      return { ok = execute(argv), stdout = "", stderr = "" }
    end,
  }),
  action = function(action)
    actions[#actions + 1] = action
  end,
  session = {
    view = function(options)
      pause()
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

local function registered(name)
  for _, action in ipairs(actions) do
    if action.name == name then
      return action
    end
  end
  error("no action " .. name, 0)
end

-- Runs every update in its own coroutine, a turn each until all are done.
local function interleave(update, updates)
  local runs, results = {}, {}
  for i, arguments in ipairs(updates) do
    runs[i] = coroutine.create(function()
      return update(arguments[1], arguments[2], arguments[3])
    end)
    results[i] = {}
  end
  local running = #runs
  while running > 0 do
    for i, run in ipairs(runs) do
      if coroutine.status(run) == "suspended" then
        local ok, result, err = coroutine.resume(run)
        if not ok then
          result, err = nil, result
        end
        if coroutine.status(run) == "dead" then
          results[i] = { result = result, error = err }
          running = running - 1
        end
      end
    end
  end
  return results
end

local ok, result, err, results
local runs = {}
if mode == "module" and scenario.updates then
  local module = dofile(path)
  results = interleave(module.update, scenario.updates)
  ok = true
elseif mode == "module" then
  local module = dofile(path)
  local update = scenario.update
  ok, result, err = pcall(module.update, update[1], update[2], update[3])
elseif mode == "plugin" then
  package.path = path .. "/?/init.lua;" .. package.path
  ok, result = pcall(function()
    require(scenario.module).setup(scenario.setup)
  end)
  for i, name in ipairs(scenario.run or {}) do
    local ran, run_err = pcall(function()
      registered(name).run({ session_id = "session:source" }, {})
    end)
    runs[i] = ran and "" or tostring(run_err)
  end
else
  ok, result = pcall(dofile, path)
end
if not ok then
  result, err = nil, result
end

local registrations = {}
for i, action in ipairs(actions) do
  registrations[i] = { name = action.name, title = action.title }
end

print(json.encode({
  result = result,
  error = err,
  results = results,
  calls = calls,
  labels = labels,
  actions = registrations,
  starts = starts,
  runs = runs,
}))
