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

local function save(path, record)
  rex.exec({ "mkdir", "-p", state_dir() })
  local temporary = path .. ".tmp"
  local file, err = io.open(temporary, "w")
  if not file then
    return nil, err
  end
  file:write(rex.json.encode(record))
  file:close()
  local ok, rename_err = os.rename(temporary, path)
  if not ok then
    return nil, rename_err
  end
  return true
end

local function current_label(session_id)
  local view = rex.session.view({ session_id = session_id })
  if type(view) ~= "table" or type(view.label) ~= "string" then
    return nil
  end
  return view.label
end

-- Set one slot and give Rex the label that follows. Returns
-- { label = <the label Rex shows>, changed = <whether Rex was asked> }, or
-- nil and a message.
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
      save(path, record)
      return nil, "label: set_label " .. session_id .. ": " .. tostring(err)
    end
    record.written = current_label(session_id) or wanted
  else
    record.written = shown
  end

  local ok, save_err = save(path, record)
  if not ok then
    return nil, "label: " .. tostring(save_err)
  end
  return { label = record.written, changed = changed }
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
