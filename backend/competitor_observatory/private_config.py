"""Operator-owned source configuration. Never bundle live merchant data here."""
from __future__ import annotations

import json
import os
from copy import deepcopy
from pathlib import Path
from typing import Any


def load_private_config(path: str | Path | None = None) -> dict[str, Any]:
    """Load explicitly configured external JSON, or fail closed with no sources.

    No network requests or data writes occur on import. This is intentionally
    separate from accounting settings and from the application environment file.
    """
    selected = path if path is not None else os.getenv("COMPETITOR_OBSERVATORY_CONFIG")
    if not selected:
        return {"version": 1, "profiles": [], "timezone": "Asia/Riyadh", "schedule_times": []}
    configured = Path(selected).expanduser()
    if not configured.is_absolute():
        raise ValueError("observatory_config_requires_external_absolute_path")
    configured = configured.resolve()
    checkout = Path(__file__).resolve().parents[2]
    if configured == checkout or checkout in configured.parents:
        raise ValueError("observatory_config_must_be_outside_repository")
    if configured.stat().st_size > 256_000:
        raise ValueError("observatory_config_too_large")
    return validate_private_config(json.loads(configured.read_text(encoding="utf-8-sig")))


def validate_private_config(data: Any) -> dict[str, Any]:
    """Validate an already-loaded configuration without I/O or starting workers.

    File loading still enforces its external absolute-path boundary before this
    shared validator. Database-backed settings use the same validation rules.
    """
    if not isinstance(data, dict) or data.get("version") != 1:
        raise ValueError("observatory_config_version_unsupported")
    if not isinstance(data.get("profiles"), list) or len(data["profiles"]) > 30:
        raise ValueError("observatory_config_profiles_invalid")
    if data.get("timezone", "Asia/Riyadh") != "Asia/Riyadh":
        raise ValueError("observatory_timezone_invalid")
    times = data.get("schedule_times", [])
    if not isinstance(times, list) or len(times) > 2:
        raise ValueError("observatory_schedule_invalid")
    import re
    if any(not isinstance(t, str) or not re.fullmatch(r"(?:[01]\d|2[0-3]):[0-5]\d", t) for t in times):
        raise ValueError("observatory_schedule_invalid")
    if len(times) != len(set(times)):
        raise ValueError("observatory_schedule_invalid")
    profile_ids: set[str] = set()
    for profile in data["profiles"]:
        if not isinstance(profile, dict):
            raise ValueError("observatory_profile_invalid")
        pid = profile.get("id")
        if not isinstance(pid, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", pid) or pid in profile_ids:
            raise ValueError("observatory_profile_id_invalid")
        profile_ids.add(pid)
        if not isinstance(profile.get("host"), str) or not profile.get("allowed_hosts"):
            raise ValueError("observatory_profile_hosts_invalid")
        if not isinstance(profile.get("list_paths"), list) or not profile["list_paths"]:
            raise ValueError("observatory_profile_paths_invalid")
        if any(not isinstance(pattern, str) or len(pattern) > 500 for pattern in profile["list_paths"]):
            raise ValueError("observatory_profile_paths_invalid")
        for pattern in profile["list_paths"]:
            try:
                re.compile(pattern)
            except re.error:
                raise ValueError("observatory_profile_paths_invalid") from None
        retained = profile.get("max_retained_cards", 0)
        if (not isinstance(retained, int) or isinstance(retained, bool)
                or retained != 0 and not 30 <= retained <= 500):
            raise ValueError("observatory_retention_limit_invalid")
    return deepcopy({**data, "timezone": "Asia/Riyadh", "schedule_times": times})
