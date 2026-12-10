"""Declarative engine for all 8 built-in facts and 49 historical features."""
from __future__ import annotations

from datetime import date, datetime
from typing import Any, Optional

from app.compiler.keyword_registry import (
    BUILTIN_FACT_KEYWORDS,
    FEATURE_SPECS,
    FeatureSpec,
)
from app.models import MONEY_OUT_TYPES, HistoryEvent, SessionState

MISSING = object()


def get_nested(obj: dict[str, Any], path: tuple[str, ...]) -> Any:
    """Resolve dotted path inside event payload. Returns MISSING if absent or null."""
    curr: Any = obj
    for part in path:
        if not isinstance(curr, dict) or part not in curr:
            return MISSING
        curr = curr[part]
    if curr is None:
        return MISSING
    return curr


def get_event_field(payload: dict[str, Any], keyword: str) -> Any:
    """Resolve event.<path> keyword; returns MISSING if absent/null."""
    if not keyword.startswith("event."):
        return MISSING
    parts = tuple(keyword[len("event."):].split("."))
    return get_nested(payload, parts)


def _passes_filter(payload: dict[str, Any], filter_kind: Optional[str]) -> bool:
    if filter_kind is None:
        return True
    if filter_kind == "login_fail":
        return payload.get("success") is False
    if filter_kind == "login_ok":
        return payload.get("success") is True
    if filter_kind == "amt_gte_10000":
        amt = payload.get("amount")
        return isinstance(amt, int) and not isinstance(amt, bool) and amt >= 10000
    if filter_kind == "amt_lte_100":
        amt = payload.get("amount")
        return isinstance(amt, int) and not isinstance(amt, bool) and amt <= 100
    if filter_kind == "cp_new":
        cp = payload.get("counterparty")
        if not isinstance(cp, dict):
            return True
        return cp.get("first_seen") is None
    return False


def compute_builtin_fact(
    name: str,
    event_payload: dict[str, Any],
    ts_dt: datetime,
    ts_epoch: int,
    session: SessionState,
) -> Any:
    """Compute one of the 8 built-in facts. Returns None if missing."""
    etype = event_payload.get("type")

    if name == "account.balance":
        if etype not in MONEY_OUT_TYPES:
            return None
        acc = session.accounts.get(event_payload["account_id"])
        return acc.balance if acc is not None else None

    if name == "txn.hour":
        if etype not in MONEY_OUT_TYPES:
            return None
        return ts_dt.hour

    if name == "txn.geo_is_home":
        if etype not in MONEY_OUT_TYPES:
            return None
        if "geo" not in event_payload or event_payload["geo"] is None:
            return None
        cust = event_payload.get("customer") or {}
        home_geo = cust.get("home_geo")
        if home_geo is None:
            return None
        return event_payload["geo"] == home_geo

    if name == "txn.amount_pct_of_monthly_avg":
        if etype not in MONEY_OUT_TYPES:
            return None
        amount = event_payload["amount"]
        avg_out = event_payload["customer"]["avg_monthly_out"]
        return (amount * 100) // max(1, avg_out)

    if name == "counterparty.is_new":
        if etype != "TRANSFER":
            return None
        cp = event_payload.get("counterparty") or {}
        return cp.get("first_seen") is None

    if name == "counterparty.first_seen_days":
        if etype != "TRANSFER":
            return None
        cp = event_payload.get("counterparty") or {}
        fs = cp.get("first_seen")
        if fs is None:
            return None
        fs_date = date.fromisoformat(fs)
        return (ts_dt.date() - fs_date).days

    if name == "counterparty.confirmed_fraud":
        if etype != "TRANSFER":
            return None
        cp = event_payload.get("counterparty") or {}
        cp_acc = cp.get("account_id")
        if cp_acc is None:
            return None
        return cp_acc in session.confirmed_fraud_payees

    if name == "counterparty.mins_since_beneficiary_add":
        if etype != "TRANSFER":
            return None
        cp_acc = (event_payload.get("counterparty") or {}).get("account_id")
        cust_id = (event_payload.get("customer") or {}).get("id")
        if cp_acc is None or cust_id is None:
            return None
        best_past: Optional[HistoryEvent] = None
        for past in session.history:
            if past.event_type != "BENEFICIARY_ADD":
                continue
            p_cust = (past.payload.get("customer") or {}).get("id")
            p_ben = (past.payload.get("beneficiary") or {}).get("account_id")
            if p_cust == cust_id and p_ben == cp_acc:
                if best_past is None or (past.ts_epoch, past.seq) > (best_past.ts_epoch, best_past.seq):
                    best_past = past
        if best_past is None:
            return None
        return (ts_epoch - best_past.ts_epoch) // 60

    return None


def compute_feature(
    spec: FeatureSpec,
    event_payload: dict[str, Any],
    ts_epoch: int,
    session: SessionState,
) -> Any:
    """Compute a single f.* historical feature. Returns None when missing."""
    curr_key = get_nested(event_payload, spec.key_path)
    if curr_key is MISSING:
        return None

    if spec.agg in ("mins_since", "latest_field"):
        # Select matching historical event with greatest (ts_epoch, seq)
        best_past: Optional[HistoryEvent] = None
        for past in session.history:
            if past.event_type not in spec.event_types:
                continue
            p_key = get_nested(past.payload, spec.key_path)
            if p_key is MISSING or type(p_key) is not type(curr_key) or p_key != curr_key:
                continue
            if not _passes_filter(past.payload, spec.filter_kind):
                continue
            if best_past is None or (past.ts_epoch, past.seq) > (best_past.ts_epoch, best_past.seq):
                best_past = past
        if best_past is None:
            return None
        if spec.agg == "mins_since":
            return (ts_epoch - best_past.ts_epoch) // 60
        assert spec.value_path is not None
        val = get_nested(best_past.payload, spec.value_path)
        return None if val is MISSING else val

    assert spec.window_mins is not None
    window_start = ts_epoch - (spec.window_mins * 60)

    candidates: list[dict[str, Any]] = []
    # Scan full history without assuming strict timestamp monotonicity across seq
    for past in session.history:
        if past.ts_epoch < window_start or past.ts_epoch > ts_epoch:
            continue
        if past.event_type not in spec.event_types:
            continue
        p_key = get_nested(past.payload, spec.key_path)
        if p_key is MISSING or type(p_key) is not type(curr_key) or p_key != curr_key:
            continue
        if not _passes_filter(past.payload, spec.filter_kind):
            continue
        candidates.append(past.payload)

    if spec.include_current:
        if (
            event_payload.get("type") in spec.event_types
            and _passes_filter(event_payload, spec.filter_kind)
        ):
            candidates.append(event_payload)

    if spec.agg == "count":
        return len(candidates)

    if spec.agg == "sum":
        assert spec.value_path is not None
        total = 0
        for item in candidates:
            val = get_nested(item, spec.value_path)
            if val is not MISSING and isinstance(val, int) and not isinstance(val, bool):
                total += val
        return total

    if spec.agg == "max":
        assert spec.value_path is not None
        vals: list[int] = []
        for item in candidates:
            val = get_nested(item, spec.value_path)
            if val is not MISSING and isinstance(val, int) and not isinstance(val, bool):
                vals.append(val)
        return max(vals) if vals else None

    if spec.agg == "distinct":
        assert spec.value_path is not None
        seen: set[tuple[str, Any]] = set()
        for item in candidates:
            val = get_nested(item, spec.value_path)
            if val is not MISSING:
                seen.add((type(val).__name__, val))
        return len(seen)

    return None


def compute_all_referenced_facts(
    fact_names: set[str],
    event_payload: dict[str, Any],
    ts_dt: datetime,
    ts_epoch: int,
    session: SessionState,
) -> dict[str, Any]:
    """Compute all built-in facts and features referenced by enabled rules in the live ruleset."""
    result: dict[str, Any] = {}
    for name in sorted(fact_names):
        if name in BUILTIN_FACT_KEYWORDS:
            result[name] = compute_builtin_fact(name, event_payload, ts_dt, ts_epoch, session)
        elif name in FEATURE_SPECS:
            result[name] = compute_feature(FEATURE_SPECS[name], event_payload, ts_epoch, session)
    return result
