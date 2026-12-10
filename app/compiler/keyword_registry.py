"""Authoritative Keyword Table from Night Watch Rule Language Section 2."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Callable, Any, Optional

EVENT_FIELD_KEYWORDS = frozenset({
    "event.type",
    "event.amount",
    "event.account_id",
    "event.customer.id",
    "event.customer.segment",
    "event.customer.age_band",
    "event.customer.account_age_days",
    "event.customer.last_active_days",
    "event.customer.avg_monthly_out",
    "event.customer.home_geo",
    "event.geo",
    "event.device_id",
    "event.rail",
    "event.memo",
    "event.counterparty.account_id",
    "event.counterparty.bank",
    "event.counterparty.name",
    "event.counterparty.first_seen",
    "event.agent_id",
    "event.card_id",
    "event.merchant.id",
    "event.merchant.category",
    "event.merchant.country",
    "event.entry_mode",
    "event.biller_category",
    "event.source",
    "event.source_country",
    "event.success",
    "event.old_device_id",
    "event.new_device_id",
    "event.method",
    "event.beneficiary.account_id",
    "event.beneficiary.bank",
    "event.beneficiary.name",
    "event.ref_seq",
    "event.verdict",
})

BUILTIN_FACT_KEYWORDS = frozenset({
    "account.balance",
    "txn.hour",
    "txn.geo_is_home",
    "txn.amount_pct_of_monthly_avg",
    "counterparty.is_new",
    "counterparty.first_seen_days",
    "counterparty.confirmed_fraud",
    "counterparty.mins_since_beneficiary_add",
})


@dataclass(frozen=True)
class FeatureSpec:
    name: str
    agg: str  # "count", "sum", "max", "distinct", "mins_since", "latest_field"
    event_types: frozenset[str]
    key_path: tuple[str, ...]
    window_mins: Optional[int]  # None for mins_since / latest_field
    include_current: bool
    value_path: Optional[tuple[str, ...]] = None  # for sum/max/distinct/latest_field
    filter_kind: Optional[str] = None  # "login_fail", "login_ok", "amt_gte_10000", "amt_lte_100", "cp_new"


OUTGOING_TYPES = frozenset({"TRANSFER", "MFS_CASHOUT", "CARD_TXN", "BILL_PAY"})

def _build_feature_specs() -> dict[str, FeatureSpec]:
    specs: list[FeatureSpec] = [
        # 1. agents_90m (INC)
        FeatureSpec("f.agents_90m", "distinct", frozenset({"MFS_CASHOUT"}), ("account_id",), 90, True, ("agent_id",)),
        # 2. bills_20m
        FeatureSpec("f.bills_20m", "count", frozenset({"BILL_PAY"}), ("account_id",), 20, False),
        # 3-8. card features
        FeatureSpec("f.card_30m", "count", frozenset({"CARD_TXN"}), ("card_id",), 30, False),
        FeatureSpec("f.card_cnt_5m", "count", frozenset({"CARD_TXN"}), ("card_id",), 5, False),
        FeatureSpec("f.card_count_10m", "count", frozenset({"CARD_TXN"}), ("card_id",), 10, False),
        FeatureSpec("f.card_max_120m", "max", frozenset({"CARD_TXN"}), ("card_id",), 120, True, ("amount",)),
        FeatureSpec("f.card_max_30m", "max", frozenset({"CARD_TXN"}), ("card_id",), 30, False, ("amount",)),
        FeatureSpec("f.card_txn_15m", "count", frozenset({"CARD_TXN"}), ("card_id",), 15, False),
        # 9-11. cashout features
        FeatureSpec("f.cash_count_60m", "count", frozenset({"MFS_CASHOUT"}), ("customer", "id"), 60, False),
        FeatureSpec("f.cash_max_45m", "max", frozenset({"MFS_CASHOUT"}), ("account_id",), 45, False, ("amount",)),
        FeatureSpec("f.cashouts_10m", "count", frozenset({"MFS_CASHOUT"}), ("account_id",), 10, False),
        # 12. cp_senders_30m (INC)
        FeatureSpec("f.cp_senders_30m", "distinct", frozenset({"TRANSFER"}), ("counterparty", "account_id"), 30, True, ("account_id",)),
        # 13. cust_amt_60m
        FeatureSpec("f.cust_amt_60m", "sum", frozenset({"TRANSFER", "LOGIN"}), ("customer", "id"), 60, False, ("amount",)),
        # 14-17. device features
        FeatureSpec("f.dev_big_60m", "count", frozenset({"TRANSFER", "MFS_CASHOUT"}), ("device_id",), 60, False, filter_kind="amt_gte_10000"),
        FeatureSpec("f.dev_fail_30m", "count", frozenset({"LOGIN"}), ("device_id",), 30, False, filter_kind="login_fail"),
        FeatureSpec("f.dev_people_60m", "distinct", frozenset({"LOGIN", "TRANSFER"}), ("device_id",), 60, False, ("customer", "id")),
        FeatureSpec("f.devices_60m", "distinct", frozenset({"LOGIN"}), ("customer", "id"), 60, False, ("device_id",)),
        # 18-22. failed login features
        FeatureSpec("f.failed_25m", "count", frozenset({"LOGIN"}), ("customer", "id"), 25, False, filter_kind="login_fail"),
        *[
            FeatureSpec(f"f.failed_logins_{n}m", "count", frozenset({"LOGIN"}), ("customer", "id"), n, False, filter_kind="login_fail")
            for n in (20, 30, 45, 60)
        ],
        # 23-25. latest field features
        FeatureSpec("f.last_memo", "latest_field", frozenset({"TRANSFER"}), ("account_id",), None, False, ("memo",)),
        FeatureSpec("f.last_out_memo", "latest_field", frozenset({"TRANSFER", "MFS_CASHOUT"}), ("account_id",), None, False, ("memo",)),
        FeatureSpec("f.last_reset_method", "latest_field", frozenset({"PASSWORD_RESET"}), ("customer", "id"), None, False, ("method",)),
        # 26-31. mins_since features
        FeatureSpec("f.mins_since_device_change", "mins_since", frozenset({"DEVICE_CHANGE"}), ("customer", "id"), None, False),
        FeatureSpec("f.mins_since_fail", "mins_since", frozenset({"LOGIN"}), ("customer", "id"), None, False, filter_kind="login_fail"),
        FeatureSpec("f.mins_since_login", "mins_since", frozenset({"LOGIN"}), ("customer", "id"), None, False, filter_kind="login_ok"),
        FeatureSpec("f.mins_since_out", "mins_since", OUTGOING_TYPES, ("account_id",), None, False),
        FeatureSpec("f.mins_since_reset", "mins_since", frozenset({"PASSWORD_RESET"}), ("customer", "id"), None, False),
        FeatureSpec("f.mins_since_sim_swap", "mins_since", frozenset({"SIM_SWAP"}), ("customer", "id"), None, False),
        # 32. new_device
        FeatureSpec("f.new_device", "latest_field", frozenset({"DEVICE_CHANGE"}), ("customer", "id"), None, False, ("new_device_id",)),
        # 33-38. outgoing count features
        FeatureSpec("f.out_cnt_60m", "count", OUTGOING_TYPES, ("account_id",), 60, False),
        *[
            FeatureSpec(f"f.out_count_{n}m", "count", OUTGOING_TYPES, ("account_id",), n, False)
            for n in (10, 15, 20, 25, 30)
        ],
        # 39. out_new_sum_90m
        FeatureSpec("f.out_new_sum_90m", "sum", frozenset({"TRANSFER"}), ("account_id",), 90, False, ("amount",), filter_kind="cp_new"),
        # 40. out_sum_30m_inc (INC)
        FeatureSpec("f.out_sum_30m_inc", "sum", OUTGOING_TYPES, ("account_id",), 30, True, ("amount",)),
        # 41-44. out_sum_{15,30,60,90}m
        *[
            FeatureSpec(f"f.out_sum_{n}m", "sum", OUTGOING_TYPES, ("account_id",), n, False, ("amount",))
            for n in (15, 30, 60, 90)
        ],
        # 45-47. payee sender distinct counts
        FeatureSpec("f.payers_60m", "distinct", frozenset({"TRANSFER"}), ("counterparty", "account_id"), 60, False, ("account_id",)),
        FeatureSpec("f.senders_15m", "distinct", frozenset({"TRANSFER"}), ("counterparty", "account_id"), 15, True, ("account_id",)),
        FeatureSpec("f.senders_to_cp_60m", "distinct", frozenset({"TRANSFER"}), ("counterparty", "account_id"), 60, True, ("account_id",)),
        # 48. small_card_10m
        FeatureSpec("f.small_card_10m", "count", frozenset({"CARD_TXN"}), ("card_id",), 10, False, filter_kind="amt_lte_100"),
        # 49. tr_max_60m
        FeatureSpec("f.tr_max_60m", "max", frozenset({"TRANSFER"}), ("account_id",), 60, False, ("amount",)),
    ]
    return {s.name: s for s in specs}


FEATURE_SPECS: dict[str, FeatureSpec] = _build_feature_specs()
FEATURE_KEYWORDS = frozenset(FEATURE_SPECS.keys())
ECHOED_FACT_KEYWORDS = BUILTIN_FACT_KEYWORDS | FEATURE_KEYWORDS
ALL_KNOWN_KEYWORDS = EVENT_FIELD_KEYWORDS | ECHOED_FACT_KEYWORDS
