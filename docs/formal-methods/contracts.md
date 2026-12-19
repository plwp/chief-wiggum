# Contract defaults and recorded decisions

Fields in `contracts.json` can declare a `default` containing any JSON value:

```json
{
  "entities": [{
    "name": "Policy",
    "fields": [{
      "name": "freshness_limit_seconds",
      "type": "integer",
      "default": 86400,
      "derived_from": [{
        "type": "decision",
        "ref": "adr.md#ADR-18",
        "description": "Recorded freshness limit"
      }]
    }]
  }]
}
```

An omitted `default` declares no default; `"default": null` declares an explicit
null. Zero, false, empty strings, arrays and objects are preserved. Validation
accepts the declaration without filling in application data or interpreting the
field's free-form `type` string.

`decision` provenance cites a recorded decision, such as an ADR. It is accepted
wherever `derived_from` is supported, including fields, operations and conditions.
The other formal model schemas accept it too, keeping their shared provenance
definition consistent.

The generators expose these declarations in each view:

- Human view: a Default column and recorded decisions with source JSON pointers.
- Python deal and guard templates: `FIELD_DEFAULTS[entity_name][field_name]`
  and `DECISION_SOURCES[pointer]`. A guard expression can reference, for example,
  `FIELD_DEFAULTS["Policy"]["freshness_limit_seconds"]`.
- Go guard templates: `FieldDefaultsJSON` and `DecisionSourcesJSON`, JSON strings
  carrying the same mappings for the implementation to decode.
- Test view: field default checks and recorded decision references.

Decision pointers identify the contract node carrying the citation, for example
`/entities/0/fields/0`; the empty pointer identifies the document root. Their
values retain the full provenance entries, including descriptions. Objects
inside a default are data and are never treated as contract provenance.

These declarations do not automatically mutate requests. Guard expressions and
application code choose where to apply or assert a default. Models without
defaults or recorded decisions retain their existing generated output.
