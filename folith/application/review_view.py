"""Review view construction with task identity attached (C-46)."""
from __future__ import annotations

from typing import Any

from folith import workbench_view


def review_workbench_view(projection: Any, job_id: str) -> dict:
    risk = []
    view = workbench_view.review_workbench_view(projection, risk_report_out=risk)
    view["job_id"] = job_id
    view["_risk_report"] = risk[0] if risk else None
    return view
