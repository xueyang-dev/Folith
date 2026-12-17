"""External metric/judge interfaces for #466 — documentation only.

None of these models is downloaded, installed or called by the offline
small-sample Bench or by any test.  They remain interfaces for a later
developer-tool slice:

* **MetricX** (reference-based): per-segment ``(source, hypothesis, reference)``
  -> score/error, aggregated to a system score.  Requires a downloaded model
  and release references; unavailable offline.
* **CometKiwi** (reference-free QE): per-segment ``(source, hypothesis)`` ->
  quality score.  Requires a downloaded model; unavailable offline.
* **Cross-family LLM judge** (MQM): a model from a different family than the
  translator labels error spans and severities (e.g. minor/major/critical).
  Its per-segment labels are compared with human MQM labels for agreement
  (exact/severity/span); requires a real API call and human MQM annotation and
  is unavailable offline.

The offline Bench therefore records only deterministic proxies: term
adherence, cross-chapter name consistency, format integrity, zero-provider
cost and local replay time/noise.  These are not substitutes for MetricX,
CometKiwi or human-calibrated MQM judging.
"""
from __future__ import annotations

from typing import Any, Dict

INTERFACES: Dict[str, Dict[str, Any]] = {
    "MetricX": {
        "kind": "reference_based",
        "inputs": ["source", "hypothesis", "reference"],
        "output": "segment_scores+system_score",
        "model_required": True,
        "available_offline": False,
        "reason": "requires a downloaded MetricX model and reference set",
    },
    "CometKiwi": {
        "kind": "reference_free_qe",
        "inputs": ["source", "hypothesis"],
        "output": "segment_score+system_score",
        "model_required": True,
        "available_offline": False,
        "reason": "requires a downloaded CometKiwi model",
    },
    "cross_family_llm_judge": {
        "kind": "llm_mqm_judge",
        "inputs": ["source", "hypothesis", "human_mqm_labels"],
        "output": "error_spans+severity+agreement",
        "model_required": True,
        "requires_different_model_family": True,
        "available_offline": False,
        "reason": "requires a real API call and human MQM annotations",
    },
}
