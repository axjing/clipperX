"""Canonical Chinese dialect and regional language registry helpers (stdlib only)."""
from __future__ import annotations

from functools import lru_cache
from typing import Any, Dict, List, Optional

from _common.io_guard import assets_dir, read_json


@lru_cache(maxsize=1)
def load_dialects() -> Dict[str, Dict[str, Any]]:
    data = read_json(assets_dir() / "dialects.json")
    return dict(data.get("dialects") or {})


def resolve_dialect(name_or_code: Optional[str]) -> Optional[Dict[str, Any]]:
    """Resolve a dialect alias (e.g. '粤语', 'yue', '四川话') to its canonical entry."""
    if not name_or_code or not str(name_or_code).strip():
        return None
    raw = str(name_or_code).strip()
    norm = raw.lower()
    table = load_dialects()
    if norm in table:
        entry = dict(table[norm])
        entry["code"] = norm
        return entry
    for code, spec in table.items():
        aliases = [str(a).lower() for a in (spec.get("aliases") or [])]
        if norm in aliases or norm in (str(spec.get("display_zh", "")).lower(), str(spec.get("display_en", "")).lower()):
            entry = dict(spec)
            entry["code"] = code
            return entry
    return None


def list_dialect_codes() -> List[str]:
    return sorted(load_dialects().keys())
