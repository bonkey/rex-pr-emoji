-- A small JSON codec standing in for rex.json under a host Lua interpreter.
-- Enough for the label files and test scenarios: objects, arrays, strings
-- (with \u escapes and surrogate pairs), numbers, booleans and null.

local json = {}

local escapes = {
  ['"'] = '\\"', ["\\"] = "\\\\", ["\b"] = "\\b", ["\f"] = "\\f",
  ["\n"] = "\\n", ["\r"] = "\\r", ["\t"] = "\\t",
}

local function encode_string(text)
  return '"' .. text:gsub('[%c"\\]', function(c)
    return escapes[c] or string.format("\\u%04x", c:byte())
  end) .. '"'
end

local function is_array(value)
  local count = 0
  for _ in pairs(value) do
    count = count + 1
  end
  return count == #value
end

function json.encode(value)
  local kind = type(value)
  if value == nil then
    return "null"
  elseif kind == "boolean" or kind == "number" then
    return tostring(value)
  elseif kind == "string" then
    return encode_string(value)
  elseif kind == "table" then
    local parts = {}
    if is_array(value) then
      for _, item in ipairs(value) do
        parts[#parts + 1] = json.encode(item)
      end
      return "[" .. table.concat(parts, ",") .. "]"
    end
    local keys = {}
    for key in pairs(value) do
      keys[#keys + 1] = tostring(key)
    end
    table.sort(keys)
    for _, key in ipairs(keys) do
      parts[#parts + 1] = encode_string(key) .. ":" .. json.encode(value[key])
    end
    return "{" .. table.concat(parts, ",") .. "}"
  end
  error("cannot encode a " .. kind)
end

local function utf8_char(code)
  if code < 0x80 then
    return string.char(code)
  elseif code < 0x800 then
    return string.char(0xC0 | (code >> 6), 0x80 | (code & 0x3F))
  elseif code < 0x10000 then
    return string.char(0xE0 | (code >> 12), 0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F))
  end
  return string.char(
    0xF0 | (code >> 18), 0x80 | ((code >> 12) & 0x3F),
    0x80 | ((code >> 6) & 0x3F), 0x80 | (code & 0x3F)
  )
end

function json.decode(text)
  local at = 1

  local function fail(what)
    error(string.format("json: %s at %d", what, at), 0)
  end

  local function skip()
    at = text:find("[^ \t\r\n]", at) or #text + 1
  end

  local value

  local function string_value()
    local out = {}
    at = at + 1
    while true do
      local c = text:sub(at, at)
      if c == "" then
        fail("unterminated string")
      elseif c == '"' then
        at = at + 1
        return table.concat(out)
      elseif c == "\\" then
        local e = text:sub(at + 1, at + 1)
        if e == "u" then
          local code = tonumber(text:sub(at + 2, at + 5), 16)
          at = at + 6
          if code >= 0xD800 and code < 0xDC00 and text:sub(at, at + 1) == "\\u" then
            local low = tonumber(text:sub(at + 2, at + 5), 16)
            code = 0x10000 + ((code - 0xD800) << 10) + (low - 0xDC00)
            at = at + 6
          end
          out[#out + 1] = utf8_char(code)
        else
          local plain = { b = "\b", f = "\f", n = "\n", r = "\r", t = "\t" }
          out[#out + 1] = plain[e] or e
          at = at + 2
        end
      else
        out[#out + 1] = c
        at = at + 1
      end
    end
  end

  function value()
    skip()
    local c = text:sub(at, at)
    if c == "{" then
      local object = {}
      at = at + 1
      skip()
      if text:sub(at, at) == "}" then
        at = at + 1
        return object
      end
      while true do
        skip()
        if text:sub(at, at) ~= '"' then
          fail("expected a key")
        end
        local key = string_value()
        skip()
        if text:sub(at, at) ~= ":" then
          fail("expected ':'")
        end
        at = at + 1
        object[key] = value()
        skip()
        local sep = text:sub(at, at)
        at = at + 1
        if sep == "}" then
          return object
        elseif sep ~= "," then
          fail("expected ',' or '}'")
        end
      end
    elseif c == "[" then
      local array = {}
      at = at + 1
      skip()
      if text:sub(at, at) == "]" then
        at = at + 1
        return array
      end
      while true do
        array[#array + 1] = value()
        skip()
        local sep = text:sub(at, at)
        at = at + 1
        if sep == "]" then
          return array
        elseif sep ~= "," then
          fail("expected ',' or ']'")
        end
      end
    elseif c == '"' then
      return string_value()
    elseif text:sub(at, at + 3) == "true" then
      at = at + 4
      return true
    elseif text:sub(at, at + 4) == "false" then
      at = at + 5
      return false
    elseif text:sub(at, at + 3) == "null" then
      at = at + 4
      return nil
    end
    local number = text:match("^-?%d+%.?%d*[eE]?[-+]?%d*", at)
    if not number or number == "" then
      fail("unexpected input")
    end
    at = at + #number
    return tonumber(number)
  end

  local result = value()
  skip()
  if at <= #text then
    fail("trailing input")
  end
  return result
end

return json
