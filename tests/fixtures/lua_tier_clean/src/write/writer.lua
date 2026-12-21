local record = {}
record.dot_field = ARGV[1]
record["bracket_field"] = ARGV[1]
redis.call('HSET', KEYS[1], 'redis_field', ARGV[1])
return record
