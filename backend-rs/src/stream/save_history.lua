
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
for i, raw in ipairs(stored) do
    local ok, candle = pcall(cjson.decode, raw)
    local start = ok and type(candle) == 'table' and candle.s or nil
    if type(start) ~= 'number' or by_start[start] ~= nil then
        positional = false
    elseif positional and i > 1 and start <= stored_starts[i - 1] then
        positional = false
    end
    if type(start) == 'number' then by_start[start] = raw end
    stored_starts[i] = type(start) == 'number' and start or false
end
for i = 3, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
end
if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
local starts = {}
for start, _ in pairs(by_start) do table.insert(starts, start) end
table.sort(starts)
local total = #starts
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
        local want = by_start[starts[first + k - 1]]
        if stored[trim + k] ~= want then redis.call('LSET', KEYS[2], k - 1, want) end
    end
    for k = first + surviving, total do redis.call('RPUSH', KEYS[2], by_start[starts[k]]) end
else
    redis.call('DEL', KEYS[2])
    for i = first, total do redis.call('RPUSH', KEYS[2], by_start[starts[i]]) end
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return total
