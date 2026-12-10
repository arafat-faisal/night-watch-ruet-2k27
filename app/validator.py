"""Stateless strict HTTP 400 validation (never mutates state or consumes seq)."""
from __future__ import annotations

import json
import re
from datetime import datetime, date
from typing import Any, Optional

from app.models import (
    AGE_BANDS,
    DECISIONS,
    ENTRY_MODES,
    EVENT_TYPES,
    FRAUD_REASONS,
    MONEY_TYPES,
    RAILS,
    SEGMENTS,
    VERDICTS,
    SessionState,
)

TS_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
DATE_REGEX = re.compile(r"^\d{4}-\d{2}-\d{2}$")


class ValidationError(Exception):
    def __init__(self, status: int, code: str, detail: str = "") -> None:
        super().__init__(f"{status} {code}: {detail}")
        self.status = status
        self.code = code
        self.detail = detail


def is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def is_strict_bool(v: Any) -> bool:
    return isinstance(v, bool)


def is_non_empty_str(v: Any) -> bool:
    return isinstance(v, str) and len(v) > 0


def canonical_json(obj: Any) -> str:
    """Strict canonical JSON preserving bool vs int distinction."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def canonical_event_payload(obj: dict[str, Any]) -> str:
    """Canonical JSON for idempotency comparison, excluding top-level received_at (duplicates may have different received_at)."""
    return canonical_json({k: v for k, v in obj.items() if k != "received_at"})


def parse_dhaka_ts(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not TS_REGEX.match(value):
        raise ValidationError(400, "INVALID_FIELD", f"{field_name} must be YYYY-MM-DDTHH:MM:SS+06:00")
    try:
        return datetime.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD", f"{field_name} invalid timestamp") from exc


def parse_iso_date(value: Any, field_name: str) -> date:
    if not isinstance(value, str) or not DATE_REGEX.match(value):
        raise ValidationError(400, "INVALID_FIELD", f"{field_name} must be YYYY-MM-DD")
    try:
        return date.fromisoformat(value)
    except ValueError as exc:
        raise ValidationError(400, "INVALID_FIELD", f"{field_name} invalid date") from exc


def _require_key(obj: dict[str, Any], key: str, allow_null: bool = False) -> Any:
    if key not in obj:
        raise ValidationError(400, "MISSING_FIELD", f"Missing required field: {key}")
    val = obj[key]
    if val is None and not allow_null:
        raise ValidationError(400, "MISSING_FIELD", f"Field {key} cannot be null")
    return val


def _require_str(obj: dict[str, Any], key: str, allow_empty: bool = False) -> str:
    val = _require_key(obj, key)
    if not isinstance(val, str) or (not allow_empty and len(val) == 0):
        raise ValidationError(400, "INVALID_FIELD", f"Field {key} must be a valid string")
    return val


def _require_int(obj: dict[str, Any], key: str, min_val: Optional[int] = None) -> int:
    val = _require_key(obj, key)
    if not is_strict_int(val):
        raise ValidationError(400, "INVALID_FIELD", f"Field {key} must be an integer")
    if min_val is not None and val < min_val:
        raise ValidationError(400, "INVALID_FIELD", f"Field {key} must be >= {min_val}")
    return val


def _require_dict(obj: dict[str, Any], key: str) -> dict[str, Any]:
    val = _require_key(obj, key)
    if not isinstance(val, dict):
        raise ValidationError(400, "INVALID_FIELD", f"Field {key} must be an object")
    return val


def _validate_customer(event: dict[str, Any]) -> None:
    cust = _require_dict(event, "customer")
    _require_str(cust, "id")
    seg = _require_str(cust, "segment")
    if seg not in SEGMENTS:
        raise ValidationError(400, "INVALID_FIELD", f"Unknown customer.segment: {seg}")
    age = _require_str(cust, "age_band")
    if age not in AGE_BANDS:
        raise ValidationError(400, "INVALID_FIELD", f"Unknown customer.age_band: {age}")
    _require_int(cust, "account_age_days", min_val=0)
    _require_int(cust, "last_active_days", min_val=0)
    _require_int(cust, "avg_monthly_out", min_val=0)
    _require_str(cust, "home_geo")


def _validate_optional_memo(event: dict[str, Any]) -> None:
    if "memo" in event and event["memo"] is not None:
        if not isinstance(event["memo"], str):
            raise ValidationError(400, "INVALID_FIELD", "memo must be a string or null")


def _validate_ruleset_structure(rules_obj: Any) -> None:
    if not isinstance(rules_obj, dict):
        raise ValidationError(400, "INVALID_FIELD", "rules must be an object")
    _require_str(rules_obj, "version")
    default = _require_dict(rules_obj, "default")
    d_dec = _require_str(default, "decision")
    if d_dec not in DECISIONS:
        raise ValidationError(400, "INVALID_FIELD", f"Invalid default.decision: {d_dec}")
    d_res = _require_str(default, "reason")
    if d_res not in FRAUD_REASONS:
        raise ValidationError(400, "INVALID_FIELD", f"Invalid default.reason: {d_res}")
    rules_list = _require_key(rules_obj, "rules")
    if not isinstance(rules_list, list):
        raise ValidationError(400, "INVALID_FIELD", "rules.rules must be an array")
    seen_rule_ids: set[str] = set()
    for idx, rule in enumerate(rules_list):
        if not isinstance(rule, dict):
            raise ValidationError(400, "INVALID_FIELD", f"rules[{idx}] must be an object")
        rid = _require_str(rule, "id")
        if rid in seen_rule_ids:
            raise ValidationError(400, "INVALID_FIELD", f"Duplicate rule id: {rid}")
        seen_rule_ids.add(rid)
        _require_int(rule, "priority")
        en = _require_key(rule, "enabled")
        if not is_strict_bool(en):
            raise ValidationError(400, "INVALID_FIELD", f"rules[{idx}].enabled must be boolean")
        _require_str(rule, "text")


def _no_duplicate_object_pairs_hook(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for k, v in pairs:
        if k in out:
            raise ValueError(f"Duplicate JSON object key: {k}")
        out[k] = v
    return out


def parse_json_body(raw_bytes: bytes) -> dict[str, Any]:
    try:
        parsed = json.loads(raw_bytes.decode("utf-8"), object_pairs_hook=_no_duplicate_object_pairs_hook)
    except Exception as exc:
        raise ValidationError(400, "MALFORMED_JSON", "Invalid JSON payload") from exc
    if not isinstance(parsed, dict):
        raise ValidationError(400, "MALFORMED_JSON", "JSON root must be an object")
    return parsed


def validate_event(event: dict[str, Any], sessions: dict[str, SessionState]) -> datetime:
    """Validate envelope, session existence, type-specific fields, and account existence.
    Returns parsed event ts datetime if valid; raises ValidationError(400, ...) otherwise.
    """
    session_id = _require_str(event, "session_id")
    seq = _require_int(event, "seq", min_val=1)
    etype = _require_str(event, "type")
    ts_raw = _require_key(event, "ts")
    rec_raw = _require_key(event, "received_at")
    ts_dt = parse_dhaka_ts(ts_raw, "ts")
    parse_dhaka_ts(rec_raw, "received_at")

    if etype not in EVENT_TYPES:
        raise ValidationError(400, "UNKNOWN_TYPE", f"Unknown event type: {etype}")

    session = sessions.get(session_id)
    if etype != "SESSION_START" and session is None:
        raise ValidationError(400, "UNKNOWN_SESSION", f"Unknown session_id: {session_id}")

    if etype == "SESSION_START":
        if seq != 1:
            raise ValidationError(400, "INVALID_FIELD", "SESSION_START must have seq == 1")
        cfg = _require_dict(event, "config")
        parse_dhaka_ts(_require_key(cfg, "night_start"), "config.night_start")
        parse_dhaka_ts(_require_key(cfg, "night_end"), "config.night_end")
        _require_int(cfg, "hold_capacity_per_hour", min_val=0)
        _require_int(cfg, "gap_timeout_ms", min_val=0)
        accounts = _require_key(cfg, "accounts")
        if not isinstance(accounts, list):
            raise ValidationError(400, "INVALID_FIELD", "config.accounts must be an array")
        seen_acc_ids: set[str] = set()
        for idx, acc in enumerate(accounts):
            if not isinstance(acc, dict):
                raise ValidationError(400, "INVALID_FIELD", f"config.accounts[{idx}] must be an object")
            aid = _require_str(acc, "account_id")
            if aid in seen_acc_ids:
                raise ValidationError(400, "INVALID_FIELD", f"Duplicate account_id: {aid}")
            seen_acc_ids.add(aid)
            _require_str(acc, "customer_id")
            _require_int(acc, "balance", min_val=0)
        _validate_ruleset_structure(_require_key(cfg, "rules"))

    elif etype == "SESSION_END":
        pass

    elif etype == "RULES_UPDATE":
        _validate_ruleset_structure(_require_key(event, "rules"))

    elif etype == "ANALYST_VERDICT":
        _require_int(event, "ref_seq", min_val=1)
        verdict = _require_str(event, "verdict")
        if verdict not in VERDICTS:
            raise ValidationError(400, "INVALID_FIELD", f"Invalid verdict: {verdict}")

    elif etype == "BENEFICIARY_ADD":
        _validate_customer(event)
        ben = _require_dict(event, "beneficiary")
        _require_str(ben, "account_id")
        _require_str(ben, "bank")
        _require_str(ben, "name", allow_empty=True)

    elif etype == "DEVICE_CHANGE":
        _validate_customer(event)
        _require_str(event, "old_device_id")
        _require_str(event, "new_device_id")

    elif etype == "LOGIN":
        _validate_customer(event)
        _require_str(event, "device_id")
        _require_str(event, "geo")
        suc = _require_key(event, "success")
        if not is_strict_bool(suc):
            raise ValidationError(400, "INVALID_FIELD", "LOGIN.success must be boolean")

    elif etype == "PASSWORD_RESET":
        _validate_customer(event)
        _require_str(event, "device_id")
        _require_str(event, "method")

    elif etype == "SIM_SWAP":
        _validate_customer(event)

    elif etype == "BILL_PAY":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "biller_category", allow_empty=True)
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")

    elif etype == "CARD_TXN":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "card_id")
        merch = _require_dict(event, "merchant")
        _require_str(merch, "id")
        _require_str(merch, "category", allow_empty=True)
        _require_str(merch, "country")
        em = _require_str(event, "entry_mode")
        if em not in ENTRY_MODES:
            raise ValidationError(400, "INVALID_FIELD", f"Invalid entry_mode: {em}")
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")

    elif etype == "MFS_CASHOUT":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "agent_id")
        _require_str(event, "geo")
        _validate_optional_memo(event)
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")

    elif etype == "REMITTANCE_IN":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "source_country")
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")

    elif etype == "SALARY_CREDIT":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        _require_str(event, "source", allow_empty=True)
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")

    elif etype == "TRANSFER":
        _validate_customer(event)
        acc_id = _require_str(event, "account_id")
        _require_int(event, "amount", min_val=1)
        rail = _require_str(event, "rail")
        if rail not in RAILS:
            raise ValidationError(400, "INVALID_FIELD", f"Invalid rail: {rail}")
        _require_str(event, "device_id")
        _require_str(event, "geo")
        cp = _require_dict(event, "counterparty")
        cp_acc = _require_str(cp, "account_id")
        _require_str(cp, "bank")
        _require_str(cp, "name", allow_empty=True)
        fs = _require_key(cp, "first_seen", allow_null=True)
        if fs is not None:
            parse_iso_date(fs, "counterparty.first_seen")
        _validate_optional_memo(event)
        if acc_id not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown account_id: {acc_id}")
        if rail == "INTERNAL" and cp_acc not in session.accounts:
            raise ValidationError(400, "UNKNOWN_ACCOUNT", f"Unknown INTERNAL counterparty.account_id: {cp_acc}")

    return ts_dt
