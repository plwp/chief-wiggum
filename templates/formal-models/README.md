# Formal model templates

Files ending in `-schema.json` are JSON Schemas. `tim-registry.json` is the
Traceability Information Model's data registry, consumed by
`scripts/check_traceability.py`; it is not a schema. The former names
`tim-schema.json` and `gap-classification.json` were replaced by
`tim-registry.json` and `gap-classification-schema.json` respectively (#347).
Update explicit `--schema` paths and local copies to the new names.

Stable IDs accept mixed-case slugs, as the scanners and architecture/system
schemas already do. The TIM registry uses the same grammar; consumers
canonicalise IDs at ingestion through `chief_wiggum.trace_ids.canonical_id()`.

Schemas remain standalone single-file stamps. Embedding `provenance` and
`asm_ref` avoids requiring a sibling file or network schema resolution in a
target repository. `tests/test_formal_model_shared_defs.py` enforces equality
across the six provenance definitions and two assumption-reference definitions.
Update all copies together. UI provenance deliberately substitutes `screenshot`
for `api_doc`; the test permits only that variant. This closes #347's shared
definitions finding by retaining embedded definitions with enforced drift
checks, rather than introducing external `$ref` dependencies.
