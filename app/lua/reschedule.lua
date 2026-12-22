-- KEYS[1] is the "schedule:endpoints" sorted set.
-- ARGV[1] is the endpoint ID.
-- ARGV[2] is the lease score expected by this worker.
-- ARGV[3] is the next run time as a Unix timestamp.

local current = redis.call("ZSCORE", KEYS[1], ARGV[1])
if current and tonumber(current) == tonumber(ARGV[2]) then
  redis.call("ZADD", KEYS[1], ARGV[3], ARGV[1])
  return 1
end

return 0
