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
--   "4" tail amendment (same start, newer version), "5" catch-up append
--   of N closes (ARGV[7] is the count, then the N payloads oldest-first;
--   new hash, capacity, ttl, expected projected head and second raw payloads
--   follow the close payloads).
--
-- Server work per call is O(1): GET (side key) + LLEN + at most four
-- single-candle LINDEX probes (head, tail, plus the two projected edges for
-- shape 5; shape 3 probes index 1 instead) with one cjson.decode each to
-- read `start`, the incoming decode below (needed for the stale guard), the
-- O(changed) writes, SETs and EXPIREs. No LRANGE
-- of the stored list, no decode of more than one stored candle per probe,
-- no byte loops, no hash recomputation. Anything unverifiable answers -1
-- with zero writes. Accepted shapes return the legacy contract (shapes 1
-- and 3 answer len + 1, shapes 2 and 4 answer len, shape 5 answers
-- len + N trimmed to capacity) and leave exactly the
-- legacy end state for both the list and the checkpoint key.
local shape = ARGV[1]
if shape ~= '1' and shape ~= '2' and shape ~= '3' and shape ~= '4' and shape ~= '5' then
    return -1
end
local prior_hash = ARGV[2]
local len = tonumber(ARGV[3])
local head_start = tonumber(ARGV[4])
local second_start = tonumber(ARGV[5])
local tail_start = tonumber(ARGV[6])
-- Shape 5 (catch-up) carries N payloads: positions 1-6 match the common
-- layout (second is unused), ARGV[7] is the count, then the missed closes
-- plus the incoming (oldest first), then new hash, capacity, ttl, and the
-- canonical raw payloads expected at the projected retained head and second.
local new_count = 1
local first_payload_at, new_hash_at, capacity_at, ttl_at = 7, 8, 9, 10
if shape == '5' then
    new_count = tonumber(ARGV[7])
    if not new_count or new_count % 1 ~= 0 or new_count < 2 then
        return -1
    end
    first_payload_at = 8
    new_hash_at = 7 + new_count + 1
    capacity_at = 7 + new_count + 2
    ttl_at = 7 + new_count + 3
    if #ARGV ~= 7 + new_count + 5 then
        return -1
    end
end
local capacity = tonumber(ARGV[capacity_at])
local ttl = tonumber(ARGV[ttl_at])
local expected_shape5_head, expected_shape5_second
if shape == '5' then
    expected_shape5_head = ARGV[ttl_at + 1]
    expected_shape5_second = ARGV[ttl_at + 2]
    if not expected_shape5_head or not expected_shape5_second then return -1 end
end
if not prior_hash or not ARGV[first_payload_at] or not ARGV[new_hash_at] then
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
-- Probes and guards read the last payload (the incoming); shape 5's
-- missed closes are caller-verified against the descriptor tail.
local last_payload_raw = ARGV[first_payload_at + new_count - 1]
local ok_incoming, incoming = pcall(cjson.decode, last_payload_raw)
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
if shape == '5' then
    -- The retained head can move from an unhashed prefix row during catch-up.
    -- Compare its complete canonical bytes (and the next row) against the
    -- trusted planner snapshot before any Redis mutation, not only the starts.
    local trimmed = math.max(0, len + new_count - capacity)
    local function projected_raw(index)
        if index < len then
            return redis.call('LINDEX', KEYS[2], index)
        end
        local payload_index = index - len
        if payload_index < 0 or payload_index >= new_count then return nil end
        return ARGV[first_payload_at + payload_index]
    end
    if projected_raw(trimmed) ~= expected_shape5_head
        or projected_raw(trimmed + 1) ~= expected_shape5_second then
        return -1
    end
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
    redis.call('RPUSH', KEYS[2], ARGV[first_payload_at])
    total = len + 1
    if total > capacity then
        redis.call('LTRIM', KEYS[2], total - capacity, -1)
        total = capacity
    end
elseif shape == '3' then
    redis.call('RPUSH', KEYS[2], ARGV[first_payload_at])
    redis.call('LTRIM', KEYS[2], 1, -1)
    total = len + 1
elseif shape == '4' then
    redis.call('LSET', KEYS[2], -1, ARGV[first_payload_at])
elseif shape == '5' then
    for i = 0, new_count - 1 do
        redis.call('RPUSH', KEYS[2], ARGV[first_payload_at + i])
    end
    total = len + new_count
    if total > capacity then
        redis.call('LTRIM', KEYS[2], total - capacity, -1)
        total = capacity
    end
else
    -- shape 2 resend: NO-OP success, list untouched.
end
-- 6. Checkpoint + side key + TTLs on every accepted shape, exactly the
-- legacy end state. Shape 5 settles the last payload and its own hash.
redis.call('SET', KEYS[1], last_payload_raw, 'EX', ttl)
redis.call('SET', side_key, ARGV[new_hash_at], 'EX', ttl)
redis.call('EXPIRE', KEYS[2], ttl)
redis.call('EXPIRE', side_key, ttl)
return total
