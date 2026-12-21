# Language Support Matrix

Generated from `config/languages.json` by `scripts/render_languages_doc.py` (#162) — do not hand-edit this file; edit the config and re-run the script (wired into `/update`).

Consumed by `check_deps.py` (`--list-languages`, the `language-tier-1` dependency profile) and by `scripts/emitters/` (the per-language emitter fallback chain: language-specific emitter -> generic regex tier -> skip-with-warning). See `docs/single-writer.md` / `docs/traceability.md` for what the emitters feed.

## Languages

| Language | Tier | Status | Extensions | LSP | Emitters | Test parser | Extractor | func_regex |
|---|---|---|---|---|---|---|---|---|
| go | 1 | supported | `.go` | gopls | writer, trace | go test -json / gotestsum JUnit XML (scripts/ratchet.py) | go_mongo (scripts/extractors/go_mongo.py, stitch-audit) | yes |
| python | 1 | supported | `.py` | pyright | writer, trace | pytest --junitxml (JUnit XML, scripts/ratchet.py) | — | yes |
| typescript | 1 | supported | `.ts`, `.tsx`, `.js`, `.jsx` | — | writer, trace | jest/vitest JUnit reporter | typescript (scripts/extractors/typescript.py, stitch-audit) | yes |
| csharp | 2 | partial: scanned + measured, no dedicated emitter/LSP | `.cs` | — | generic | dotnet test --logger trx (TRX results dir, scripts/ratchet.py `trx` parser) + .sln/.csproj autodetect | — | yes |
| rust | designed | designed, unbuilt | `.rs` | rust-analyzer | — | cargo nextest (JUnit XML) + Cargo.toml autodetect | — | no |

## Generic regex tier

Extensions with no dedicated per-language emitter module, scanned by the generic (language-agnostic) regex tier (`scripts/emitters/generic.py`) — the pre-#162 behavior of `check_single_writer.py` / `check_traceability.py`:

`.cs`, `.java`, `.rb`, `.rs`

## Recognized-but-unsupported extensions

Encountering one of these during a full-repo scan is NEVER a silent skip — `check_single_writer.py` / `check_traceability.py` surface an explicit coverage warning (`unsupported_extension_counts`) in both `--gate` and plain (query) output:

`.c`, `.cc`, `.clj`, `.cljs`, `.cpp`, `.dart`, `.erl`, `.ex`, `.exs`, `.groovy`, `.h`, `.hpp`, `.hs`, `.jl`, `.kt`, `.kts`, `.lua`, `.m`, `.mm`, `.php`, `.pl`, `.r`, `.scala`, `.swift`

### Tier decision: `.lua` (chief-wiggum#413)

**Decision: retain recognized-but-unsupported.** The generic regex tier fails a clean Lua corpus; standalone `.lua` files continue to produce an explicit coverage warning, and a field whose only writer is in one remains `blind`. Inline Lua in a scanned host file keeps its existing Redis write detection (chief-wiggum#377).

The external-link fixture coupling is already removed: those tests use the fictional `.cwnolang` extension. It is no longer a reason to hold Lua back. The measured emitter behavior is the reason.

Evidence: `tests/fixtures/lua_tier_clean` contains four Lua files and one Go observer with no writes, plus three controlled fields. Each field has exactly one sanctioned write in `write/writer.lua`. The corpus is synthetic and clean by construction; it is a rejection probe, not validation on a shipped Lua application. [Reproduction and per-site results](../tests/fixtures/lua_tier_clean/README.md).

| Measurement | Current unsupported tier | Generic-tier candidate |
|---|---|---|
| Source files scanned | 1 | 5 |
| Controlled fields | 3 | 3 |
| Actual writers detected | 0 | 2 of 3 |
| False violations on clean code | 0 | 4 |
| Blind fields | 3 | 1 |
| Outcome | blind | findings |

The candidate treats code inside **long comments** (`--[[...]]`, `--[=[...]=]`) and **long strings** (`[[...]]`) as writes. It also counts `redis.call('HGET', ...)` as a writer through the generic mutation-context path, and misses `record["bracket_field"] = ARGV[1]`. A lower blind count would therefore hide incomplete coverage while adding false blockers.

Reconsider promotion after these lexical, read/write and literal assignment gaps are addressed, then measure a shipped Lua corpus and re-derive `check_single_writer`'s validation record with `gate_validation_designer.py revalidate check_single_writer` (see `docs/gate-rollout.md` and `docs/gate-validation.md`). This decision changes no scanned population or scanner behavior, so the existing validation record is unchanged.

## Partially supported (tier 2)

These languages ARE scanned and measured — the quality/debt population, clone detection and the ratchet pass-set all see them — but no dedicated emitter module or LSP exists, so write-site/trace facts come from the generic regex tier. Listed here with exactly what is still missing for tier 1.

### Csharp

Trigger: first .NET target repo adopted (#259)

Missing for tier 1:

- a C#/Roslyn LSP entry in scripts/chief_wiggum/lsp.py SERVERS (csharp-ls or Microsoft.CodeAnalysis.LanguageServer)
- a C#-specific write-site emitter under scripts/emitters/ (property setters, object initializers, EF Core / Dapper write calls)
- cognitive-complexity tooling for C# in scripts/quality/complexity.py (lizard already supplies cyclomatic)

Tier 2 means MEASURED, not fully emitted: .cs enters the quality/debt population (scripts/quality/complexity.py EXT_LANG), jscpd clone detection, the ratchet pass-set via the TRX parser, and write-site/trace facts via the generic regex tier with a real C# method regex behind enclosing-symbol resolution (CS_FUNC_RE). What tier 1 would add is a dedicated emitter module (C#-aware write shapes), an LSP, and a dead-code tier. Added because a 12,551-file .NET monolith adopted with an EMPTY ratchet baseline and a 0-item debt inventory that both rendered as passes (#259).


## Designed, unbuilt slots

### Rust

Trigger: first real Rust target repo

Requires when triggered:

- rust-analyzer entry in scripts/chief_wiggum/lsp.py SERVERS
- cargo nextest JUnit XML output + Cargo.toml autodetect wired into scripts/ratchet.py's test-result parser
- fn regex for enclosing-symbol resolution (scripts/chief_wiggum/write_emission.py _enclosing_symbol)
- writer patterns for struct literals + sqlx macros (a Rust-specific write-site emitter under scripts/emitters/)

The .rs extension is already scanned today by the generic regex tier (see generic_tier below) — write-site/trace-annotation facts ARE emitted for Rust files, just without a dedicated func_regex for enclosing-symbol resolution. 'designed, unbuilt' means the TIER-1 emitter (rust-analyzer + cargo nextest + fn regex + sqlx-aware writer patterns) is not built, not that Rust is unscanned.
