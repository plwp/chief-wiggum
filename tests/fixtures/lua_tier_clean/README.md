# Lua generic-tier rejection probe (chief-wiggum#413)

This synthetic corpus is clean by construction: `write/writer.lua` is the
only writer of each of three controlled fields. The other Lua files contain
only reads, long comments or long strings. `observer.go` has no writes and
keeps the current-tier scan nonempty, so the independent zero-source-files
error does not obscure the blind-field result.

The syntax follows the [Lua reference manual](https://www.lua.org/manual/5.4/manual.html#3.1)
(long comments/strings) and its [table indexing rules](https://www.lua.org/manual/5.4/manual.html#2.1).
No application or customer source was used. These files are static scanner
inputs; this probe does not execute Lua or Redis.

Run from the repository root with the project's Python interpreter:

```sh
python3 - <<'PY'
import json
import os
import sys
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, 'scripts')
import check_single_writer as sw
from emitters import generic

os.environ['CW_FINDINGS_NO_CACHE'] = '1'
corpus = Path('tests/fixtures/lua_tier_clean')
unsupported = sw.emitters.unsupported_extensions()
for candidate in (False, True):
    extra = {'.lua'} if candidate else set()
    with (
        patch.object(sw, 'SOURCE_EXTS', sw.SOURCE_EXTS | extra),
        patch.object(generic, 'extensions', generic.extensions + tuple(extra)),
        patch.object(sw.emitters, 'unsupported_extensions', return_value=unsupported - extra),
    ):
        report = sw.check(corpus / 'epic', corpus / 'src')
        print(json.dumps({
            'tier': 'generic candidate' if candidate else 'unsupported',
            'scanner_version': sw._scanner_version(),
            'measured': report.measured,
            'counts': report.counts,
            'outcome': report.outcome,
            'writers': report.writers,
            'blind': report.blind,
        }, indent=2))
PY
```

The candidate changes the same dispatch sets a config promotion would change,
in memory only. It scans through the real gate and emitter registry, with
caching disabled; it neither edits the matrix nor changes production logic.

Observed with scanner version
`e71620515ec991c55ef13b05cdd751bfd826d855a9066ca42a5f28d5ef265310`:

| Mode | Scanned files | Writers | Violations | Blind fields | Outcome |
|---|---|---|---|---|---|
| Current unsupported tier | 1 | 0 | 0 | 3 | blind |
| Generic candidate | 5 | 6 | 4 | 1 | findings |

The candidate finds the two real Redis/dot writers in `write/writer.lua`, but
misses `bracket_field` at line 3. Its four false violations are:

| File | Line | Field | Actual meaning |
|---|---|---|---|
| comments.lua | 2 | redis_field | Inside a long comment |
| comments.lua | 5 | dot_field | Inside a long comment with an equals delimiter |
| strings.lua | 2 | redis_field | Inside a long string |
| reads.lua | 4 | redis_field | Redis HGET read |

This counterexample rejects a blanket generic-tier promotion. It establishes
no false-positive rate for real applications and does not replace the shipped
corpus and re-derived validation required for a future promotion.
