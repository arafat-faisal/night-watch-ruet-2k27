"""Strict AST schema verifier and referenced-fact extractor."""
from __future__ import annotations

from typing import Any

from app.compiler.keyword_registry import ECHOED_FACT_KEYWORDS
from app.models import DECISIONS, FRAUD_REASONS, OPERATORS, CompiledRule


class ASTValidationError(ValueError):
    pass


def _is_strict_int(v: Any) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def validate_condition(cond: Any, depth: int = 1) -> set[str]:
    """Validate condition tree (nesting <= 5) and return referenced echoed facts."""
    if depth > 6:  # Allow up to 5 levels of nesting cleanly (root=1 + 5 nested)
        raise ASTValidationError(f"Condition nesting too deep: {depth}")
    if not isinstance(cond, dict):
        raise ASTValidationError("Condition node must be an object")

    keys = set(cond.keys())
    if keys == {"all"}:
        children = cond["all"]
        if not isinstance(children, list):
            raise ASTValidationError("'all' must be a list")
        refs: set[str] = set()
        for child in children:
            refs |= validate_condition(child, depth + 1)
        return refs

    if keys == {"any"}:
        children = cond["any"]
        if not isinstance(children, list):
            raise ASTValidationError("'any' must be a list")
        refs = set()
        for child in children:
            refs |= validate_condition(child, depth + 1)
        return refs

    if keys == {"not"}:
        return validate_condition(cond["not"], depth + 1)

    if "fact" in cond and "op" in cond:
        fact = cond["fact"]
        op = cond["op"]
        if not isinstance(fact, str) or not fact:
            raise ASTValidationError(f"Invalid fact name: {fact!r}")
        if not isinstance(op, str) or op not in OPERATORS:
            raise ASTValidationError(f"Invalid operator: {op!r}")
        if op != "is_missing" and "value" not in cond:
            raise ASTValidationError(f"Operator {op} requires 'value'")

        val = cond.get("value")
        if op in ("gt", "gte", "lt", "lte"):
            # Note: value may intentionally be non-integer if rule specifies wrong type,
            # or integer in normal cases. We allow JSON scalar values so strict runtime
            # type mismatch rules (Rule Language §1.4) work faithfully.
            if not isinstance(val, (int, float, str, bool, type(None))):
                raise ASTValidationError(f"Invalid scalar value for {op}: {val!r}")
        elif op in ("in", "not_in"):
            if not isinstance(val, list):
                raise ASTValidationError(f"Operator {op} requires list value, got {type(val).__name__}")
        elif op == "contains_any":
            if not isinstance(val, list) or not all(isinstance(x, str) for x in val):
                raise ASTValidationError("contains_any requires array of strings")

        return {fact} if fact in ECHOED_FACT_KEYWORDS else set()

    raise ASTValidationError(f"Unknown condition shape with keys: {sorted(keys)}")


def validate_and_build_rule(
    raw_meta: dict[str, Any],
    compiled_obj: dict[str, Any],
    compiler_tier: str,
) -> CompiledRule:
    if not isinstance(compiled_obj, dict):
        raise ASTValidationError("Compiled rule must be an object")
    if "when" not in compiled_obj or "then" not in compiled_obj or "stop" not in compiled_obj:
        raise ASTValidationError("Compiled rule missing required keys (when, then, stop)")

    refs = validate_condition(compiled_obj["when"], depth=1)
    then = compiled_obj["then"]
    if not isinstance(then, dict):
        raise ASTValidationError("'then' must be an object")

    decision = then.get("decision")
    reason = then.get("reason")
    freeze = then.get("freeze", False)
    stop = compiled_obj.get("stop")

    if decision not in DECISIONS:
        raise ASTValidationError(f"Invalid decision: {decision!r}")
    if reason not in FRAUD_REASONS:
        raise ASTValidationError(f"Invalid reason: {reason!r}")
    if not isinstance(freeze, bool):
        raise ASTValidationError(f"freeze must be boolean, got {freeze!r}")
    if decision != "DECLINE":
        freeze = False
    if not isinstance(stop, bool):
        raise ASTValidationError(f"stop must be boolean, got {stop!r}")

    return CompiledRule(
        id=raw_meta["id"],
        priority=raw_meta["priority"],
        enabled=raw_meta["enabled"],
        when=compiled_obj["when"],
        decision=decision,
        reason=reason,
        freeze=freeze,
        stop=stop,
        referenced_facts=refs,
        compiler_tier=compiler_tier,
    )
