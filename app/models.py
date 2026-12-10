"""Core domain models, enums, and per-session state containers."""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, Optional

EVENT_TYPES = frozenset({
    "ANALYST_VERDICT",
    "BENEFICIARY_ADD",
    "BILL_PAY",
    "CARD_TXN",
    "DEVICE_CHANGE",
    "LOGIN",
    "MFS_CASHOUT",
    "PASSWORD_RESET",
    "REMITTANCE_IN",
    "RULES_UPDATE",
    "SALARY_CREDIT",
    "SESSION_END",
    "SESSION_START",
    "SIM_SWAP",
    "TRANSFER",
})

MONEY_IN_TYPES = frozenset({"SALARY_CREDIT", "REMITTANCE_IN"})
MONEY_OUT_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})
MONEY_TYPES = MONEY_IN_TYPES | MONEY_OUT_TYPES

RAILS = frozenset({"NPSB", "BEFTN", "RTGS", "INTERNAL"})
SEGMENTS = frozenset({"STUDENT", "SALARIED", "BUSINESS", "ELDERLY", "EXPAT_FAMILY", "GENERAL"})
AGE_BANDS = frozenset({"18-25", "26-35", "36-45", "46-59", "60+"})
ENTRY_MODES = frozenset({"ONLINE", "POS"})
VERDICTS = frozenset({"FRAUD", "LEGIT"})

DECISIONS = frozenset({"APPROVE", "HOLD", "DECLINE"})
FRAUD_REASONS = frozenset({
    "ACCOUNT_TAKEOVER",
    "MULE_ACTIVITY",
    "SOCIAL_ENGINEERING_SCAM",
    "CARD_TESTING",
    "DORMANT_REACTIVATION",
    "NONE",
})
OPERATORS = frozenset({"eq", "neq", "gt", "gte", "lt", "lte", "in", "not_in", "contains_any", "is_missing"})


@dataclass
class CompiledRule:
    id: str
    priority: int
    enabled: bool
    when: dict[str, Any]
    decision: str
    reason: str
    freeze: bool
    stop: bool
    referenced_facts: set[str] = field(default_factory=set)
    compiler_tier: str = "deterministic"


@dataclass
class CompiledRuleset:
    version: str
    default_decision: str
    default_reason: str
    rules: list[CompiledRule] = field(default_factory=list)

    @property
    def enabled_rules_sorted(self) -> list[CompiledRule]:
        return sorted(
            (r for r in self.rules if r.enabled),
            key=lambda r: (r.priority, r.id),
        )


@dataclass
class AccountState:
    account_id: str
    customer_id: str
    balance: int
    frozen: bool = False


@dataclass
class HoldRecord:
    seq: int
    account_id: str
    amount: int
    event_type: str
    rail: Optional[str] = None
    counterparty_account_id: Optional[str] = None
    resolved: bool = False


@dataclass
class HistoryEvent:
    seq: int
    event_type: str
    ts_epoch: int
    ts_dt: datetime
    payload: dict[str, Any]


@dataclass
class ProcessedRecord:
    seq: int
    canonical_payload: str
    status: int
    body: dict[str, Any]
    event_type: str
    payload: dict[str, Any]


@dataclass
class BufferedEntry:
    seq: int
    canonical_payload: str
    payload: dict[str, Any]
    future: asyncio.Future
    arrived_monotonic: float


@dataclass
class SessionState:
    session_id: str
    night_start: str
    night_end: str
    hold_capacity_per_hour: int
    gap_timeout_ms: int
    accounts: dict[str, AccountState]
    ruleset: CompiledRuleset
    next_seq: int = 2
    history: list[HistoryEvent] = field(default_factory=list)
    processed: dict[int, ProcessedRecord] = field(default_factory=dict)
    open_holds: dict[int, HoldRecord] = field(default_factory=dict)
    confirmed_fraud_payees: set[str] = field(default_factory=set)
    hold_counts_by_hour: dict[tuple[str, int], int] = field(default_factory=dict)
    # Sequencer runtime fields
    buffer: dict[int, BufferedEntry] = field(default_factory=dict)
    in_flight: dict[int, BufferedEntry] = field(default_factory=dict)
    gap_timer_handle: Optional[asyncio.TimerHandle] = None
    gap_timer_target_seq: Optional[int] = None
    pump_running: bool = False
    ended: bool = False
