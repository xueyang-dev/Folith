# Review routing HIR / miss-rate measurement (#475)

**Fixture-only measurement — not an acceptance claim.** No real MQM labels, full Bench or 0.8.x baseline are available offline.

## Fixture

- Dataset: `eval/review_evidence` — 18 synthetic segments (12 with serious errors, 12 annotated serious errors, 6 clean controls).
- dataset sha256: `a9ef2c2cd1ac9004…`; annotation sha256: `b554af132ac3afe2…`
- Human MQM major-or-worse labels present: **False**.
- Definitions: serious_error = annotated serious error in eval/review_evidence/samples.jsonl; synthetic, not human MQM major-or-worse labels; miss_rate = annotated serious errors on segments routed to low_risk / all annotated serious errors; hir_proxy = must_review + spot_check segments / total segments; a queue-level proxy because the offline fixture has no human click/decision log; spot_sampling = every final low_risk segment is in the spot-sample pool (#1017); ceil(10% of pool), at least one, seeded by job id; zero_miss_objective = serious_missed == 0 (surrogate for zero misses of MQM major-or-worse errors; MQM labels are not available).

## Current routing arms

| arm | queue counts (must/spot/low) | serious missed | miss rate | human reviews (proxy) | HIR proxy |
| --- | --- | --- | --- | --- | --- |
| always | 12/1/5 | 0/12 | 0.0 | 13/18 | 0.7222 |
| risk_selective | 9/1/8 | 3/12 | 0.25 | 10/18 | 0.5556 |

## Calibration sweep (fixture only; no production default changed)

- **always**: 22 zero-miss grid cells; best zero-miss by proxy HIR = threshold=0.32, spot=0.1, HIR=0.7222, missed=0
- **risk_selective**: 0 zero-miss grid cells; best zero-miss by proxy HIR = none

## Acceptance status (#475)

- acceptance_claimed: **False**
- Zero misses of MQM major-or-worse: **not_measurable** — the available fixture has synthetic serious_errors only; no human-annotated MQM major-or-worse labels exist
- Same miss rate, HIR >=30% lower than 0.8.x: **not_measurable** — no historical 0.8.x HIR baseline and no labeled Bench are available in this offline fixture

### Gaps

- No real MQM-labeled Bench (>=300 human-annotated segments, #465) or full release Bench (#467) is available offline.
- The 18-segment eval/review_evidence fixture is synthetic and agent-authored; its numbers are fixture results, not quality conclusions.
- No executable 0.8.x baseline HIR is available on the same Bench; the >=30% lower HIR acceptance cannot be measured or claimed.
- Zero misses of MQM major-or-worse errors cannot be measured without MQM labels; the synthetic risk_selective arm misses 3/12 serious errors (omission/mistranslation) with no deterministic signal.

### Limits

- Offline only: scripted translation/reviewer provider, no real model calls, no network.
- HIR is a queue-level proxy (must_review + spot_check segments), not real human clicks/decisions.
- The calibration grid is measured on the synthetic fixture; no production threshold or spot rate is changed by this report.
