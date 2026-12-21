# Research / outward-document worker contract

## Inputs supplied by the orchestrator

- Target repo and artifact path inside it; resolve checkout paths with `repo.py`
  and meta with `artifacts.py`.
- Research question, audience, authoritative sources, and delivery format.
- Actual run-output capture paths for any claims about test results.

## Required delivery

Write the research, report, tender response, facts file or briefing. Put a source
citation alongside each factual statement, on the same line (URLs, repo
`file:line` references, Markdown reference links, or declared `source:id`
descriptors). Capability assertions need repo evidence: a test, file or setting.
Separate illustrative assumptions from factual assertions. Do not invent a source
or add a citation just because it is topically related.

Run the graph before handing the artifact back:

```bash
"$CW_PY" "$CW_HOME/scripts/check_claims.py" --self-test
"$CW_PY" "$CW_HOME/scripts/check_claims.py" "$ARTIFACT" --repo "$TARGET_REPO"
```

Read the generated `claims.json` and `report.md` under resolved meta. Hand back
both paths and all verdict counts with their denominator. Put those counts at
the top of the delivery message; any ungrounded claim or pipeline error is an
explicit limitation. A report-only exit 0 is not a pass. The final artifact must
be the exact bytes checked: adding a status header to it afterwards requires a
new check. Keep the graph summary in the delivery message or companion report.

Before marking an outward document ready, run the same artifact with `--gate`
and require exit 0. Missing validation authority or a required model family
leaves it unready. Follow docs/claim-grounding.md and docs/gate-validation.md;
never bypass the gate or manufacture a validation record. Facts consumers use
`check_claims.load_grounded`, never the author's unchecked assertions.
