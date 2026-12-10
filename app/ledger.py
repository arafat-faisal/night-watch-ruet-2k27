"""Bank mechanics & 7-step decision pipeline (Problem Statement §10)."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from app.evaluator import evaluate_ruleset
from app.features import compute_all_referenced_facts
from app.models import (
    MONEY_IN_TYPES,
    MONEY_OUT_TYPES,
    CompiledRuleset,
    HistoryEvent,
    HoldRecord,
    SessionState,
)


def _ack_response() -> dict[str, Any]:
    return {
        "decision": "ACK",
        "reason_codes": ["NONE"],
        "matched_rules": [],
        "actions": [],
    }


def _format_facts_summary(facts: dict[str, Any]) -> str:
    if not facts:
        return ""
    parts = []
    for k, v in facts.items():
        if v is True:
            vs = "true"
        elif v is False:
            vs = "false"
        elif v is None:
            vs = "null"
        else:
            vs = str(v)
        parts.append(f"{k}={vs}")
    return "; facts: " + ", ".join(parts)


def process_event_on_session(
    session: SessionState,
    event_payload: dict[str, Any],
    ts_dt: datetime,
    compiled_update_ruleset: CompiledRuleset | None = None,
) -> tuple[int, dict[str, Any]]:
    """Apply one validated, sequenced event atomically to SessionState.
    Caller ensures events are invoked strictly in increasing seq order.
    """
    etype = event_payload["type"]
    seq = event_payload["seq"]
    ts_epoch = int(ts_dt.timestamp())

    # Helper to append to session history (every valid processed event goes into history)
    def record_history() -> None:
        session.history.append(
            HistoryEvent(
                seq=seq,
                event_type=etype,
                ts_epoch=ts_epoch,
                ts_dt=ts_dt,
                payload=event_payload,
            )
        )

    # --- Non-money lifecycle / control events ---
    if etype == "RULES_UPDATE":
        if compiled_update_ruleset is not None:
            session.ruleset = compiled_update_ruleset
        record_history()
        return 200, _ack_response()

    if etype == "SESSION_END":
        session.ended = True
        record_history()
        return 200, _ack_response()

    if etype == "ANALYST_VERDICT":
        ref_seq = event_payload["ref_seq"]
        verdict = event_payload["verdict"]

        # 1. Check open hold settlement
        hold = session.open_holds.get(ref_seq)
        if hold is not None and not hold.resolved:
            hold.resolved = True
            if verdict == "FRAUD":
                # Release reserved amount back to sender
                session.accounts[hold.account_id].balance += hold.amount
            elif verdict == "LEGIT":
                # Capture reservation; credit receiver if INTERNAL transfer
                if (
                    hold.event_type == "TRANSFER"
                    and hold.rail == "INTERNAL"
                    and hold.counterparty_account_id is not None
                    and hold.counterparty_account_id in session.accounts
                ):
                    session.accounts[hold.counterparty_account_id].balance += hold.amount

        # 2. FRAUD verdict on ANY processed TRANSFER permanently marks counterparty as confirmed fraud
        if verdict == "FRAUD":
            ref_rec = session.processed.get(ref_seq)
            if ref_rec is not None and ref_rec.event_type == "TRANSFER":
                cp = ref_rec.payload.get("counterparty") or {}
                cp_acc = cp.get("account_id")
                if cp_acc:
                    session.confirmed_fraud_payees.add(cp_acc)

        record_history()
        return 200, _ack_response()

    if etype not in MONEY_IN_TYPES and etype not in MONEY_OUT_TYPES:
        # LOGIN, DEVICE_CHANGE, SIM_SWAP, PASSWORD_RESET, BENEFICIARY_ADD
        record_history()
        return 200, _ack_response()

    # --- Money events: 7-Step Decision Pipeline (§10.2) ---
    account_id = event_payload["account_id"]
    amount = event_payload["amount"]
    account = session.accounts[account_id]

    # Step 1: Money coming in (always credited, even if frozen; skips rules)
    if etype in MONEY_IN_TYPES:
        account.balance += amount
        record_history()
        return 200, {
            "decision": "APPROVE",
            "reason_codes": ["NONE"],
            "matched_rules": [],
            "actions": [],
            "balance_after": account.balance,
            "explanation": f"APPROVE incoming {etype} of {amount} Taka; balance updated to {account.balance}.",
        }

    # Money-out event (TRANSFER, MFS_CASHOUT, CARD_TXN, BILL_PAY)
    # Step 2: Frozen account
    if account.frozen:
        record_history()
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["ACCOUNT_FROZEN"],
            "matched_rules": [],
            "actions": [],
            "balance_after": account.balance,
            "explanation": f"DECLINE due to ACCOUNT_FROZEN on account {account_id}.",
        }

    # Step 3: Insufficient funds
    if account.balance < amount:
        record_history()
        return 200, {
            "decision": "DECLINE",
            "reason_codes": ["INSUFFICIENT_FUNDS"],
            "matched_rules": [],
            "actions": [],
            "balance_after": account.balance,
            "explanation": f"DECLINE due to INSUFFICIENT_FUNDS (available {account.balance} < {amount}).",
        }

    # Step 4: Rule engine
    all_referenced_facts: set[str] = set()
    for r in session.ruleset.enabled_rules_sorted:
        all_referenced_facts |= r.referenced_facts

    computed_facts = compute_all_referenced_facts(
        all_referenced_facts, event_payload, ts_dt, ts_epoch, session
    )
    eval_res = evaluate_ruleset(session.ruleset, event_payload, computed_facts)

    decision = eval_res.decision
    reason_codes = list(eval_res.reason_codes)
    matched_rules = list(eval_res.matched_rules)
    should_freeze = eval_res.should_freeze

    # Step 5: Hold capacity (by Dhaka clock date + hour)
    if decision == "HOLD":
        hour_bucket = (ts_dt.date().isoformat(), ts_dt.hour)
        used = session.hold_counts_by_hour.get(hour_bucket, 0)
        if used >= session.hold_capacity_per_hour:
            decision = "APPROVE"
            reason_codes = ["HOLD_CAPACITY_EXCEEDED"]
            # matched_rules does NOT change; capacity is NOT consumed
        else:
            session.hold_counts_by_hour[hour_bucket] = used + 1

    # Step 6: Freeze
    actions: list[dict[str, Any]] = []
    if decision == "DECLINE" and should_freeze:
        account.frozen = True
        actions = [{"type": "FREEZE", "account_id": account_id}]

    # Step 7: Apply money effect
    if decision == "APPROVE":
        account.balance -= amount
        if etype == "TRANSFER" and event_payload.get("rail") == "INTERNAL":
            cp_acc = event_payload["counterparty"]["account_id"]
            if cp_acc in session.accounts:
                session.accounts[cp_acc].balance += amount
    elif decision == "HOLD":
        account.balance -= amount
        session.open_holds[seq] = HoldRecord(
            seq=seq,
            account_id=account_id,
            amount=amount,
            event_type=etype,
            rail=event_payload.get("rail"),
            counterparty_account_id=(
                event_payload["counterparty"]["account_id"]
                if etype == "TRANSFER"
                else None
            ),
        )
    # DECLINE changes no balance

    record_history()

    if matched_rules:
        exp_head = f"{decision} by {', '.join(matched_rules)} ({', '.join(reason_codes)})"
    else:
        exp_head = f"{decision} by default ({', '.join(reason_codes)})"
    explanation = f"{exp_head}{_format_facts_summary(computed_facts)}."

    return 200, {
        "decision": decision,
        "reason_codes": reason_codes,
        "matched_rules": matched_rules,
        "actions": actions,
        "balance_after": account.balance,
        "facts": computed_facts,
        "explanation": explanation,
    }
