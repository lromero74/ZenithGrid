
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
local by_start = {}
for _, raw in ipairs(redis.call('LRANGE', KEYS[2], 0, -1)) do
    local ok, candle = pcall(cjson.decode, raw)
    if ok and type(candle) == 'table' and type(candle.s) == 'number' then
        by_start[candle.s] = raw
    end
end
for i = 3, #ARGV do
    local candle = cjson.decode(ARGV[i])
    if not stale or not by_start[candle.s] then by_start[candle.s] = ARGV[i] end
end
if stale then by_start[prior.s] = prior_raw else by_start[incoming_latest.s] = ARGV[3] end
local starts = {}
for start, _ in pairs(by_start) do table.insert(starts, start) end
table.sort(starts)
redis.call('DEL', KEYS[2])
for i = math.max(1, #starts - capacity + 1), #starts do
    redis.call('RPUSH', KEYS[2], by_start[starts[i]])
end
redis.call('EXPIRE', KEYS[2], ttl)
if not stale then redis.call('SET', KEYS[1], ARGV[3], 'EX', ttl) end
return #starts
