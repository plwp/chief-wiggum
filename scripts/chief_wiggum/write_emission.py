"""Field-agnostic write-site emission (#162): the per-file regex family that
finds candidate write-shaped tokens in one file's text, with NO knowledge of
any invariant or controlled field.

The regex tier originally lived inline in ``check_single_writer.py``
(the emission half of the emission/claim split from #160) — moved here so it
can sit BEHIND the ``scripts/emitters/`` per-language interface (one seam,
reused by the Go/Python/TypeScript/generic emitter modules) instead of being
private to a single checker. ``check_single_writer.py`` re-exports every name
below, so existing imports (``check_single_writer.emit_write_sites``,
``check_single_writer.KIND_ASSIGN``, ...) keep working. Python now uses AST
write contexts and retains receiver/container paths (#452); other languages
keep the regex tier (see ``docs/single-writer.md`` for coverage limits).
"""

from __future__ import annotations

import ast
import re
from dataclasses import dataclass
from pathlib import Path


# A file is test infrastructure (not a sanctioned/unsanctioned production writer)
# — same heuristic as check_traceability.py. Test writes of a controlled field
# are fixtures, not a competing production write path, so they don't violate.
def _is_test_path(rel: str) -> bool:
    low = rel.lower()
    return "test" in low or "spec" in low or any(p == "e2e" for p in Path(low).parts)


# Generic (field-agnostic) write-site detectors. Each captures a candidate
# identifier token; whether that token belongs to any particular invariant's
# controlled field is a QUERY-TIME decision (match_writers, in
# check_single_writer.py), not baked into the regex. Kind indices (0-3) mirror
# the four write shapes documented in check_single_writer's module docstring
# and drive `persistence_only` filtering in match_writers.
KIND_ASSIGN, KIND_STRUCT, KIND_QUOTED, KIND_SQL, KIND_SCRIPT = range(5)
# KIND_SCRIPT (chief-wiggum#377): a field written from inside an embedded
# script rather than by host-language code — a Redis Lua `redis.call('HSET',
# ..., 'field', ...)`, and by the same shape a stored procedure. Kept as its
# own kind rather than folded into KIND_QUOTED so a report can say HOW a
# field is written, which is what makes the blind case nameable.

# The token classes are wider than `\w+` on purpose: the pre-split scanner
# built its regexes from `re.escape(leaf_token)`, so a controlled field whose
# leaf contains a hyphen (e.g. a Mongo key `plan-tier`) DID match. Emission
# must cover at least that same token surface or a full scan could silently
# miss an unsanctioned writer of such a field; over-wide captures are harmless
# (a token that matches no invariant's field is dropped at claim time).
# 0. Assignment: `something.Plan =` / `.stripe_plan =` (not ==; `:=` — Go's
#    declare+assign — IS a write, so it's allowed).
ASSIGN_RE = re.compile(r"\.([\w-]+)\s*:?=[^=]")
# 1. Struct-literal / map set: `Plan: value` or `"plan": value` or `Key: "plan"`.
#    `:(?!=)` so Go's short-var-decl `plan := expr` is NOT read as a field set
#    (the captured token would be the local var name, and `:` the `:` of `:=`).
STRUCT_RE = re.compile(r"""(^|[\s,{(])['"]?([\w.-]+)['"]?\s*:(?!=)\s*""")
# 2. bson/Mongo update key referenced literally in a set expression. `.` is in
#    the class so a dotted key (`"provider.plan"`) is captured whole — leaf
#    tokens never contain dots, so it can't claim-match a leaf field, exactly
#    like the old quote-delimited exact-token match behaved.
QUOTED_RE = re.compile(r"""['"]([\w.-]+)['"]""")
# 3. SQL UPDATE ... SET <field> = ...  (multiple fields may be set on one line).
SQL_SET_KEYWORD_RE = re.compile(r"\bSET\b", re.IGNORECASE)
SQL_FIELD_RE = re.compile(r"\b([\w-]+)\s*=")

# A bson $set / Mongo update / SQL UPDATE context marker — a bare `"plan":` in a
# non-mutating context (e.g. a JSON response DTO field) shouldn't count. We only
# treat KIND_QUOTED (quoted-literal) as a write when the surrounding lines look
# like a mutation. KIND_ASSIGN and KIND_STRUCT are writes on their own.
MUTATION_CONTEXT_RE = re.compile(
    r"\$set|UpdateOne|UpdateMany|UpdateByID|FindOneAndUpdate|bson\.[ME]|SET\b|UPDATE\b"
    r"|redis\.(?:call|pcall)|\bH(?:SET|MSET|SETNX|INCRBY)\b|\bZADD\b|\bSADD\b",
    re.IGNORECASE,
)

# A bson/Mongo QUERY operator on the same line means the `"field":` there is a FILTER
# clause (which document to match), not a `$set` value (what to write). e.g.
# `bson.M{"plan": bson.M{"$exists": false}}` selects rows, it doesn't write plan. Skip it.
# Redis commands that WRITE. Read commands (HGET/GET/HGETALL) are deliberately
# absent: a script that reads a field is not a writer of it, and counting reads
# would turn the single-writer gate into noise.
REDIS_WRITE_COMMANDS = (
    "SET", "SETNX", "SETEX", "PSETEX", "GETSET", "MSET", "MSETNX",
    "HSET", "HSETNX", "HMSET", "HDEL", "HINCRBY", "HINCRBYFLOAT",
    "ZADD", "ZINCRBY", "SADD", "SREM", "LPUSH", "RPUSH", "LSET",
    "INCRBY", "INCRBYFLOAT", "APPEND", "SETRANGE",
)
_REDIS_CMD_ALTERNATION = "|".join(REDIS_WRITE_COMMANDS)

# `redis.call('HSET', KEYS[1], 'field', ARGV[1])` — the inline-Lua form found in
# Go/Python/TS string literals, which is how the reported service writes its
# single-write-path fields.
REDIS_CALL_RE = re.compile(
    r"""\bredis\.(?:call|pcall)\s*\(\s*['"](?:""" + _REDIS_CMD_ALTERNATION + r""")['"]""",
    re.IGNORECASE,
)
# A bare command in a standalone .lua script or a redis-cli style line.
REDIS_BARE_RE = re.compile(
    r"(?:^|[\s;(])(?:" + _REDIS_CMD_ALTERNATION + r")\s+\S", re.IGNORECASE
)

FILTER_OPERATOR_RE = re.compile(
    r"\$(?:exists|in|nin|ne|eq|gt|gte|lt|lte|regex|or|and|not|nor|type|all|elemMatch|size)\b"
)

# Line-comment markers per language. Used to strip trailing comments before matching,
# so a field name mentioned in a comment (e.g. `// Free plan: …`) is not read as a write.
_COMMENT_MARKERS = {
    ".go": ("//",), ".ts": ("//",), ".tsx": ("//",), ".js": ("//",), ".jsx": ("//",),
    ".java": ("//",), ".rs": ("//",), ".cs": ("//",), ".py": ("#",), ".rb": ("#",),
    ".lua": ("--",),
}


def _strip_line_comment(line: str, suffix: str) -> str:
    """Drop a trailing line comment, respecting string/char literals so an in-string
    marker (a URL's `//`, a TS `#private`, a `#` inside a Python string) is preserved.
    Multi-line strings aren't tracked (per-line scan) — acceptable: at worst a comment
    marker inside a rare multi-line literal truncates a line we only search for writes."""
    markers = _COMMENT_MARKERS.get(suffix)
    if not markers:
        return line
    quote: str | None = None
    i, n = 0, len(line)
    while i < n:
        ch = line[i]
        if quote is not None:
            if ch == "\\":
                i += 2
                continue
            if ch == quote:
                quote = None
            i += 1
            continue
        if ch in ("'", '"', "`"):
            quote = ch
            i += 1
            continue
        for m in markers:
            if line.startswith(m, i):
                return line[:i]
        i += 1
    return line


GO_FUNC_RE = re.compile(r"^\s*func\s+(?:\([^)]*\)\s*)?([A-Za-z_][A-Za-z0-9_]*)")
PY_FUNC_RE = re.compile(r"^\s*def\s+([A-Za-z_][A-Za-z0-9_]*)")
TS_FUNC_RE = re.compile(r"(?:function\s+([A-Za-z_$][\w$]*)|([A-Za-z_$][\w$]*)\s*[:=]\s*(?:async\s*)?\()")

# C# method/property declarations (#259). A C# member is
# `<modifiers> <return type> Name(<params>)`, where the return type may be
# generic (`Task<Order>`), nullable (`Order?`), qualified (`System.Guid`), or
# an array — so the type is skipped rather than enumerated, and the LAST
# identifier before the parameter list is the member name.
#
# An explicit modifier or return type IS required: without one, any call
# (`Save(order);`) would read as a declaration and silently attribute a write
# to the wrong symbol, which is worse than reporting none. Property setters
# (`public Status Status { set { ... } }`) resolve to the property name.
_CS_MODIFIER = (
    r"(?:public|private|protected|internal|static|virtual|override|sealed|"
    r"abstract|async|extern|unsafe|partial|new|readonly|required)"
)
_CS_TYPE = r"[A-Za-z_][\w.]*(?:\s*<[^;{}()]*>)?(?:\s*\[\s*\])?\??"
CS_FUNC_RE = re.compile(
    # A member with modifiers: modifiers, optional return type, then Name(
    rf"^\s*(?:{_CS_MODIFIER}\s+)+(?:{_CS_TYPE}\s+)?([A-Za-z_]\w*)\s*(?:<[^<>()]*>\s*)?\("
    # ...or a modifier-led property/indexer: `public Status Status {`, `=> x`,
    # or nothing at all (C# convention puts the brace on the following line).
    # A trailing `;`/`,`/`)` marks a field or parameter, never a member.
    rf"|^\s*(?:{_CS_MODIFIER}\s+)+(?:{_CS_TYPE}\s+)([A-Za-z_]\w*)\s*(?:=>|\{{|$)"
)

# Suffix-GATED declaration regexes (chief-wiggum#313): a regex consulted ONLY
# for its own suffix(es) because its pattern is permissive enough to misfire
# on other languages' text. This is the ONE table both this module's
# ``_enclosing_symbol`` (write-site anchoring) and
# ``chief_wiggum.external_links``'s regex tier (symbol-span resolution)
# dispatch through — before #313 the latter kept its own copy of "which
# suffixes have a declaration regex" (by way of which REs it imported) and it
# silently fell out of date the moment C# was added here. GO_FUNC_RE/
# PY_FUNC_RE are NOT suffix-gated (their keywords are unambiguous across
# languages, so they're tried unconditionally in ``_decl_name`` below);
# TS_FUNC_RE is the ungated default for any suffix with no entry here.
SUFFIX_GATED_FUNC_RE: dict[str, re.Pattern[str]] = {
    ".cs": CS_FUNC_RE,
}


def _decl_name(line: str, suffix: str | None = None) -> str | None:
    """The function/method/property name ``line`` declares, if any — the
    single per-line declaration test. ``suffix`` selects the language regex
    where one language's shape would misread another's: a suffix present in
    ``SUFFIX_GATED_FUNC_RE`` is matched with ITS regex only (never falling
    through to ``TS_FUNC_RE``); every other suffix uses the ungated
    ``TS_FUNC_RE`` default. Shared by ``_enclosing_symbol`` below and by
    ``chief_wiggum.external_links``'s regex tier (imported directly, not
    reimplemented — the #313 fix)."""
    for pat in (GO_FUNC_RE, PY_FUNC_RE):
        m = pat.match(line)
        if m:
            return m.group(1)
    gated = SUFFIX_GATED_FUNC_RE.get(suffix)
    if gated is not None:
        m = gated.match(line)
        return (m.group(1) or m.group(2)) if m else None
    m = TS_FUNC_RE.search(line)
    return (m.group(1) or m.group(2)) if m else None


def _enclosing_symbol(lines: list[str], idx: int, suffix: str | None = None) -> str | None:
    """Nearest function/method name declared at or above line index ``idx``.

    ``suffix`` selects the language regex where one language's shape would
    misread another's: C# is only consulted for ``.cs`` (its member pattern is
    deliberately permissive about return types and would otherwise match
    unrelated constructs in other languages).
    """
    for j in range(idx, -1, -1):
        name = _decl_name(lines[j], suffix)
        if name:
            return name
    return None


@dataclass
class WriteSite:
    """A FIELD-AGNOSTIC candidate write site: emission time knows nothing about
    any invariant's controlled field — just "this line assigns/sets/matches an
    identifier token, in this file, in this enclosing symbol". Whether ``token``
    belongs to a controlled field is a query-time decision (``match_writers``,
    in ``check_single_writer.py``).
    """

    file: str
    line: int  # 1-indexed
    text: str  # raw (comment-un-stripped) line, stripped + truncated for display
    symbol: str | None
    is_test: bool
    kind: int  # KIND_ASSIGN | KIND_STRUCT | KIND_QUOTED | KIND_SQL
    token: str  # the identifier exactly as it appears in source (case preserved)
    # None: entity unknown, so claim conservatively by leaf. A Python record
    # subscript or anonymous record does not establish its logical entity.
    entity: str | None = None


def _python_path(node: ast.AST) -> str:
    """Syntactic receiver path; dynamic collection indices keep the container."""
    if isinstance(node, ast.Name):
        return node.id
    if isinstance(node, ast.Attribute):
        return ".".join(filter(None, (_python_path(node.value), node.attr)))
    if isinstance(node, ast.Subscript):
        base = _python_path(node.value)
        if isinstance(node.slice, ast.Constant) and isinstance(node.slice.value, str):
            return ".".join(filter(None, (base, node.slice.value)))
        return base
    return ""


def _python_owner(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> str | None:
    """Owner of a literal, from its assignment, enclosing key, or mutation call.

    This is syntax, not alias/type inference. Unknown record owners retain
    conservative leaf matching rather than hiding a potential second writer.
    """
    parent = parents.get(node)
    if isinstance(parent, ast.Assign):
        return _python_path(parent.targets[0])
    if isinstance(parent, (ast.AnnAssign, ast.NamedExpr)):
        return _python_path(parent.target)
    if isinstance(parent, ast.Dict):
        for key, value in zip(parent.keys, parent.values, strict=True):
            if value is node:
                base = _python_owner(parent, parents)
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    return ".".join(filter(None, (base, key.value)))
                return base
    if isinstance(parent, (ast.List, ast.Tuple, ast.Set, ast.ListComp, ast.SetComp, ast.DictComp)):
        return _python_owner(parent, parents)
    if isinstance(parent, ast.Call) and isinstance(parent.func, ast.Attribute):
        if parent.func.attr == "setdefault":
            # The default is a record stored under a key, not a field on the
            # outer mapping (e.g. consults.setdefault(key, {"cost_usd": 0})).
            return None
        if parent.func.attr in {"append", "extend", "insert", "update"}:
            return _python_path(parent.func.value)
    return None


def _python_scope(node: ast.AST, parents: dict[ast.AST, ast.AST]) -> ast.AST | None:
    """Nearest lexical scope; bindings must not leak between functions."""
    scope = parents.get(node)
    while scope is not None and not isinstance(scope, (
        ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef,
        ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp,
    )):
        scope = parents.get(scope)
    return scope


def _python_record_origins(
    tree: ast.AST, parents: dict[ast.AST, ast.AST],
) -> dict[ast.Name, str | None]:
    """Resolve direct local container draws, retaining unknown on rebinding.

    Only ``rec = container[...]`` and ``for rec in container.values()``
    establish an origin. This is a syntactic, function-local rule, not runtime
    type inference. Every other local binding resets the origin to unknown.
    """
    bindings: dict[tuple[ast.AST, str], list[tuple[int, int, str | None]]] = {}
    for node in ast.walk(tree):
        if not isinstance(node, ast.Name) or not isinstance(node.ctx, ast.Store):
            continue
        scope = _python_scope(node, parents)
        if not isinstance(scope, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        parent = parents.get(node)
        origin = None
        if isinstance(parent, (ast.Assign, ast.AnnAssign, ast.NamedExpr)):
            if isinstance(parent.value, ast.Subscript):
                origin = _python_path(parent.value.value) or None
        elif isinstance(parent, (ast.For, ast.AsyncFor)):
            iterator = parent.iter
            if (isinstance(iterator, ast.Call) and isinstance(iterator.func, ast.Attribute)
                    and iterator.func.attr == "values"):
                origin = _python_path(iterator.func.value) or None
        bindings.setdefault((scope, node.id), []).append((node.lineno, node.col_offset, origin))
    for entries in bindings.values():
        entries.sort(key=lambda entry: entry[:2])
    origins: dict[ast.Name, str | None] = {}
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and isinstance(node.ctx, ast.Load):
            for line, col, origin in bindings.get((_python_scope(node, parents), node.id), []):
                if (line, col) >= (node.lineno, node.col_offset):
                    break
                origins[node] = origin
    return origins


def _emit_python_write_sites(path: str, text: str) -> list[WriteSite]:
    """Parse actual Python writes; string contents and Load nodes aren't writes."""
    tree = ast.parse(text)
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    record_origins = _python_record_origins(tree, parents)
    lines = text.splitlines()
    sites: list[WriteSite] = []

    def add(node: ast.AST, token: str, entity: str | None, kind: int) -> None:
        enclosing = parents.get(node)
        while enclosing is not None and not isinstance(enclosing, (ast.FunctionDef, ast.AsyncFunctionDef)):
            enclosing = parents.get(enclosing)
        sites.append(WriteSite(
            file=path, line=node.lineno, text=lines[node.lineno - 1].strip()[:200],
            symbol=enclosing.name if enclosing is not None else None,
            is_test=_is_test_path(path), kind=kind, token=token, entity=entity,
        ))

    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and isinstance(node.ctx, ast.Store):
            add(node, node.attr, _python_path(node.value), KIND_ASSIGN)
        elif isinstance(node, ast.Subscript) and isinstance(node.ctx, ast.Store):
            key = node.slice
            if isinstance(key, ast.Constant) and isinstance(key.value, str):
                # A local name alone is not type evidence. A direct draw from
                # another named container in this function does establish an
                # owner; unresolved receivers (including parameters) stay broad.
                add(node, key.value, record_origins.get(node.value), KIND_ASSIGN)
        elif isinstance(node, ast.Dict):
            entity = _python_owner(node, parents)
            for key in node.keys:
                if isinstance(key, ast.Constant) and isinstance(key.value, str):
                    add(key, key.value, entity, KIND_STRUCT)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "dict":
            for kw in node.keywords:
                if kw.arg:
                    add(kw, kw.arg, _python_owner(node, parents), KIND_STRUCT)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            # SQL is executable text only when passed to a database sink, not
            # when merely mentioned in a prompt/docstring. Retain the table.
            if node.func.attr in {"execute", "executemany", "executescript"} and node.args:
                sql = node.args[0]
                if isinstance(sql, ast.Constant) and isinstance(sql.value, str):
                    for update in re.finditer(r"\bUPDATE\s+([\w.]+)\s+SET\s+([^;]+)", sql.value, re.I):
                        for field in SQL_FIELD_RE.finditer(update.group(2)):
                            add(sql, field.group(1), update.group(1), KIND_SQL)
        if isinstance(node, ast.Call) and not (
            isinstance(node.func, ast.Name) and node.func.id == "dict"
        ):
            # A keyword is owned by its callee: Edge(trust_zone_crossing=...)
            # writes edge, while emit(CONSULT, cost_usd=...) is just a caller.
            # An unresolved callee has no matching entity, never a leaf fallback.
            for kw in node.keywords:
                if kw.arg:
                    add(kw, kw.arg, _python_path(node.func), KIND_STRUCT)
    return sorted(sites, key=lambda site: site.line)


def emit_write_sites(path: str, text: str) -> list[WriteSite]:
    """Emission: every candidate write site in a single file's ``text``, with NO
    knowledge of any specific invariant or controlled field (see module +
    class docstrings). ``path`` is a repo-relative label used only for
    ``.suffix`` (comment-marker lookup) and the ``file`` attribute — the file
    is never re-read from disk, so this is safe to call on manifest-sourced
    content. This is the function every write-site emitter (language-specific
    or generic) under ``scripts/emitters/`` delegates to."""
    suffix = Path(path).suffix
    if suffix == ".py":
        return _emit_python_write_sites(path, text)
    raw_lines = text.splitlines()
    code_lines = [_strip_line_comment(rl, suffix) for rl in raw_lines]
    is_test = _is_test_path(path)
    sites: list[WriteSite] = []
    for i, line in enumerate(code_lines):
        candidates: list[tuple[int, str]] = []  # (kind, token)
        for m in ASSIGN_RE.finditer(line):
            candidates.append((KIND_ASSIGN, m.group(1)))
        for m in STRUCT_RE.finditer(line):
            candidates.append((KIND_STRUCT, m.group(2)))
        is_redis_write = bool(REDIS_CALL_RE.search(line) or REDIS_BARE_RE.search(line))
        for m in QUOTED_RE.finditer(line):
            if is_redis_write:
                # The KIND_SCRIPT pass below owns this line: it knows to skip
                # the command name itself, and emitting from both passes would
                # double-count one write and report "HSET" as a field.
                break
            # A bare quoted literal only counts as a write in a mutation context
            # (this line or either of the two lines above) and NOT when the same
            # line carries a query operator (a filter clause, not a $set value).
            # Both checks are invariant-independent, so resolved once here.
            if not (
                MUTATION_CONTEXT_RE.search(line)
                or (i > 0 and MUTATION_CONTEXT_RE.search(code_lines[i - 1]))
                or (i > 1 and MUTATION_CONTEXT_RE.search(code_lines[i - 2]))
            ):
                continue
            if FILTER_OPERATOR_RE.search(line):
                continue
            candidates.append((KIND_QUOTED, m.group(1)))
        if is_redis_write:
            # Every quoted token on the line is a candidate field name. The
            # command name itself is quoted in the redis.call form, so it is
            # skipped explicitly rather than reported as a field.
            for m in QUOTED_RE.finditer(line):
                token = m.group(1)
                if token.upper() in REDIS_WRITE_COMMANDS:
                    continue
                candidates.append((KIND_SCRIPT, token))
        for set_m in SQL_SET_KEYWORD_RE.finditer(line):
            tail = line[set_m.end():]
            semi = tail.find(";")
            if semi != -1:
                tail = tail[:semi]
            for fm in SQL_FIELD_RE.finditer(tail):
                candidates.append((KIND_SQL, fm.group(1)))
        if not candidates:
            continue
        symbol = _enclosing_symbol(code_lines, i, suffix)
        snippet = raw_lines[i].strip()[:200]
        for kind, token in candidates:
            sites.append(WriteSite(
                file=path, line=i + 1, text=snippet, symbol=symbol,
                is_test=is_test, kind=kind, token=token,
            ))
    return sites
