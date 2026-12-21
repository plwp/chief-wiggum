--[[
redis.call('HSET', KEYS[1], 'redis_field', ARGV[1])
]]
--[=[
record.dot_field = "example"
]=]
return true
