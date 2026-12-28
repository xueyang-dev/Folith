# Capability Rubric Eval (#975)

Developer-tool format and scorers for measuring translator-judgment capabilities.
The repository stores only the contract, scripts and synthetic samples; real
documents, candidate translations and judge transcripts stay under the ignored
`eval/results/` tree.

## Capability slices

The issue's scope names seven capability slices, while its acceptance bullet
mentions nine classes. This slice implements the **seven named capability
slices** (pending correction in the issue discussion):

1. 语境分译 `contextual_sense`
2. 术语溯源与构词明示 `terminology_traceability`
3. 句法重组与主语保持 `syntax_subject`
4. 对照与限定逻辑 `contrast_limitation`
5. 跨段意象呼应 `cross_paragraph_imagery`
6. 互文与引述归属 `intertextual_attribution`
7. 情态强度与评价立场 `modality_stance`

Failures are attributed to the issue's four buckets:
`initial_translation_solvable` (初译可解), `needs_context_decision` (需语境决策),
`needs_post_translation_review` (需译后回查), `needs_deep_semantic_review`
(需深层语义审校). Items and rubric criteria may carry the expected bucket; a
failed item without one is conservatively recorded as
`needs_deep_semantic_review`.

## Contract and scripts

- `schema.json`: JSON Schema for `capability-eval-v1` items.
- `contract.py`: dependency-free loader/validator for JSON or JSONL item files.
  `deterministic` assertions support `term_set` (term sets), `determiner`
  (limiting/hedging words), `quotes` (allowed/forbidden quote pairs and quoted
  content) and `entity` (proper-name/entity renderings). Every assertion accepts
  a list of allowed renderings so multiple valid translations pass; forbidden
  renderings fail. Latin-letter terms match on word boundaries (so `Ann` does
  not match `annual`) while CJK terms keep substring matching; a forbidden hit
  is ignored only when it lies completely inside one single allowed rendering
  (for example `智能体` inside `人工智能体`), not across two adjacent allowed
  renderings; a standalone occurrence still fails. Run numbering recognizes only
  the canonical `run_index` key (there are no alias keys); the loader keeps
  every run, rejects duplicate `(item_id, run_index)` rows through the same
  normalizer used by the scorer, and returns a single entry for one run or a
  list ordered by run number for repeated runs.
- `deterministic.py`: deterministic assertion scorer.
- `judges.py`: two-judge structured rubric scorer. Judges must be two distinct
  vendors (`validate_judge_specs`), see only source/context/hypothesis/rubric
  (never the item's experiment group/provenance), return per-criterion verdicts
  with exact citations, and any malformed response, missing/unknown citation,
  exception or timeout becomes a structured judge failure rather than a pass.
  The overall verdict must agree with the required criteria: `pass` with a
  failed required criterion, or `fail` when every required criterion passes
  (even if only an optional criterion failed), is a judge failure. When an item
  has no required criteria at all, every criterion governs the overall verdict.
  No provider is called on import or by default; a transport callable is
  injected by the caller/E3 runner and receives `run_index` explicitly when its
  signature accepts it.
- `scorer.py`: combines deterministic + rubric results and aggregates pass
  rates by capability and failure attribution. Missing translations
  (`missing_translation`) and judge call/response failures (`judge_failed`)
  are counted separately in totals and excluded from the pass-rate denominator
  and the four attribution buckets. Two-judge results and deterministic-only
  results are reported under separate `two_judge` and `deterministic_only`
  rates (top-level `pass_rate` is the two-judge rate only). A result file holds
  exactly one experiment group; do not mix groups in one file. Top-level
  `total` is the number of scored runs (rows), not the number of items, and
  `item_total` is the distinct item count. The summary has one canonical
  `two_judge` block and one `item_consistency` mapping (no duplicate alias
  keys). Per-item consistency counts only evaluated two-judge runs:
  `evaluated_runs` is the number of completed two-judge verdicts, `passed_runs`
  and `failed_runs` cover only those runs, and missing translations, judge
  failures and deterministic-only runs are listed separately without affecting
  consistency. `complete` is `evaluated_runs >= expected_runs` (default 3;
  configurable through the `expected_runs` argument or CLI `--expected-runs`),
  and `inconsistent_items` lists only items whose evaluated runs disagree.
- `run.py`: offline CLI:
  ```bash
  python eval/capability/run.py validate \
      --items eval/capability/fixtures/synthetic_items.jsonl
  python eval/capability/run.py score \
      --items eval/capability/fixtures/synthetic_items.jsonl \
      --hypotheses eval/capability/fixtures/synthetic_hypotheses.jsonl \
      --judge-responses eval/capability/fixtures/synthetic_judge_responses.json
  ```
  Without `--judge-responses` scoring runs deterministic checks only and marks
  the rubric `not_run` (never a two-judge pass). Replay responses are synthetic
  fixtures for offline testing, not model output captured from a provider;
  they may be keyed per item or nested by `run_index`, and replay never lets two
  runs with the same source/hypothesis overwrite each other.
- `fixtures/`: invented synthetic items covering all seven slices and all four
  failure attributions, plus valid candidate hypotheses and replay judge
  responses. No real or copyrighted source text belongs here.

This slice does not modify `eval/config.py`, `eval/run_ab.py` or the A/B/C/D
pipeline. The current-baseline E3 run and live judge transport are separate
tasks.
