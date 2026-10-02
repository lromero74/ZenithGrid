-- O(1) single-candle fast path for the candle-checkpoint history merge.
--
-- KEYS[1] checkpoint key, KEYS[2] history list H. The side key is
-- KEYS[2] .. ':h': a plain string holding the caller's FNV-1a hex of the
-- current stored window, written ONLY by the same EVAL that mutates H.
-- Missing or mismatched side key is never an error: it means "prove
-- nothing", and the caller heals that series with one legacy full-send
-- (which rewrites the side key).
--
-- ARGV: shape, prior_hash, len, head_start, second_start, tail_start,
--   candle JSON, new_window_hash, capacity, ttl. The caller passes
--   EXPECTATIONS computed over its own authoritative window, never data to
--   be trusted: shape "1" clean append (len < cap), "2" resend
--   (incoming == tail, list untouched), "3" append at capacity (len == cap),
--   "4" tail amendment (same start, newer version).
--
-- Server work per call is O(1): GET (side key) + LLEN + at most three
-- single-candle LINDEX probes (head, tail, plus index 1 for shape 3) with
-- one cjson.decode each to read `start`, the incoming decode below (needed
-- for the stale guard), the O(changed) writes, SETs and EXPIREs. No LRANGE
-- of the stored list, no decode of more than one stored candle per probe,
-- no byte loops, no hash recomputation. Anything unverifiable answers -1
-- with zero writes. Accepted shapes return the legacy contract (shapes 1
-- and 3 answer len + 1, shapes 2 and 4 answer len) and leave exactly the
-- legacy end state for both the list and the checkpoint key.
local shape = ARGV[1]
if shape ~= '1' and shape ~= '2' and shape ~= '3' and shape ~= '4' then
    return -1
end
local prior_hash = ARGV[2]
local len = tonumber(ARGV[3])
local head_start = tonumber(ARGV[4])
local second_start = tonumber(ARGV[5])
local tail_start = tonumber(ARGV[6])
local capacity = tonumber(ARGV[9])
local ttl = tonumber(ARGV[10])
if not prior_hash or not ARGV[7] or not ARGV[8] then
    return -1
end
if not len or not tail_start or not capacity or not ttl then
    return -1
end
if len % 1 ~= 0 or capacity % 1 ~= 0 or ttl % 1 ~= 0 then
    return -1
end
if len < 0 or capacity < 1 or ttl < 1 or len > capacity then
    return -1
end
if shape == '1' and len >= capacity then
    return -1
end
if shape == '3' and len ~= capacity then
    return -1
end
local ok_incoming, incoming = pcall(cjson.decode, ARGV[7])
if not ok_incoming or type(incoming) ~= 'table' or type(incoming.s) ~= 'number' then
    return -1
end
-- 1. Side-key equality: the stored window is the hashed one, else -1.
local side_key = KEYS[2] .. ':h'
if redis.call('GET', side_key) ~= prior_hash then
    return -1
end
-- 2. Length equality. Empty windows prove nothing (cold seeds heal).
if redis.call('LLEN', KEYS[2]) ~= len then
    return -1
end
if len == 0 then
    return -1
end
-- 3. Head/tail (+second for shape 3) single-candle probes. Every shape
-- proves the head — resends and amendments carry no list change, so a
-- stored head that stopped matching (malformed, externally replaced or
-- trimmed) must decline into a heal instead of NO-OPing over divergent
-- content. Head bytes are never hashed (the suffix convention excludes
-- them), so this structural probe is their only cover.
local function stored_start(index)
    local raw = redis.call('LINDEX', KEYS[2], index)
    if not raw then
        return nil
    end
    local ok, candle = pcall(cjson.decode, raw)
    if not ok or type(candle) ~= 'table' or type(candle.s) ~= 'number' then
        return nil
    end
    return candle.s
end
if not head_start or stored_start(0) ~= head_start then
    return -1
end
if shape == '3' then
    if not second_start or stored_start(1) ~= second_start then
        return -1
    end
end
if stored_start(-1) ~= tail_start then
    return -1
end
if shape == '2' or shape == '4' then
    if incoming.s ~= tail_start then
        return -1
    end
elseif incoming.s <= tail_start then
    return -1
end
-- 4. Stale guard: a newer stored checkpoint wins.
local prior_raw = redis.call('GET', KEYS[1])
if prior_raw then
    local ok_prior, prior = pcall(cjson.decode, prior_raw)
    if ok_prior and type(prior) == 'table' and type(prior.s) == 'number' and prior.s > incoming.s then
        return -1
    end
end
-- 5. Apply by shape id.
local total = len
if shape == '1' then
    redis.call('RPUSH', KEYS[2], ARGV[7])
    total = len + 1
    if total > capacity then
        redis.call('LTRIM', KEYS[2], total - capacity, -1)
        total = capacity
    end
elseif shape == '3' then
    redis.call('RPUSH', KEYS[2], ARGV[7])
    redis.call('LTRIM', KEYS[2], 1, -1)
    total = len + 1
elseif shape == '4' then
    redis.call('LSET', KEYS[2], -1, ARGV[7])
else
    -- shape 2 resend: NO-OP success, list untouched.
end
-- 6. Checkpoint + side key + TTLs on every accepted shape, exactly the
-- legacy end state.
redis.call('SET', KEYS[1], ARGV[7], 'EX', ttl)
redis.call('SET', side_key, ARGV[8], 'EX', ttl)
redis.call('EXPIRE', KEYS[2], ttl)
redis.call('EXPIRE', side_key, ttl)
return total
