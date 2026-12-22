-- KEYS[1] is the "schedule:endpoints" sorted set.
-- ARGV[1] is the current Unix time in seconds.
-- ARGV[2] is the maximum number of endpoints to claim.
-- ARGV[3] is how long the lease lasts, in seconds.

local due = redis.call(
  "ZRANGEBYSCORE",
  KEYS[1],
  "-inf",
  ARGV[1],
  "LIMIT",
  0,
  ARGV[2]
)

local lease_until = tonumber(ARGV[1]) + tonumber(ARGV[3])

for _, endpoint_id in ipairs(due) do
  redis.call("ZADD", KEYS[1], lease_until, endpoint_id)
end

return due
