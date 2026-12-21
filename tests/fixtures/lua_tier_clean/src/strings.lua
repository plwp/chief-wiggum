local example = [[
redis.call('HSET', KEYS[1], 'redis_field', ARGV[1])
]]
return example
