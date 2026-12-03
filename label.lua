-- The shared Rex session label: a base name with glyph slots in front of it.
--
-- Several writers share one session label: the stack icon, the pull request
-- state and the generated title. Each owns one slot, and this file is the only
-- thing that turns the slots into the label Rex shows, so copy it byte-for-byte
-- into every repository that writes a slot.
--
--   rex do label.lua session=<session id> slot=pr value=<glyph>
--   rex do label.lua --args '{"session":"<session id>","slot":"pr","value":""}'
--
-- or, from Lua, local label = dofile("label.lua"); label.update(id, slot, value).
--
-- Each session keeps one file, ~/.local/state/rex/labels/<session id>.json:
--
--   base      the name the glyphs stand in front of
--   stack     the stack icon glyph
--   pr        the pull request glyph
--   written   the label this file last gave Rex
--   renamed   true once somebody renamed the session by hand
--   purpose   kept as found; another writer owns it
--
-- The label is the nonempty glyphs, stack then pr, adjoined, then one space
-- and the base; with no glyph it is the base alone. A label that no longer
-- reads what this file last wrote was renamed by hand: the old glyphs are
-- stripped from its front, what remains becomes the base, and from then on
-- the base is the person's, not a writer's.
--
-- Every write to a session's file holds the session lock, the directory
-- <session id>.json.lock beside it, from before it reads the file and the
-- label until its new file is in place. A writer takes the lock with mkdir
-- (no -p), which fails while another holds it; then writes "<epoch seconds>
-- <token>" to owner inside it, the token unique to this writer. It stages its
-- new file under a name unique to it, renames it over the old one, and
-- releases by removing owner and then the directory. A writer that finds the
-- lock held retries for about two seconds; a lock whose owner is more than 30
-- seconds old, or still names none at the end of the wait, was left by a
-- writer that died and is broken. A writer of any field of the file, such as
-- purpose, takes the same lock. A label Rex refuses leaves the file as it was.

local M = {}

M.GLYPH_SLOTS = { "stack", "pr" }
local SLOTS = { base = true, stack = true, pr = true }

local function state_dir()
  local root = os.getenv("XDG_STATE_HOME")
  if not root or root == "" then
    root = (os.getenv("HOME") or "") .. "/.local/state"
  end
  return root .. "/rex/labels"
end

local function path_for(session_id)
  return state_dir() .. "/" .. session_id .. ".json"
end

-- The glyphs in slot order, adjoined. Empty when no slot holds one.
function M.prefix(record)
  local glyphs = {}
  for _, slot in ipairs(M.GLYPH_SLOTS) do
    local glyph = record[slot]
    if type(glyph) == "string" and glyph ~= "" then
      glyphs[#glyphs + 1] = glyph
    end
  end
  return table.concat(glyphs)
end

function M.compose(record)
  local prefix = M.prefix(record)
  local base = record.base or ""
  if prefix == "" then
    return base
  end
  if base == "" then
    return prefix
  end
  return prefix .. " " .. base
end

-- What remains of a label once the glyphs it was written with are gone. Only
-- a leading prefix followed by its space counts, so a name that merely
-- contains the glyphs keeps them.
local function strip_prefix(label, prefix)
  if prefix == "" then
    return label
  end
  local lead = prefix .. " "
  if label:sub(1, #lead) == lead then
    return label:sub(#lead + 1)
  end
  if label == prefix then
    return ""
  end
  return label
end

local function load(path)
  local file = io.open(path, "r")
  if not file then
    return {}
  end
  local text = file:read("*a")
  file:close()
  local ok, record = pcall(rex.json.decode, text)
  if not ok or type(record) ~= "table" then
    return nil, "unreadable " .. path
  end
  return record
end

-- A name no other writer picks: it stages this writer's save and marks the
-- lock as this writer's.
local function writer_token()
  return string.format("%d-%d-%d", os.time(), math.floor(os.clock() * 1000000),
    math.random(1, 1000000000))
end

local function save(path, record, token)
  local temporary = path .. "." .. token .. ".tmp"
  local file, err = io.open(temporary, "w")
  if not file then
    return nil, err
  end
  file:write(rex.json.encode(record))
  file:close()
  local ok, rename_err = os.rename(temporary, path)
  if not ok then
    os.remove(temporary)
    return nil, rename_err
  end
  return true
end

-- The session lock: a directory <session id>.json.lock beside the record,
-- made with mkdir, which fails when it exists, so one writer at a time holds
-- it. The holder writes "<os.time()> <token>" to owner inside it straight
-- after, and removes owner and then the directory when it is done.
local LOCK_TRIES = 20
local LOCK_PAUSE = "0.1"
local LOCK_STALE_SECONDS = 30

local function read_owner(lock)
  local file = io.open(lock .. "/owner", "r")
  if not file then
    return nil
  end
  local owner = file:read("*a")
  file:close()
  return owner
end

local function made(argv)
  local result = rex.exec(argv)
  return type(result) == "table" and result.ok == true
end

local function owner_is_stale(owner, waited_out)
  if owner == nil then
    return waited_out
  end
  local since = tonumber(owner:match("^(%d+) "))
  return since == nil or os.time() - since > LOCK_STALE_SECONDS
end

-- Breaks the lock only while it still carries the owner judged stale.
local function break_lock(lock, owner)
  if read_owner(lock) ~= owner then
    return
  end
  os.remove(lock .. "/owner")
  os.remove(lock)
end

local function take(lock, token)
  if not made({ "mkdir", lock }) then
    return false
  end
  local file = io.open(lock .. "/owner", "w")
  if file then
    file:write(os.time() .. " " .. token)
    file:close()
  end
  return true
end

-- Waits a bounded while for the lock. A lock whose owner is older than
-- LOCK_STALE_SECONDS, or that still names no owner once the wait is over,
-- was left by a writer that died, and is broken.
local function acquire(lock, token)
  for try = 1, LOCK_TRIES do
    if take(lock, token) then
      return true
    end
    local owner = read_owner(lock)
    if owner_is_stale(owner, try == LOCK_TRIES) then
      break_lock(lock, owner)
      if take(lock, token) then
        return true
      end
    end
    if try < LOCK_TRIES then
      rex.exec({ "sleep", LOCK_PAUSE })
    end
  end
  return false
end

local function release(lock, token)
  local owner = read_owner(lock)
  if owner ~= nil and owner:match(" (.*)$") ~= token then
    return
  end
  os.remove(lock .. "/owner")
  os.remove(lock)
end

local function current_label(session_id)
  local view = rex.session.view({ session_id = session_id })
  if type(view) ~= "table" or type(view.label) ~= "string" then
    return nil
  end
  return view.label
end

-- The update itself, run with the session lock held.
local function update_locked(session_id, slot, value, path, token)
  local record, load_err = load(path)
  if not record then
    return nil, "label: " .. load_err
  end
  local shown = current_label(session_id)
  if not shown then
    return nil, "label: no session " .. session_id
  end

  if record.base == nil then
    record.base = shown
  elseif type(record.written) == "string" and shown ~= record.written then
    record.base = strip_prefix(shown, M.prefix(record))
    record.renamed = true
  end

  if slot == "base" then
    if not record.renamed then
      record.base = value or ""
    end
  elseif value == nil or value == "" then
    record[slot] = nil
  else
    record[slot] = value
  end

  local wanted = M.compose(record)
  local changed = wanted ~= shown
  if changed then
    local _, err = rex.session.set_label({ session_id = session_id, label = wanted })
    if err then
      return nil, "label: set_label " .. session_id .. ": " .. tostring(err)
    end
    record.written = current_label(session_id) or wanted
  else
    record.written = shown
  end

  local ok, save_err = save(path, record, token)
  if not ok then
    return nil, "label: " .. tostring(save_err)
  end
  return { label = record.written, changed = changed }
end

-- Set one slot and give Rex the label that follows. Returns
-- { label = <the label Rex shows>, changed = <whether Rex was asked> }, or
-- nil and a message. A label Rex refuses leaves the file as it was.
function M.update(session_id, slot, value)
  if type(session_id) ~= "string" or session_id == "" or session_id:find("/", 1, true)
    or session_id:sub(1, 1) == "." then
    return nil, "label: no usable session id"
  end
  if not SLOTS[slot] then
    return nil, "label: unknown slot " .. tostring(slot)
  end
  if value ~= nil and type(value) ~= "string" then
    value = tostring(value)
  end

  local path = path_for(session_id)
  local lock = path .. ".lock"
  local token = writer_token()
  rex.exec({ "mkdir", "-p", state_dir() })
  if not acquire(lock, token) then
    return nil, "label: " .. session_id .. " is locked by another writer"
  end
  local ran, result, err = pcall(update_locked, session_id, slot, value, path, token)
  release(lock, token)
  if not ran then
    error(result, 0)
  end
  return result, err
end

-- Run as a script, `rex do label.lua` hands the arguments over in rex.args.
local args = rex and rex.args
if type(args) == "table" and args.session ~= nil and args.slot ~= nil then
  local result, err = M.update(args.session, args.slot, args.value)
  if not result then
    error(err, 0)
  end
  return result
end

return M
