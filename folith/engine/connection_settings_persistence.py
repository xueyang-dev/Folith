"""Persistence for the saved translation provider profile."""
from __future__ import annotations

from folith.engine import credential_file as _credential_file
from folith.engine._link import core as _c
from folith.storage import persistence_guard as _persistence_guard


def save_provider_config(provider, model, api_key, base_url=None, reviewer=None,
                         reasoning_effort=None, connections=None, connection_roles=None,
                         connection_models=None, connection_levels=None,
                         may_forward=None):
    """Persist the AI engine profile without overwriting on an unreadable file."""
    core = _c
    path = core.provider_config_path()
    existing = _persistence_guard.recover_existing_json_for_write(
        path, validate=lambda value: isinstance(value, dict))
    previous = {} if existing is _persistence_guard.MISSING else existing
    core._ensure_output_dir()
    normalized_base = core.normalize_openai_base_url(base_url) if base_url else ""
    normalized_reasoning = (str(reasoning_effort or "").strip().lower()
                            if str(reasoning_effort or "").strip().lower()
                            in core._REASONING_EFFORT_VALUES else "")
    cfg = {
        "provider": provider or "",
        "model": model or "",
        "api_key": api_key or "",
        "base_url": normalized_base,
        "reasoning_effort": normalized_reasoning,
    }
    if isinstance(reviewer, dict) and reviewer.get("provider") and reviewer.get("model"):
        cfg["reviewer"] = {
            "provider": reviewer.get("provider", ""),
            "model": reviewer.get("model", ""),
            "api_key": reviewer.get("api_key", ""),
            "base_url": core.normalize_openai_base_url(reviewer.get("base_url"))
            if reviewer.get("base_url") else "",
        }
        if reviewer.get("may_forward"):
            cfg["reviewer"]["may_forward"] = True
    if may_forward:
        cfg["may_forward"] = True
    cfg["connections"] = connections if connections is not None else previous.get("connections", [])
    cfg["connection_roles"] = (connection_roles if connection_roles is not None
                               else previous.get("connection_roles", {}))
    cfg["connection_models"] = (connection_models if connection_models is not None
                                else previous.get("connection_models", {}))
    cfg["connection_levels"] = (connection_levels if connection_levels is not None
                                else previous.get("connection_levels", {}))
    _credential_file.write_credential_json(path, cfg)
    return path
