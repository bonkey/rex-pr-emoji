-- rex-pr-emoji for Rex's init.lua:
--
--   package.path = os.getenv("HOME") .. "/.config/rex/plugins/?/init.lua;" .. package.path
--   require("rex-pr-emoji").setup({})
--
-- setup writes its explicit options where the daemon reads them over
-- config.lua, and registers two palette actions that order the sessions:
--
--   rex-pr-emoji.sort        by the pull request state the daemon last recorded, then name
--   rex-pr-emoji.sort-name   by name
--
-- Each action starts `daemon.py --sort` or `--sort-name` detached and returns
-- at once, so a sort with many moves never runs into Rex's action budget.

local M = {}

local here = debug.getinfo(1, "S").source:sub(2):match("^(.*)/[^/]+$") or "."

-- The options config.lua takes; setup accepts the same and nothing else.
local OPTIONS = {
  refreshIntervalSeconds = true,
  unstable = true,
  icons = true,
  signoffCommand = true,
  signoffTimeoutSeconds = true,
}

local function state_dir()
  local root = os.getenv("XDG_STATE_HOME")
  if not root or root == "" then
    root = (os.getenv("HOME") or "") .. "/.local/state"
  end
  return root .. "/rex/rex-pr-emoji"
end

-- Replace setup-options.json whole, through a rename, so the daemon never
-- reads half a file. An empty table writes an empty object, which clears the
-- overrides an earlier setup left and lets config.lua and the defaults decide.
local function save_options(opts)
  local chosen, any = {}, false
  for key, value in pairs(opts) do
    if not OPTIONS[key] then
      error("rex-pr-emoji: unknown setup option " .. tostring(key), 3)
    end
    chosen[key], any = value, true
  end
  local dir = state_dir()
  rex.exec({ "mkdir", "-p", dir })
  local path = dir .. "/setup-options.json"
  local temporary = path .. ".tmp"
  local file, err = io.open(temporary, "w")
  if not file then
    error("rex-pr-emoji: " .. tostring(err), 0)
  end
  file:write(any and rex.json.encode(chosen) or "{}")
  file:close()
  local ok, rename_err = os.rename(temporary, path)
  if not ok then
    error("rex-pr-emoji: " .. tostring(rename_err), 0)
  end
end

local function sort_action(name, title, mode)
  rex.action({
    name = name,
    title = title,
    run = function()
      local handle, err = rex.exec.start(
        { "python3", here .. "/daemon.py", mode },
        { detach = true, stdout = false, stderr = false }
      )
      if not handle then
        error("rex-pr-emoji: could not start the sort: " .. tostring(err), 0)
      end
    end,
  })
end

function M.setup(opts)
  save_options(opts or {})
  sort_action("rex-pr-emoji.sort", "Sort sessions by pull request state", "--sort")
  sort_action("rex-pr-emoji.sort-name", "Sort sessions by name", "--sort-name")
end

return M
