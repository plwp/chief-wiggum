local record = ...
local a = record.dot_field
local b = record["bracket_field"]
local c = redis.call('HGET', KEYS[1], 'redis_field')
return a, b, c
