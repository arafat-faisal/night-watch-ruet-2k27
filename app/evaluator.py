"""Strict-typed AST rule engine following Rule Language §1.3–1.5."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from typing import Any

from app.compiler.keyword_registry import ALL_KNOWN_KEYWORDS, EVENT_FIELD_KEYWORDS
from app.features import MISSING, get_event_field
from app.models import CompiledRuleset

SEVERITY = {"APPROVE": 1, "HOLD": 2, "DECLINE": 3}


def _is_strict_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _strict_equals(a: Any, b: Any) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return type(a) is type(b) and a == b
    if _is_strict_number(a) and _is_strict_number(b):
        return a == b
    if type(a) is not type(b):
        return False
    return a == b


def _normalize_text(s: str) -> str:
    return unicodedata.normalize("NFC", s).lower()


def _resolve_fact(
    fact_name: str,
    event_payload: dict[str, Any],
    computed_facts: dict[str, Any],
) -> Any:
    if fact_name not in ALL_KNOWN_KEYWORDS:
        return MISSING
    if fact_name in EVENT_FIELD_KEYWORDS:
        return get_event_field(event_payload, fact_name)
    val = computed_facts.get(fact_name, None)
    return MISSING if val is None else val


def eval_condition(
    cond: dict[str, Any],
    event_payload: dict[str, Any],
    computed_facts: dict[str, Any],
) -> bool:
    if "all" in cond:
        return all(eval_condition(c, event_payload, computed_facts) for c in cond["all"])
    if "any" in cond:
        return any(eval_condition(c, event_payload, computed_facts) for c in cond["any"])
    if "not" in cond:
        return not eval_condition(cond["not"], event_payload, computed_facts)

    fact_name = cond["fact"]
    op = cond["op"]
    val = _resolve_fact(fact_name, event_payload, computed_facts)

    if op == "is_missing":
        return val is MISSING

    # For every operator except is_missing, missing/null fact is ALWAYS False
    if val is MISSING:
        return False

    target = cond.get("value")

    if op == "eq":
        return _strict_equals(val, target)

    if op == "neq":
        # Type mismatch => False (Rule Language §1.4: "false if fact is of a type the operator or value does not accept. This includes neq and not_in.")
        if isinstance(val, bool) != isinstance(target, bool):
            return False
        if not (_is_strict_number(val) and _is_strict_number(target)) and type(val) is not type(target):
            return False
        return val != target

    if op in ("gt", "gte", "lt", "lte"):
        if not (_is_strict_number(val) and _is_strict_number(target)):
            return False
        if op == "gt":
            return val > target
        if op == "gte":
            return val >= target
        if op == "lt":
            return val < target
        return val <= target

    if op == "in":
        if not isinstance(target, list):
            return False
        return any(_strict_equals(val, elem) for elem in target)

    if op == "not_in":
        if not isinstance(target, list):
            return False
        return not any(_strict_equals(val, elem) for elem in target)

    if op == "contains_any":
        if not isinstance(val, str) or not isinstance(target, list):
            return False
        if len(target) == 0:
            return False
        norm_val = _normalize_text(val)
        for elem in target:
            if not isinstance(elem, str):
                continue
            if elem == "":
                return True
            if _normalize_text(elem) in norm_val:
                return True
        return False

    return False


@dataclass
class EvaluationResult:
    decision: str
    reason_codes: list[str]
    matched_rules: list[str]
    should_freeze: bool


def evaluate_ruleset(
    ruleset: CompiledRuleset,
    event_payload: dict[str, Any],
    computed_facts: dict[str, Any],
) -> EvaluationResult:
    matched_rules: list[str] = []
    matched_objs = []

    for rule in ruleset.enabled_rules_sorted:
        if eval_condition(rule.when, event_payload, computed_facts):
            matched_rules.append(rule.id)
            matched_objs.append(rule)
            if rule.stop:
                break

    if not matched_objs:
        return EvaluationResult(
            decision=ruleset.default_decision,
            reason_codes=[ruleset.default_reason],
            matched_rules=[],
            should_freeze=False,
        )

    # Severity precedence: DECLINE > HOLD > APPROVE
    final_decision = max((r.decision for r in matched_objs), key=lambda d: SEVERITY[d])

    # Per official clarification: reason_codes contains reasons ONLY from matched rules
    # whose decision equals the winning rule-engine decision (in evaluation order, deduplicated).
    winning_objs = [r for r in matched_objs if r.decision == final_decision]
    seen_reasons: list[str] = []
    for r in winning_objs:
        if r.reason != "NONE" and r.reason not in seen_reasons:
            seen_reasons.append(r.reason)
    if not seen_reasons:
        seen_reasons = ["NONE"]

    should_freeze = (
        final_decision == "DECLINE"
        and any(r.decision == "DECLINE" and r.freeze for r in matched_objs)
    )

    return EvaluationResult(
        decision=final_decision,
        reason_codes=seen_reasons,
        matched_rules=matched_rules,
        should_freeze=should_freeze,
    )
