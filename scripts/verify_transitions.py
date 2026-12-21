#!/usr/bin/env python3
"""
Verify state machine transitions against source code.

Compares a state machine model (state-machines.json) against actual status
assignments in Go and SQL writes in Go/Rust source. Produces a transition-map showing:

- COVERED:      transition in model AND found in code
- MISSING:      transition in model but NOT found in code
- UNDOCUMENTED: entity-bound write with NO model transition

Coverage is syntactic evidence, not a proof of runtime guards. SQL scanning
supports literal UPDATEs and simple INSERT ... VALUES statements, numbered or
anonymous parameters, params! arrays, sqlx bind chains, and literal arguments
to helpers in the same source file. Dynamic destinations are reported as '*';
computed SQL/table names cannot be inferred. Named tests are checked for
presence only, never executed by this verifier.

CLI:
    python3 scripts/verify_transitions.py <repo_path> <state-machine.json> [<state-machine2.json> ...]
    python3 scripts/verify_transitions.py <repo_path> <state-machine.json> --ticket "#42"
    python3 scripts/verify_transitions.py <repo_path> <state-machine.json> --output transition-map.json
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any


@dataclass
class CodeMatch:
    file: str
    line: int
    handler: str
    target_status: str
    guard_statuses: list[str] = field(default_factory=list)
    raw_line: str = ""
    entity: str = ""
    column: str = "status"


@dataclass
class ModelTransition:
    from_state: str | list[str]
    to_state: str
    event: str
    tickets: list[str] = field(default_factory=list)
    transition_id: str = ""
    test: str = ""


# ---------------------------------------------------------------------------
# Phase 1: Parse state machine model
# ---------------------------------------------------------------------------

class ModelLoadError(Exception):
    """The named model file exists but could not be turned into transitions.

    Raised instead of leaking a JSONDecodeError/KeyError traceback (#289): a
    model the verifier cannot read is a BROKEN INSTRUMENT, and the run must
    say so rather than proceed with an empty transition list that renders as
    "0 transitions, nothing missing".
    """


@dataclass
class Machine:
    entity: str
    transitions: list[ModelTransition]
    states: set[str]
    storage: list[tuple[str, str]] = field(default_factory=list)


def load_models(path: Path) -> list[Machine]:
    """Read both the legacy single machine and /architect's machines array.

    Preserve transition IDs and grouped source states: expanding a source list
    would create duplicate IDs and inflate the coverage denominator.
    """
    try:
        data = json.loads(path.read_text())
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ModelLoadError(f"{path}: cannot read model: {exc}") from exc
    if not isinstance(data, dict):
        raise ModelLoadError(f"{path}: expected a JSON object")
    entries = data.get("machines") if "machines" in data else [data]
    if not isinstance(entries, list):
        raise ModelLoadError(f"{path}: machines must be an array")
    machines = []
    ids: set[str] = set()
    for i, entry in enumerate(entries):
        label = f"{path}: machines[{i}]"
        if not isinstance(entry, dict):
            raise ModelLoadError(f"{label}: expected an object")
        name = entry.get("name", entry.get("id", path.stem))
        if not isinstance(name, str) or not name:
            raise ModelLoadError(f"{label}: name must be a nonempty string")
        raw_states = entry.get("states") or {}
        if isinstance(raw_states, dict):
            states = set(raw_states)
        elif isinstance(raw_states, list):
            states = set()
            for state in raw_states:
                value = state.get("id") if isinstance(state, dict) else state
                if not isinstance(value, str) or not value:
                    raise ModelLoadError(f"{label}: states require string IDs")
                states.add(value)
        else:
            raise ModelLoadError(f"{label}: states must be an object or array")
        raw_transitions = entry.get("transitions", [])
        if not isinstance(raw_transitions, list):
            raise ModelLoadError(f"{label}: transitions must be an array")
        transitions = []
        for j, t in enumerate(raw_transitions):
            where = f"{label}: transitions[{j}]"
            if not isinstance(t, dict) or "from" not in t or "to" not in t:
                raise ModelLoadError(f"{where}: missing 'from'/'to'")
            source, target = t["from"], t["to"]
            sources = source if isinstance(source, list) else [source]
            if (not sources or any(not isinstance(s, str) or not s for s in sources)
                    or not isinstance(target, str) or not target):
                raise ModelLoadError(f"{where}: from/to require state IDs")
            tid = t.get("id", "")
            if not isinstance(tid, str) or (tid and tid in ids):
                raise ModelLoadError(f"{where}: invalid or duplicate transition id {tid!r}")
            if tid:
                ids.add(tid)
            test = t.get("test", "")
            if not isinstance(test, str):
                raise ModelLoadError(f"{where}: test must be a string")
            tickets = [p["ref"] for p in t.get("derived_from", [])
                       if isinstance(p, dict) and p.get("type") == "ticket" and "ref" in p]
            transitions.append(ModelTransition(
                from_state=source, to_state=target,
                event=str(t.get("event", t.get("trigger", ""))), tickets=tickets,
                transition_id=tid, test=test,
            ))
        storage = entry.get("storage", "")
        if not isinstance(storage, str):
            raise ModelLoadError(f"{label}: storage must describe table.column")
        columns = re.findall(r'\b([A-Za-z_]\w*)\.([A-Za-z_]\w*)\b', storage)
        # A persisted machine names its state column first, followed by any
        # companion metadata. Derived machines explicitly name several fields.
        if not storage.lstrip().lower().startswith("derived"):
            columns = columns[:1]
        machines.append(Machine(_extract_entity_name(name), transitions, states, columns))
    return machines


def load_model(path: Path) -> tuple[str, list[ModelTransition], set[str]]:
    """Compatibility API for callers expecting exactly one machine."""
    machines = load_models(path)
    if len(machines) != 1:
        raise ModelLoadError(f"{path}: expected one machine; use load_models for a machines array")
    machine = machines[0]
    return machine.entity, machine.transitions, machine.states


def _extract_entity_name(model_name: str) -> str:
    """Extract entity name from model name like 'Booking Status State Machine'."""
    name = model_name.lower()
    for suffix in [" state machine", " status", " lifecycle"]:
        name = name.replace(suffix, "")
    parts = name.strip().split()
    return "".join(p.capitalize() for p in parts)


# ---------------------------------------------------------------------------
# Phase 2: Grep source code for status assignments
# ---------------------------------------------------------------------------

def camel_to_snake(name: str) -> str:
    """Convert CamelCase to snake_case."""
    s1 = re.sub(r'(.)([A-Z][a-z]+)', r'\1_\2', name)
    return re.sub(r'([a-z0-9])([A-Z])', r'\1_\2', s1).lower()


# This is a conservative lexical scanner, not a compiler or a SQL evaluator.
# Delimiters and comments are tokenized so that evidence belongs to a write's
# target, never merely to a nearby model name or a shared status word.
_TOKEN = re.compile(
    r'(?P<comment>//[^\n]*|/\*[\s\S]*?\*/)'
    r'|(?P<raw>r(?P<hashes>\#*)"[\s\S]*?"(?P=hashes))'
    r'|(?P<string>"(?:\\.|[^"\\])*"|`[^`]*`|\'(?:\\.|[^\'\\])\')'
    r'|(?P<word>[A-Za-z_]\w*|\d+)|(?P<punct>[^\s])'
)


@dataclass
class Token:
    text: str
    start: int
    end: int
    literal: str | None = None


def _tokens(source: str) -> list[Token]:
    result = []
    comment_end = 0
    for m in _TOKEN.finditer(source):
        if m.start() < comment_end:
            continue
        if m.lastgroup == "comment":
            if m.group().startswith("/*"):
                depth = 1
                comment_end = len(source)
                for marker in re.finditer(r'/\*|\*/', source[m.start() + 2:]):
                    depth += 1 if marker.group() == "/*" else -1
                    if depth == 0:
                        comment_end = m.start() + 2 + marker.end()
                        break
            continue
        text = m.group()
        value = None
        if m.lastgroup == "raw":
            hashes = m.group("hashes")
            value = text[2 + len(hashes): -1 - len(hashes)]
        elif m.lastgroup == "string":
            if text.startswith('"'):
                try:
                    value = json.loads(text)
                except json.JSONDecodeError:
                    value = text[1:-1]
            elif text.startswith("`"):
                value = text[1:-1]
        result.append(Token(text, m.start(), m.end(), value))
    return result


def _pairs(tokens: list[Token]) -> tuple[dict[int, int], dict[int, int]]:
    pairs, parents = {}, {}
    stack = []
    for i, token in enumerate(tokens):
        if stack:
            parents[i] = stack[-1]
        if token.text in ("(", "[", "{"):
            stack.append(i)
        elif token.text in (")", "]", "}") and stack:
            opener = stack.pop()
            pairs[opener] = i
    return pairs, parents


def _arguments(tokens: list[Token], pairs: dict[int, int], start: int) -> list[list[Token]]:
    """Split a call, parameter list, or params! array at top-level commas."""
    end = pairs.get(start, start)
    result, cursor, i = [], start + 1, start + 1
    while i < end:
        if tokens[i].text == ",":
            result.append(tokens[cursor:i])
            cursor = i + 1
        i = pairs.get(i, i) + 1
    if cursor < end:
        result.append(tokens[cursor:end])
    return result


@dataclass
class SourceFunction:
    name: str
    params: list[str]
    start: int
    body: int
    end: int


def _functions(tokens: list[Token], pairs: dict[int, int]) -> list[SourceFunction]:
    functions = []
    for i, token in enumerate(tokens):
        if token.text not in ("func", "fn"):
            continue
        j = i + 1
        if token.text == "func" and j in pairs and tokens[j].text == "(":
            j = pairs[j] + 1  # Go receiver
        if j >= len(tokens) or not re.fullmatch(r'\w+', tokens[j].text):
            continue
        name = tokens[j].text
        opening = next((k for k in range(j + 1, len(tokens))
                        if tokens[k].text in ("(", "{", ";")), None)
        if opening is None or tokens[opening].text != "(" or opening not in pairs:
            continue
        params = [a[0].text for a in _arguments(tokens, pairs, opening) if a]
        body = pairs[opening] + 1
        while body < len(tokens) and tokens[body].text not in ("{", ";"):
            body += 1
        if body in pairs and tokens[body].text == "{":
            functions.append(SourceFunction(name, params, i, body, pairs[body]))
    return functions


def _entity_key(name: str) -> str:
    key = re.sub(r'[^a-z0-9]', '', name.lower())
    if key.endswith("ies"):
        return key[:-3] + "y"
    return key[:-1] if key.endswith("s") and not key.endswith("ss") else key


def _status_value(tokens: list[Token], i: int) -> tuple[str, str]:
    """(state, explicit model entity), or no literal evidence."""
    if i >= len(tokens):
        return "", ""
    if tokens[i].literal is not None:
        return tokens[i].literal, ""
    if tokens[i].text == "string" and i + 1 < len(tokens) and tokens[i + 1].text == "(":
        i += 2
    if i + 2 < len(tokens) and tokens[i].text == "models" and tokens[i + 1].text == ".":
        match = re.fullmatch(r'(\w+)Status([A-Z]\w*)', tokens[i + 2].text)
        if match:
            return camel_to_snake(match[2]), match[1]
    return "", ""


def _go_statuses(tokens: list[Token]):
    for i, token in enumerate(tokens):
        # bson.M and bson.E (including elided bson.D element types).
        if token.literal == "status" and i + 2 < len(tokens):
            if tokens[i + 1].text == ":":
                yield i, *_status_value(tokens, i + 2)
            elif (i >= 2 and tokens[i - 2].text == "Key" and
                  [t.text for t in tokens[i + 1:i + 4]] == [",", "Value", ":"]):
                yield i, *_status_value(tokens, i + 4)
        # Struct initializers and typed attribute writes.
        elif token.text == "Status" and i + 2 < len(tokens):
            if tokens[i + 1].text in (":", "="):
                yield i, *_status_value(tokens, i + 2)


def _ancestors(i: int, parents: dict[int, int]):
    while i in parents:
        i = parents[i]
        yield i


def _scan_go(source: str, rel: str, tokens: list[Token], pairs: dict[int, int],
             parents: dict[int, int], functions: list[SourceFunction]) -> list[CodeMatch]:
    matches = []
    set_ranges = []
    for i, t in enumerate(tokens):
        if t.literal == "$set":
            brace = next((j for j in range(i + 1, min(i + 12, len(tokens)))
                          if tokens[j].text == "{"), None)
            if brace in pairs:
                set_ranges.append((brace, pairs[brace]))
    statuses = list(_go_statuses(tokens))
    for i, state, model_entity in statuses:
        if not state:
            continue
        fn = next((f for f in functions if f.body < i < f.end), None)
        ancestors = list(_ancestors(i, parents))
        in_set = any(a < i < b for a, b in set_ranges)
        is_struct = tokens[i].text == "Status" and tokens[i + 1].text == ":"
        is_attribute = tokens[i].text == "Status" and tokens[i + 1].text == "="
        if not (in_set or is_struct or is_attribute):
            continue  # filters/read references are never writes
        entity = model_entity
        guards = []
        if in_set:
            call = next((a for a in ancestors if tokens[a].text == "(" and a and
                         tokens[a - 1].text in ("UpdateOne", "UpdateMany", "FindOneAndUpdate")), None)
            if call is not None:
                target = call - 3  # receiver immediately before .UpdateOne
                if target >= 0:
                    if tokens[target].text == ")":
                        opening = next((a for a, b in pairs.items() if b == target), None)
                        if opening is not None and opening and tokens[opening - 1].text == "Collection":
                            args = _arguments(tokens, pairs, opening)
                            entity = args[0][0].literal if args and args[0] else ""
                    else:
                        entity = tokens[target].text
                for si, val, _ in statuses:
                    if call < si < pairs[call] and val and not any(a < si < b for a, b in set_ranges):
                        guards.append(val)
        elif is_struct:
            for a in ancestors:
                if (tokens[a].text == "{" and a >= 3 and
                        tokens[a - 3].text == "models" and tokens[a - 2].text == "."):
                    entity = tokens[a - 1].text
                    break
        elif is_attribute and i >= 2 and fn:
            variable = tokens[i - 2].text
            active_scopes = set(ancestors)
            for j in range(fn.start, i - 2):
                if tokens[j].text != variable:
                    continue
                # A declaration inside a closed nested block cannot retype
                # the outer variable. Parameters belong to the whole function.
                scope = next((a for a in _ancestors(j, parents) if tokens[a].text == "{"), None)
                if j > fn.body and scope not in active_scopes:
                    continue
                k = j + 1
                if [t.text for t in tokens[k:k + 2]] == [":", "="]:
                    k += 2
                if k < len(tokens) and tokens[k].text in ("&", "*"):
                    k += 1
                if k + 2 < len(tokens) and tokens[k].text == "models" and tokens[k + 1].text == ".":
                    entity = tokens[k + 2].text
        line = source.count("\n", 0, tokens[i].start) + 1
        matches.append(CodeMatch(rel, line, fn.name if fn else "", state,
                                 list(dict.fromkeys(guards)), entity=entity or ""))
    return matches


def _literal_value(arg: list[Token], env: dict[str, str]) -> str:
    arg = [t for t in arg if t.text != "&"]
    if len(arg) == 1:
        return arg[0].literal if arg[0].literal is not None else env.get(arg[0].text, "*")
    return "*"


def _function_environments(tokens: list[Token], pairs: dict[int, int],
                           functions: list[SourceFunction]) -> dict[int, list[dict[str, str]]]:
    """Resolve literal helper arguments locally, retaining each call's correlation.

    No whole-program claim is made. Unknown values remain '*' and become an
    undocumented write rather than covering every possible destination.
    """
    envs: dict[int, list[dict[str, str]]] = {f.start: [] for f in functions}
    calls = []
    for f in functions:
        if sum(g.name == f.name for g in functions) != 1:
            continue
        for i, t in enumerate(tokens[:-1]):
            if t.text == f.name and tokens[i + 1].text == "(" and not f.start <= i < f.body:
                caller = next((g for g in functions if g.body < i < g.end), None)
                calls.append((f, caller, _arguments(tokens, pairs, i + 1)))
    for f in functions:
        if not any(target is f for target, _, _ in calls):
            envs[f.start] = [{}]
    for _ in range(len(functions) + 1):
        changed = False
        for target, caller, args in calls:
            for env in envs[caller.start] if caller else [{}]:
                resolved = {name: _literal_value(arg, env) for name, arg in zip(target.params, args, strict=False)}
                if resolved not in envs[target.start]:
                    envs[target.start].append(resolved)
                    changed = True
        if not changed:
            break
    return envs


_SQL_UPDATE = re.compile(
    r'\bUPDATE\s+(?:OR\s+\w+\s+)?["`\[]?(\w+)["`\]]?\s+'
    r'(?:AS\s+\w+\s+)?SET\s+([\s\S]+?)(?:\bWHERE\b([\s\S]*?))?'
    r'(?=\bRETURNING\b|;|$)', re.I,
)
_SQL_ASSIGN = re.compile(r'["`\[]?(\w+)["`\]]?\s*=\s*(\'(?:\'\'|[^\'])*\'|[?$:]\w*|[^,]+)', re.I)
_SQL_INSERT = re.compile(
    r'\bINSERT\s+(?:OR\s+\w+\s+)?INTO\s+["`\[]?(\w+)["`\]]?\s*'
    r'\(([^)]+)\)\s*VALUES\s*\(', re.I,
)
_SQL_STRINGS_COMMENTS = re.compile(r"'(?:''|[^'])*'|--[^\n]*|/\*[\s\S]*?\*/")


def _sql_items(text: str) -> list[str]:
    """Split SQL comma lists, retaining complete expressions and literals."""
    items, depth, start = [], 0, 0
    for token in re.finditer(r"'(?:''|[^'])*'|\"(?:\"\"|[^\"])*\"|[(),]", text):
        if token[0] == "(":
            depth += 1
        elif token[0] == ")":
            if depth == 0:
                items.append(text[start:token.start()].strip())
                return items
            depth -= 1
        elif token[0] == "," and depth == 0:
            items.append(text[start:token.start()].strip())
            start = token.end()
    if start < len(text):
        items.append(text[start:].strip())
    return items


def _sql_writes(sql: str):
    # Keep string values intact, but do not interpret SQL in a SQL comment or
    # a value literal as an executable statement.
    sql = _SQL_STRINGS_COMMENTS.sub(
        lambda m: m[0] if m[0].startswith("'") else " " * len(m[0]), sql)
    # SQLite/sqlx anonymous '?' parameters use their occurrence order. Skip
    # placeholders inside string literals, and respect explicit ?N numbering.
    parameter_index = 0

    def number_parameter(match):
        nonlocal parameter_index
        text = match.group()
        if text.startswith("'"):
            return text
        if text == "?":
            parameter_index += 1
            return f"?{parameter_index}"
        parameter_index = max(parameter_index, int(text[1:]))
        return text

    sql = re.sub(r"'(?:''|[^'])*'|[?$]\d+|\?", number_parameter, sql)
    literals = [(m.start(), m.end()) for m in _SQL_STRINGS_COMMENTS.finditer(sql)]
    for update in _SQL_UPDATE.finditer(sql):
        if any(a <= update.start() < b for a, b in literals):
            continue
        table, assignments, where = update.groups()
        for item in _sql_items(assignments):
            assignment = re.fullmatch(r'["`\[]?(\w+)["`\]]?\s*=\s*([\s\S]+)', item)
            if assignment:
                yield table, assignment[1], assignment[2], where or "", False
    for insert in _SQL_INSERT.finditer(sql):
        if any(a <= insert.start() < b for a, b in literals):
            continue
        table, columns = insert.groups()
        parts = _sql_items(sql[insert.end():])
        for column, rhs in zip(columns.split(","), parts, strict=False):
            yield table, column.strip(' \t\n"`[]'), rhs.strip(), "", True


def _sql_value(expression: str, bound_args: list[list[Token]], env: dict[str, str]) -> str:
    expression = expression.strip()
    if re.fullmatch(r"'(?:''|[^'])*'", expression):
        return expression[1:-1].replace("''", "'")
    parameter = re.fullmatch(r'[?$](\d+)', expression)
    if parameter:
        n = int(parameter[1]) - 1
        return _literal_value(bound_args[n], env) if 0 <= n < len(bound_args) else "*"
    return "*"


def _scan_sql(source: str, rel: str, tokens: list[Token], pairs: dict[int, int],
              parents: dict[int, int], functions: list[SourceFunction],
              machines: list[Machine]) -> list[CodeMatch]:
    matches = []
    envs = _function_environments(tokens, pairs, functions)
    for i, token in enumerate(tokens):
        if token.literal is None or not re.search(r'\b(?:UPDATE|INSERT)\b', token.literal, re.I):
            continue
        fn = next((f for f in functions if f.body < i < f.end), None)
        call = next((a for a in _ancestors(i, parents) if tokens[a].text == "("), None)
        bound_args: list[list[Token]] = []
        if call is not None:
            param_array = next((j + 2 for j in range(i + 1, pairs[call] - 2)
                                if tokens[j].text == "params" and tokens[j + 1].text == "!"
                                and tokens[j + 2].text == "["), None)
            if param_array is not None:
                bound_args = _arguments(tokens, pairs, param_array)
            else:
                args = _arguments(tokens, pairs, call)
                sql_arg = next((j for j, arg in enumerate(args) if token in arg), len(args))
                bound_args = args[sql_arg + 1:]
            # sqlx::query(...).bind(...).bind(...).execute(...).
            j = pairs[call] + 1
            while j + 2 < len(tokens) and [t.text for t in tokens[j:j + 3]] == [".", "bind", "("]:
                bound_args.extend(_arguments(tokens, pairs, j + 2))
                j = pairs.get(j + 2, j + 2) + 1
        for table, column, rhs, where, initial in _sql_writes(token.literal):
            for machine in machines:
                if (table.lower(), column.lower()) not in [(t.lower(), c.lower()) for t, c in machine.storage]:
                    continue
                for env in (envs.get(fn.start) or [{}]) if fn else [{}]:
                    guards = ["[*]"] if initial else []
                    for guard in _SQL_ASSIGN.finditer(where):
                        if guard[1].lower() == column.lower():
                            v = _sql_value(guard[2], bound_args, env)
                            if v != "*":
                                guards.append(v)
                    for guard in re.finditer(r'["`\[]?(\w+)["`\]]?\s+IN\s*\(([^)]+)\)', where, re.I):
                        if guard[1].lower() == column.lower():
                            for item in guard[2].split(","):
                                v = _sql_value(item, bound_args, env)
                                if v != "*":
                                    guards.append(v)
                    matches.append(CodeMatch(
                        rel, source.count("\n", 0, token.start) + 1,
                        fn.name if fn else "", _sql_value(rhs, bound_args, env), guards,
                        entity=machine.entity, column=column,
                    ))
    return matches


def _scan_sources(repo_path: Path, machines: list[Machine], *, go_only: bool = False
                  ) -> tuple[list[CodeMatch], int, list[str]]:
    matches, unreadable = [], []
    scanned = 0
    for path in sorted(repo_path.rglob("*")):
        rel = path.relative_to(repo_path)
        if path.suffix not in ((".go",) if go_only else (".go", ".rs")):
            continue
        if (any(p in {"vendor", "node_modules", ".git", "target", "tests", "testdata"} for p in rel.parts)
                or path.name.endswith(("_test.go", "_test.rs")) or path.name == "tests.rs"):
            continue
        try:
            source = path.read_text()
        except (OSError, UnicodeDecodeError) as exc:
            unreadable.append(f"{rel}: {type(exc).__name__}")
            continue
        scanned += 1
        tokens = _tokens(source)
        pairs, _parents = _pairs(tokens)
        excluded = _rust_test_ranges(tokens, pairs) if path.suffix == ".rs" else []
        tokens = [t for i, t in enumerate(tokens) if not any(a <= i <= b for a, b in excluded)]
        pairs, parents = _pairs(tokens)
        functions = _functions(tokens, pairs)
        if path.suffix == ".go":
            matches.extend(_scan_go(source, str(rel), tokens, pairs, parents, functions))
        if machines:
            matches.extend(_scan_sql(source, str(rel), tokens, pairs, parents, functions, machines))
    return matches, scanned, unreadable


def scan_go_files(repo_path: Path) -> list[CodeMatch]:
    return scan_go_files_measured(repo_path)[0]


def scan_go_files_measured(repo_path: Path) -> tuple[list[CodeMatch], int, list[str]]:
    """Compatibility entry point for Go status writes and scan denominators."""
    return _scan_sources(repo_path, [], go_only=True)


def _attributes_before(tokens: list[Token], pairs: dict[int, int], index: int) -> list[str]:
    reverse = {b: a for a, b in pairs.items()}
    attrs = []
    i = index - 1
    while i >= 0:
        if tokens[i].text in ("async", "pub", "unsafe", "const"):
            i -= 1
            continue
        if tokens[i].text != "]" or i not in reverse:
            break
        opening = reverse[i]
        if opening == 0 or tokens[opening - 1].text != "#":
            break
        attrs.append("".join(t.text for t in tokens[opening + 1:i]))
        i = opening - 2
    return attrs


def _rust_test_ranges(tokens: list[Token], pairs: dict[int, int]) -> list[tuple[int, int]]:
    excluded = []
    for i, token in enumerate(tokens):
        if token.text not in ("fn", "mod"):
            continue
        attrs = _attributes_before(tokens, pairs, i)
        if not any(a == "cfg(test)" or a == "test" or a.endswith("::test") for a in attrs):
            continue
        brace = next((j for j in range(i + 1, len(tokens)) if tokens[j].text in ("{", ";")), None)
        if brace in pairs:
            excluded.append((i, pairs[brace]))
    return excluded


def named_test_status(repo: Path, reference: str) -> str:
    """Check a definition, not mentions in comments/strings or substring names.

    Presence is evidence that the named test exists, never that it has run.
    A model reference cannot cause reads outside the target repository.
    """
    filename, _, symbol = reference.partition("::")
    path = (repo / filename).resolve()
    if not path.is_relative_to(repo.resolve()):
        return "missing"
    try:
        tokens = _tokens(path.read_text())
    except (OSError, UnicodeDecodeError):
        return "missing"
    if not symbol:
        return "present"
    leaf = symbol.split("::")[-1]
    pairs, _parents = _pairs(tokens)
    for i, t in enumerate(tokens[:-1]):
        if t.text not in ("fn", "func", "def") or tokens[i + 1].text != leaf:
            continue
        if path.suffix == ".rs":
            attrs = _attributes_before(tokens, pairs, i)
            if not any(a == "test" or a.endswith("::test") for a in attrs):
                continue
        return "present"
    return "missing"

# ---------------------------------------------------------------------------
# Phase 3: Diff model vs code
# ---------------------------------------------------------------------------

@dataclass
class TransitionResult:
    from_state: str | list[str]
    to_state: str
    event: str
    tickets: list[str]
    status: str  # covered, missing, planned
    code_locations: list[dict] = field(default_factory=list)
    transition_id: str = ""
    test: str = ""
    test_status: str = ""


@dataclass
class UndocumentedResult:
    from_state: str  # "*" if unknown
    to_state: str
    code_locations: list[dict] = field(default_factory=list)


def diff_transitions(
    entity: str,
    model_transitions: list[ModelTransition],
    code_matches: list[CodeMatch],
    all_model_states: set[str],
    ticket_filter: str | None = None,
) -> tuple[list[TransitionResult], list[UndocumentedResult]]:
    """Bind entity AND destination, respecting known source-state guards.

    Unguarded writes provide destination evidence only. A guarded write from
    a disallowed source, an unknown literal state, and a dynamic destination
    are all findings for the bound entity, even if absent from its state list.
    """
    selected = [t for t in model_transitions if not ticket_filter or ticket_filter in t.tickets]
    results = []
    relevant = [cm for cm in code_matches
                if cm.entity and _entity_key(cm.entity) == _entity_key(entity)]
    for mt in selected:
        sources = mt.from_state if isinstance(mt.from_state, list) else [mt.from_state]
        matching = [cm for cm in relevant if cm.target_status == mt.to_state
                    and (not cm.guard_statuses or any(s in sources for s in cm.guard_statuses))]
        locations = []
        for cm in matching:
            loc = {"file": cm.file, "line": cm.line, "handler": cm.handler}
            if cm.guard_statuses:
                loc["guard"] = "status in (" + ", ".join(cm.guard_statuses) + ")"
            if loc not in locations:
                locations.append(loc)
        results.append(TransitionResult(
            mt.from_state, mt.to_state, mt.event, mt.tickets,
            "covered" if locations else "missing", locations,
            transition_id=mt.transition_id, test=mt.test,
        ))
    # Do not label a write undocumented merely because --ticket excluded its
    # declared transition. Source guards are considered individually here.
    undocumented: dict[tuple[str, str], UndocumentedResult] = {}
    for cm in relevant:
        sources = cm.guard_statuses or ["*"]
        for source in sources:
            declared = any(
                t.to_state == cm.target_status and
                (source == "*" or source in (t.from_state if isinstance(t.from_state, list) else [t.from_state]))
                for t in model_transitions
            )
            if declared:
                continue
            key = source, cm.target_status
            entry = undocumented.setdefault(key, UndocumentedResult(*key))
            loc = {"file": cm.file, "line": cm.line, "handler": cm.handler}
            if loc not in entry.code_locations:
                entry.code_locations.append(loc)
    return results, list(undocumented.values())

# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

def format_text(
    entity: str,
    results: list[TransitionResult],
    undocumented: list[UndocumentedResult],
) -> str:
    """Format results as human-readable text."""
    lines = [f"\n=== Transition Map Verification: {entity} ===\n"]

    covered = [r for r in results if r.status == "covered"]
    missing = [r for r in results if r.status == "missing"]

    if covered:
        lines.append(f"COVERED ({len(covered)}):")
        for r in covered:
            tickets = ", ".join(r.tickets) if r.tickets else "—"
            locs = "; ".join(f"{cl['file']}:{cl['line']}" for cl in r.code_locations)
            lines.append(f"  {r.from_state} -> {r.to_state} ({r.event})  {tickets}  {locs}")
        lines.append("")

    if missing:
        lines.append(f"MISSING ({len(missing)}):")
        for r in missing:
            tickets = ", ".join(r.tickets) if r.tickets else "—"
            lines.append(f"  {r.from_state} -> {r.to_state} ({r.event})  {tickets}  -- no code match found")
        lines.append("")

    if undocumented:
        lines.append(f"UNDOCUMENTED ({len(undocumented)}):")
        for u in undocumented:
            locs = "; ".join(f"{cl['file']}:{cl['line']}" for cl in u.code_locations)
            lines.append(f"  {u.from_state} -> {u.to_state}  {locs}  -- no model transition")
        lines.append("")

    named = [r for r in results if r.test]
    if named:
        lines.append("NAMED TESTS (presence only; not executed):")
        for r in named:
            lines.append(f"  {r.transition_id or r.event}: {r.test} — {r.test_status}")
        lines.append("")

    total = len(results)
    cov = len(covered)
    pct = (cov / total * 100) if total > 0 else 0
    lines.append(f"Summary: {cov} covered, {len(missing)} missing, {len(undocumented)} undocumented ({pct:.0f}% coverage)")

    return "\n".join(lines)


def derive_outcome(applicability: str, missing: int, undocumented: int) -> str:
    """The standard four-state gate outcome (#289): pass | findings |
    inapplicable | error.

    Derived, never stored — "failed to run" and "found nothing" must not be
    able to drift apart into two fields that disagree.
    """
    if applicability == "error":
        return "error"
    if applicability == "inapplicable":
        return "inapplicable"
    return "findings" if (missing or undocumented) else "pass"


def build_json(
    repo_path: str,
    all_entities: list[tuple[str, list[TransitionResult], list[UndocumentedResult]]],
    *,
    measured: dict | None = None,
    applicability: str = "applicable",
    errors: list[str] | None = None,
) -> dict:
    """Build the transition-map JSON."""
    entities = []
    total_model = 0
    total_covered = 0
    total_missing = 0
    total_undocumented = 0
    total_tests_missing = 0

    for entity_name, results, undocumented in all_entities:
        covered = [r for r in results if r.status == "covered"]
        missing = [r for r in results if r.status == "missing"]

        mapped = []
        for r in results:
            t = {
                "from": r.from_state,
                "to": r.to_state,
                "event": r.event,
                "status": r.status,
            }
            if r.transition_id:
                t["id"] = r.transition_id
            if r.test:
                t["test"] = r.test
                t["test_status"] = r.test_status
            if r.tickets:
                t["tickets"] = r.tickets
            if r.code_locations:
                t["code_locations"] = r.code_locations
            t["verified_at"] = datetime.now(timezone.utc).isoformat()
            mapped.append(t)

        undoc = []
        for u in undocumented:
            entry: dict[str, Any] = {"to": u.to_state}
            if u.from_state:
                entry["from"] = u.from_state
            if u.code_locations:
                entry["code_locations"] = u.code_locations
            undoc.append(entry)

        entity_doc: dict[str, Any] = {
            "name": entity_name,
            "transitions": mapped,
        }
        if undoc:
            entity_doc["undocumented"] = undoc
        entities.append(entity_doc)

        total_model += len(results)
        total_covered += len(covered)
        total_missing += len(missing)
        total_undocumented += len(undocumented)
        total_tests_missing += sum(r.test_status == "missing" for r in results)

    return {
        "entities": entities,
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo": repo_path,
        # #289: the standard outcome model. `applicability` is the raw state,
        # `outcome` the derived verdict, `measured` the denominator — so a
        # consumer can tell "the code implements none of these transitions"
        # from "the scanner read no code at all", which were the same document.
        "applicability": applicability,
        "outcome": derive_outcome(applicability, total_missing + total_tests_missing, total_undocumented),
        "measured": measured or {},
        "errors": errors or [],
        "summary": {
            "total_model_transitions": total_model,
            "covered": total_covered,
            "missing": total_missing,
            "undocumented": total_undocumented,
        },
    }


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def main() -> int:
    parser = argparse.ArgumentParser(description="Verify state machine transitions against source code")
    parser.add_argument("repo_path", help="Path to the target repository")
    parser.add_argument("model_files", nargs="+", help="State machine JSON file(s)")
    parser.add_argument("--ticket", help="Filter to transitions for a specific ticket (e.g., '#42')")
    parser.add_argument("--output", "-o", help="Write transition-map JSON to this file")
    parser.add_argument("--format", choices=["text", "json"], default="text", help="Output format")
    parser.add_argument(
        "--gate",
        action="store_true",
        help="Exit 1 when the verifier could not MEASURE (outcome: error) — a model file "
        "that cannot be loaded, or a scan that read zero source files. Honest findings "
        "(missing/undocumented transitions) stay report-only: this checker is advisory "
        "about coverage and blocking only about its own instrument (docs/gate-rollout.md).",
    )
    args = parser.parse_args()

    repo = Path(args.repo_path).resolve()
    if not repo.is_dir():
        print(f"Error: {repo} is not a directory", file=sys.stderr)
        return 2

    errors: list[str] = []

    all_entities = []
    models_loaded = 0
    machines = []
    for model_path_str in args.model_files:
        try:
            loaded = load_models(Path(model_path_str))
        except ModelLoadError as exc:
            errors.append(str(exc))
            print(f"Error: {exc}", file=sys.stderr)
            continue
        models_loaded += 1
        machines.extend(loaded)
    model_transitions_total = sum(len(m.transitions) for m in machines)

    print(f"Scanning {repo} for status assignments and SQL writes...", file=sys.stderr)
    code_matches, files_scanned, unreadable = _scan_sources(repo, machines)
    print(f"Found {len(code_matches)} status assignments in code "
          f"({files_scanned} source file(s) scanned)", file=sys.stderr)
    for u in unreadable:
        errors.append(f"could not read {u}")
    for machine in machines:
        entity = machine.entity
        print(f"Loaded model: {entity} ({len(machine.transitions)} transitions, "
              f"{len(machine.states)} states)", file=sys.stderr)
        results, undocumented = diff_transitions(
            entity, machine.transitions, code_matches, machine.states, args.ticket,
        )
        for result in results:
            if result.test:
                result.test_status = named_test_status(repo, result.test)
        all_entities.append((entity, results, undocumented))
        if args.format == "text":
            print(format_text(entity, results, undocumented))

    # #289 — the standard outcome model.
    #   error        — a named model could not be loaded, OR there are
    #                  transitions to look for and the scanner READ NOTHING.
    #                  An unsupported language (for example TypeScript) is
    #                  exactly this: every transition comes back MISSING at
    #                  "0% coverage", which is what a working scanner reports
    #                  for a repo that genuinely never implements them.
    #   inapplicable — models loaded, zero transitions declared: nothing to
    #                  verify. Honest absence, never an error.
    #   pass/findings — the comparison actually happened.
    if errors:
        applicability = "error"
    elif model_transitions_total == 0:
        applicability = "inapplicable"
    elif files_scanned == 0:
        applicability = "error"
        errors.append(
            f"scanned 0 source files under {repo} while {model_transitions_total} model "
            "transition(s) are declared — this scanner reads Go and Rust, so every 'MISSING' "
            "below is the absence of a measurement, not the absence of an implementation"
        )
    else:
        applicability = "applicable"

    measured = {
        "source_files_scanned": files_scanned,
        "unreadable_files": len(unreadable),
        "model_files_loaded": models_loaded,
        "model_files_requested": len(args.model_files),
        "model_transitions": model_transitions_total,
        "code_matches": len(code_matches),
        "unbound_status_writes": sum(not cm.entity for cm in code_matches),
    }

    doc = build_json(str(repo), all_entities, measured=measured,
                     applicability=applicability, errors=errors)

    if args.format == "text":
        print(f"\nMeasured: {files_scanned} source file(s) scanned, "
              f"{models_loaded}/{len(args.model_files)} model file(s) loaded, "
              f"{len(code_matches)} status assignment(s) found")
        print(f"OUTCOME: {doc['outcome'].upper()}")

    if args.output:
        with open(args.output, "w") as f:
            json.dump(doc, f, indent=2)
        print(f"Wrote transition-map to {args.output}", file=sys.stderr)
    if args.format == "json":
        print(json.dumps(doc, indent=2))

    if applicability == "error":
        # Loud in EVERY mode (docs/gate-rollout.md: report-only still prints
        # the outcome); blocking only under --gate.
        print(
            "verify_transitions: ERROR — the verifier could not complete its measurement "
            f"({files_scanned} source file(s) scanned, "
            f"{models_loaded}/{len(args.model_files)} model file(s) loaded). "
            "This transition map is an incomplete measurement, not a clean bill of "
            "health (chief-wiggum#289): " + "; ".join(errors),
            file=sys.stderr,
        )
        if args.gate:
            return 1
    elif applicability == "inapplicable":
        print(
            "verify_transitions: INAPPLICABLE — the model(s) declare zero transitions; "
            "nothing was verified (not a real pass)",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())
