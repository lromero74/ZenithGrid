"""Shared Lua source for the Python and Rust checkpoint history writers."""

# Keep the existing list encoding while deduplicating before capacity trimming.
# Every registered series updates its latest checkpoint and history atomically.
# Steady-state writes are incremental: when the stored list is already a clean
# sorted window, the merged result is a surviving stored prefix plus a new tail,
# so only the dropped head is LTRIMmed, corrected positions are LSET, and new
# closes are RPUSHed -- O(changed) writes instead of a full DEL + RPUSH x
# window on every close. Clean sorted inputs use the linear merge below;
# malformed, duplicate, unordered, stale, or tail-mismatched inputs use the
# exact map-and-sort fallback. Backfills that shift positions still use the
# full rewrite, so merge semantics never change.
_SAVE_HISTORY_LUA = """
local capacity = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local incoming_latest = cjson.decode(ARGV[3])
local prior_raw = redis.call('GET', KEYS[1])
local prior = nil
if prior_raw then
    local ok, decoded = pcall(cjson.decode, prior_raw)
    if ok and type(decoded) == 'table' and type(decoded.s) == 'number' then prior = decoded end
end
local stale = prior and prior.s > incoming_latest.s
local stored = redis.call('LRANGE', KEYS[2], 0, -1)
local by_start = {}
local stored_starts = {}
local positional = true
local stored_sorted_unique = true
for i, raw in ipairs(stored) do
    local ok, candle = pcall(cjson.decode, raw)
    local start = ok and type(candle) == 'table' and candle.s or nil
    if type(start) ~= 'number' then
        positional = false
        stored_sorted_unique = false
    else
        if i > 1 and (type(stored_starts[i - 1]) ~= 'number' or start <= stored_starts[i - 1]) then
            positional = false
            stored_sorted_unique = false
        end
    end
    if type(start) == 'number' then stored_starts[i] = start end
    if type(start) ~= 'number' then stored_starts[i] = false end
end
local starts = {}
local merged_raws = {}
local incoming_starts = {}
local incoming_sorted_unique = not stale
local incoming_tail = nil
for i = 4, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if type(candle.s) ~= 'number' then
        incoming_sorted_unique = false
        incoming_tail = nil
    elseif incoming_tail and candle.s <= incoming_tail then
        incoming_sorted_unique = false
        incoming_tail = candle.s
    else
        incoming_tail = candle.s
    end
    incoming_starts[i - 3] = candle.s
end
local incoming_count = #ARGV - 3
incoming_sorted_unique = incoming_sorted_unique and incoming_count > 0 and incoming_tail == incoming_latest.s

local total = 0
if stored_sorted_unique and incoming_sorted_unique then
    local i, j = 1, 1
    while i <= #stored or j <= incoming_count do
        local start, raw
        if i > #stored then
            start = incoming_starts[j]
            raw = start == incoming_latest.s and ARGV[3] or ARGV[j + 3]
            j = j + 1
        elseif j > incoming_count then
            start, raw = stored_starts[i], stored[i]
            i = i + 1
        elseif stored_starts[i] < incoming_starts[j] then
            start, raw = stored_starts[i], stored[i]
            i = i + 1
        elseif incoming_starts[j] < stored_starts[i] then
            start = incoming_starts[j]
            raw = start == incoming_latest.s and ARGV[3] or ARGV[j + 3]
            j = j + 1
        else
            start = stored_starts[i]
            raw = start == incoming_latest.s and ARGV[3] or ARGV[j + 3]
            i, j = i + 1, j + 1
        end
        total = total + 1
        starts[total] = start
        merged_raws[total] = raw
    end
else
    for i, start in ipairs(stored_starts) do
        if type(start) == 'number' then by_start[start] = stored[i] end
    end
    for i = 3, #ARGV do
        local candle = cjson.decode(ARGV[i])
        if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
    end
    if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
    for start, _ in pairs(by_start) do table.insert(starts, start) end
    table.sort(starts)
    total = #starts
    for i, start in ipairs(starts) do merged_raws[i] = by_start[start] end
end
local first = math.max(1, total - capacity + 1)
local incremental = positional
local trim = 0
if incremental then
    while trim < #stored and stored_starts[trim + 1] < starts[first] do trim = trim + 1 end
    local j = first
    for i = trim + 1, #stored do
        if j > total or stored_starts[i] ~= starts[j] then incremental = false break end
        j = j + 1
    end
    if incremental and (j - first) ~= (#stored - trim) then incremental = false end
end
if incremental then
    local surviving = #stored - trim
    if trim > 0 then redis.call('LTRIM', KEYS[2], trim, -1) end
    for k = 1, surviving do
        local want = merged_raws[first + k - 1]
        if stored[trim + k] ~= want then redis.call('LSET', KEYS[2], k - 1, want) end
    end
    for k = first + surviving, total do redis.call('RPUSH', KEYS[2], merged_raws[k]) end
else
    redis.call('DEL', KEYS[2])
    for i = first, total do redis.call('RPUSH', KEYS[2], merged_raws[i]) end
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return total
"""
