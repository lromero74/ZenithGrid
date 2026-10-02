-- Single-candle fast path for the candle-checkpoint history merge.
--
-- KEYS[1] checkpoint key, KEYS[2] history list.
-- ARGV: capacity, ttl, latest payload, interval seconds, history length,
--   full-window hash, prefix hash (all but the latest). The hashes are the
--   dual length-framed FNV-1a the Rust caller computes over its own window.
--
-- Applies the merge with O(changed) writes when the stored window provably
-- matches the caller's: shape 1 (stored is the window minus the latest, plus
-- the cold single-candle seed), shape 2 (stored equals the window: resend),
-- shape 4 (stored equals the window but for the tail bytes: amendment),
-- shape 3 (stored is the window minus the latest plus one trimmed head:
-- steady-state append at capacity). Anything else -- stale checkpoint,
-- older-than-tail, gap, duplicate, out-of-order or malformed entries, middle
-- mutations, capacity edges -- answers -1 with NO writes, and the caller
-- heals that series with one legacy full-send, so the end state always
-- matches save_history.lua exactly. Accepted applies return the same total
-- the full-send would return.
local capacity = tonumber(ARGV[1])
local ttl = tonumber(ARGV[2])
local interval = tonumber(ARGV[4])
local hlen = tonumber(ARGV[5])
local hfull = ARGV[6]
local hprefix = ARGV[7]
if not capacity or not ttl or not interval or not hlen then
    return -1
end
if capacity % 1 ~= 0 or ttl % 1 ~= 0 or interval % 1 ~= 0 or hlen % 1 ~= 0 then
    return -1
end
if capacity < 1 or ttl < 1 or interval < 1 or hlen < 1 then
    return -1
end
if not hfull or not hprefix then
    return -1
end
local ok_latest, incoming = pcall(cjson.decode, ARGV[3])
if not ok_latest or type(incoming) ~= 'table' or type(incoming.s) ~= 'number' then
    return -1
end
local prior_raw = redis.call('GET', KEYS[1])
if prior_raw then
    local ok_prior, prior = pcall(cjson.decode, prior_raw)
    if ok_prior and type(prior) == 'table' and type(prior.s) == 'number' and prior.s > incoming.s then
        return -1
    end
end
local stored = redis.call('LRANGE', KEYS[2], 0, -1)
local n = #stored
if n > capacity then
    return -1
end
local function fnv_feed(h, chunk)
    for i = 1, #chunk do
        h = bit.bxor(h, string.byte(chunk, i))
        local lo = bit.band(h, 0xFFFF)
        local hi = bit.rshift(h, 16)
        local m = lo * 0x0193
        local m12 = hi * 0x0193 + lo * 0x0100
        h = m + bit.lshift(bit.band(m12, 0xFFFF), 16)
        h = bit.band(h, 0xFFFFFFFF)
    end
    return h
end
local full1 = 0x811C9DC5
local full2 = 0x1F2BE47C
local suf1 = 0x811C9DC5
local suf2 = 0x1F2BE47C
local pre1 = 0x811C9DC5
local pre2 = 0x1F2BE47C
local prev = nil
for i = 1, n do
    local raw = stored[i]
    local frame = #raw .. ':' .. raw
    full1 = fnv_feed(full1, frame)
    full2 = fnv_feed(full2, frame)
    if i > 1 then
        suf1 = fnv_feed(suf1, frame)
        suf2 = fnv_feed(suf2, frame)
    end
    if i < n then
        pre1 = fnv_feed(pre1, frame)
        pre2 = fnv_feed(pre2, frame)
    end
    local ok_candle, candle = pcall(cjson.decode, raw)
    local start = ok_candle and type(candle) == 'table' and candle.s or nil
    if type(start) ~= 'number' then
        return -1
    end
    if prev ~= nil and start <= prev then
        return -1
    end
    prev = start
end
local function u32(h)
    if h < 0 then
        return h + 4294967296
    end
    return h
end
local full_hash = string.format('%08x%08x', u32(full1), u32(full2))
local suf_hash = string.format('%08x%08x', u32(suf1), u32(suf2))
local pre_hash = string.format('%08x%08x', u32(pre1), u32(pre2))
local shape = 0
if n == hlen - 1 and full_hash == hprefix then
    shape = 1
elseif n == hlen and full_hash == hfull then
    shape = 2
elseif n == hlen and pre_hash == hprefix and prev == incoming.s then
    shape = 4
elseif n == hlen and suf_hash == hprefix then
    shape = 3
else
    return -1
end
if shape == 1 and n == 0 then
    redis.call('RPUSH', KEYS[2], ARGV[3])
    redis.call('EXPIRE', KEYS[2], ttl)
    redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl)
    return 1
end
if incoming.s ~= prev and incoming.s ~= prev + interval then
    return -1
end
if incoming.s == prev then
    if stored[n] ~= ARGV[3] then
        redis.call('LSET', KEYS[2], -1, ARGV[3])
    end
    redis.call('EXPIRE', KEYS[2], ttl)
    redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl)
    return n
end
redis.call('RPUSH', KEYS[2], ARGV[3])
local over = n + 1 - capacity
if over > 0 then
    redis.call('LTRIM', KEYS[2], over, -1)
end
redis.call('EXPIRE', KEYS[2], ttl)
redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl)
return n + 1
