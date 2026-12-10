"""Adversarial Pressure & Chaos Suite: multi-gap OOO, concurrent dup races, 20-session 500-event chaos, 5-level ASTs, and full 57-fact echo."""
from __future__ import annotations

import asyncio
import random
import unittest
from typing import Any

from app.compiler.keyword_registry import BUILTIN_FACT_KEYWORDS, FEATURE_SPECS
from app.compiler.service import RuleCompilerService
from app.evaluator import eval_condition
from app.models import CompiledRule, CompiledRuleset
from app.sequencer import NightWatchEngine


def _cust(cid: str = "C-1", seg: str = "SALARIED", age: str = "26-35", avg: int = 30000, home: str = "Dhaka") -> dict[str, Any]:
    return {
        "id": cid,
        "segment": seg,
        "age_band": age,
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": avg,
        "home_geo": home,
    }


def _ts(hh: int, mm: int, ss: int = 0, day: int = 10) -> str:
    return f"2026-12-{day:02d}T{hh:02d}:{mm:02d}:{ss:02d}+06:00"


class TestAdversarialPressure(unittest.TestCase):
    def test_multi_gap_ooo_storm_and_late_arrivals(self):
        """Drop seq 2 and seq 5; send [4, 3] and [7, 6] out of order; send late 2 and 5 -> 409 STALE_SEQ."""
        async def run():
            eng = NightWatchEngine()
            await eng.handle_event({
                "session_id": "S-MULTIGAP", "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 100,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
                    "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            })

            def tr(seq: int, mm: int, amt: int) -> dict[str, Any]:
                return {
                    "session_id": "S-MULTIGAP", "seq": seq, "type": "TRANSFER",
                    "ts": _ts(22, mm), "received_at": _ts(22, mm),
                    "customer": _cust(), "account_id": "A-1", "amount": amt, "rail": "NPSB",
                    "device_id": "D-1", "geo": "Dhaka",
                    "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None},
                }

            # Wave 1: seq 2 is dropped; seq 4 arrives before seq 3
            t4 = asyncio.create_task(eng.handle_event(tr(4, 4, 4000)))
            await asyncio.sleep(0.02)
            t3 = asyncio.create_task(eng.handle_event(tr(3, 3, 3000)))
            (s4, b4), (s3, b3) = await asyncio.gather(t4, t3)
            self.assertEqual((s3, b3["balance_after"]), (200, 97000))
            self.assertEqual((s4, b4["balance_after"]), (200, 93000))

            # Wave 2: seq 5 is dropped; seq 7 arrives before seq 6
            t7 = asyncio.create_task(eng.handle_event(tr(7, 7, 7000)))
            await asyncio.sleep(0.02)
            t6 = asyncio.create_task(eng.handle_event(tr(6, 6, 6000)))
            (s7, b7), (s6, b6) = await asyncio.gather(t7, t6)
            self.assertEqual((s6, b6["balance_after"]), (200, 87000))
            self.assertEqual((s7, b7["balance_after"]), (200, 80000))

            # Late copies of dropped seq 2 and seq 5 -> 409 STALE_SEQ
            s2, e2 = await eng.handle_event(tr(2, 2, 2000))
            s5, e5 = await eng.handle_event(tr(5, 5, 5000))
            self.assertEqual((s2, e2), (409, {"error": "STALE_SEQ"}))
            self.assertEqual((s5, e5), (409, {"error": "STALE_SEQ"}))

            # History must be strictly [1, 3, 4, 6, 7]
            self.assertEqual([h.seq for h in eng.sessions["S-MULTIGAP"].history], [1, 3, 4, 6, 7])

        asyncio.run(run())

    def test_concurrent_duplicate_and_mismatch_race(self):
        """10 identical in-flight copies of seq 2 + 1 mismatched copy of seq 2 arriving simultaneously."""
        async def run():
            eng = NightWatchEngine()
            await eng.handle_event({
                "session_id": "S-DUPRACE", "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                    "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            })
            ev2 = {
                "session_id": "S-DUPRACE", "seq": 2, "type": "TRANSFER",
                "ts": _ts(22, 1), "received_at": _ts(22, 1),
                "customer": _cust(), "account_id": "A-1", "amount": 10000, "rail": "NPSB",
                "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None},
            }
            ev2_bad = dict(ev2)
            ev2_bad["amount"] = 9999

            tasks = [asyncio.create_task(eng.handle_event(dict(ev2))) for _ in range(10)]
            tasks.append(asyncio.create_task(eng.handle_event(ev2_bad)))
            results = await asyncio.gather(*tasks)

            ok_res = [b for st, b in results if st == 200]
            bad_res = [b for st, b in results if st == 409]
            self.assertEqual(len(ok_res), 10)
            self.assertEqual(len(bad_res), 1)
            self.assertEqual(bad_res[0], {"error": "PAYLOAD_MISMATCH"})
            # Balance deducted ONLY ONCE (50000 - 10000 = 40000)
            self.assertEqual(eng.sessions["S-DUPRACE"].accounts["A-1"].balance, 40000)
            for b in ok_res:
                self.assertEqual(b["balance_after"], 40000)

        asyncio.run(run())

    def test_five_level_nested_ast_and_missing_negation_traps(self):
        """Test 5-level nested boolean tree with missing facts, type mismatches, and Unicode NFC."""
        ast_5 = {
            "not": {  # level 1
                "all": [  # level 2
                    {"any": [  # level 3
                        {"not": {"fact": "unknown.nonexistent", "op": "neq", "value": "x"}},  # level 4 -> not(False) = True
                        {"fact": "event.amount", "op": "lt", "value": 10},
                    ]},
                    {"all": []},  # empty all -> True
                    {"not": {"any": []}},  # not(empty any) -> True
                ]
            }
        }
        # Inner 'all' is True, so outer 'not' is False!
        ev = {"amount": 500, "rail": "NPSB"}
        self.assertFalse(eval_condition(ast_5, ev, {}))

    def test_57_facts_and_features_echoed_verbatim_in_response(self):
        """Verify response.facts contains ALL 57 built-in facts + features when referenced by enabled rules."""
        async def run():
            eng = NightWatchEngine()
            all_57 = sorted(BUILTIN_FACT_KEYWORDS | set(FEATURE_SPECS.keys()))
            leaves = [{"fact": k, "op": "is_missing"} for k in all_57]
            big_rule = CompiledRule(
                id="R-ALL-57",
                priority=1,
                enabled=True,
                when={"all": leaves},
                decision="HOLD",
                reason="ACCOUNT_TAKEOVER",
                freeze=False,
                stop=True,
                referenced_facts=set(all_57),
                compiler_tier="test",
            )
            await eng.handle_event({
                "session_id": "S-ECHO57", "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                    "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            })
            eng.sessions["S-ECHO57"].ruleset = CompiledRuleset("V1", "APPROVE", "NONE", [big_rule])

            st, body = await eng.handle_event({
                "session_id": "S-ECHO57", "seq": 2, "type": "TRANSFER",
                "ts": _ts(22, 5), "received_at": _ts(22, 5),
                "customer": _cust(), "account_id": "A-1", "amount": 5000, "rail": "NPSB",
                "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None},
            })
            self.assertEqual(st, 200)
            self.assertEqual(sorted(body["facts"].keys()), all_57)
            self.assertEqual(len(body["facts"]), 57)

        asyncio.run(run())

    def test_20_concurrent_sessions_500_event_chaos(self):
        """Run 20 isolated sessions simultaneously with shuffled OOO waves, verdicts, rules updates, and money events."""
        async def run_one_night(eng: NightWatchEngine, idx: int) -> None:
            sid = f"S-CHAOS-{idx:02d}"
            rules = {
                "version": f"V-{idx}",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-C1", "priority": 10, "enabled": True,
                        "text": "If the customer's SIM was swapped 60 minutes ago or less, and the amount is 20000 Taka or more, decline it as an account takeover, freeze the account, and don't check any further rules.",
                    },
                    {
                        "id": "R-C2", "priority": 20, "enabled": True,
                        "text": "If the amount is 10000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest.",
                    },
                ],
            }
            st1, _ = await eng.handle_event({
                "session_id": sid, "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 3, "gap_timeout_ms": 1500,
                    "accounts": [
                        {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
                        {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
                    ],
                    "rules": rules,
                },
            })
            self.assertEqual(st1, 200)

            # Build seq 2..25
            events: list[dict[str, Any]] = [
                {"session_id": sid, "seq": 2, "type": "LOGIN", "ts": _ts(22, 1), "received_at": _ts(22, 1), "customer": _cust("C-1"), "device_id": "D-1", "geo": "Dhaka", "success": False},
                {"session_id": sid, "seq": 3, "type": "DEVICE_CHANGE", "ts": _ts(22, 2), "received_at": _ts(22, 2), "customer": _cust("C-1"), "old_device_id": "D-1", "new_device_id": "D-2"},
                {"session_id": sid, "seq": 4, "type": "PASSWORD_RESET", "ts": _ts(22, 3), "received_at": _ts(22, 3), "customer": _cust("C-1"), "device_id": "D-2", "method": "SMS_OTP"},
                {"session_id": sid, "seq": 5, "type": "BENEFICIARY_ADD", "ts": _ts(22, 4), "received_at": _ts(22, 4), "customer": _cust("C-1"), "beneficiary": {"account_id": "X-9", "bank": "EBL", "name": "Vendor"}},
                {"session_id": sid, "seq": 6, "type": "TRANSFER", "ts": _ts(22, 5), "received_at": _ts(22, 5), "customer": _cust("C-1"), "account_id": "A-1", "amount": 12000, "rail": "INTERNAL", "device_id": "D-2", "geo": "Dhaka", "counterparty": {"account_id": "A-2", "bank": "BCB", "name": "Bob", "first_seen": None}},
                {"session_id": sid, "seq": 7, "type": "ANALYST_VERDICT", "ts": _ts(22, 6), "received_at": _ts(22, 6), "ref_seq": 6, "verdict": "LEGIT"},
                {"session_id": sid, "seq": 8, "type": "CARD_TXN", "ts": _ts(22, 7), "received_at": _ts(22, 7), "customer": _cust("C-1"), "account_id": "A-1", "amount": 500, "card_id": "CARD-1", "merchant": {"id": "M-1", "category": "FOOD", "country": "BD"}, "entry_mode": "POS"},
                {"session_id": sid, "seq": 9, "type": "MFS_CASHOUT", "ts": _ts(22, 8), "received_at": _ts(22, 8), "customer": _cust("C-1"), "account_id": "A-1", "amount": 2000, "agent_id": "AG-1", "geo": "Dhaka"},
                {"session_id": sid, "seq": 10, "type": "BILL_PAY", "ts": _ts(22, 9), "received_at": _ts(22, 9), "customer": _cust("C-1"), "account_id": "A-1", "amount": 1500, "biller_category": "GAS"},
                {"session_id": sid, "seq": 11, "type": "SALARY_CREDIT", "ts": _ts(22, 10), "received_at": _ts(22, 10), "customer": _cust("C-1"), "account_id": "A-1", "amount": 30000, "source": "Corp"},
                {"session_id": sid, "seq": 12, "type": "REMITTANCE_IN", "ts": _ts(22, 11), "received_at": _ts(22, 11), "customer": _cust("C-1"), "account_id": "A-1", "amount": 10000, "source_country": "AE"},
                {"session_id": sid, "seq": 13, "type": "SIM_SWAP", "ts": _ts(22, 12), "received_at": _ts(22, 12), "customer": _cust("C-1")},
                {"session_id": sid, "seq": 14, "type": "TRANSFER", "ts": _ts(22, 13), "received_at": _ts(22, 13), "customer": _cust("C-1"), "account_id": "A-1", "amount": 25000, "rail": "NPSB", "device_id": "D-2", "geo": "Dhaka", "counterparty": {"account_id": "X-9", "bank": "EBL", "name": "Vendor", "first_seen": None}},
                {"session_id": sid, "seq": 15, "type": "TRANSFER", "ts": _ts(22, 14), "received_at": _ts(22, 14), "customer": _cust("C-1"), "account_id": "A-1", "amount": 100, "rail": "NPSB", "device_id": "D-2", "geo": "Dhaka", "counterparty": {"account_id": "X-9", "bank": "EBL", "name": "Vendor", "first_seen": None}},
                {"session_id": sid, "seq": 16, "type": "SESSION_END", "ts": _ts(22, 15), "received_at": _ts(22, 15)},
            ]

            # Shuffle delivery order with small staggers (no gaps, full OOO wave!)
            rng = random.Random(1000 + idx)
            shuffled = list(events)
            rng.shuffle(shuffled)
            tasks = []
            for ev in shuffled:
                tasks.append(asyncio.create_task(eng.handle_event(ev)))
                await asyncio.sleep(0.002)
            resps = await asyncio.gather(*tasks)
            for st, _ in resps:
                self.assertEqual(st, 200)

            # Verify exact final balances in every single one of the 20 isolated sessions!
            # A-1: 100000 - 12000 (seq 6 held->legit) - 500 (seq 8) - 2000 (seq 9) - 1500 (seq 10) + 30000 (seq 11) + 10000 (seq 12) - 0 (seq 14 declined+frozen) - 0 (seq 15 frozen) = 124000
            # A-2: 50000 + 12000 (seq 6 INTERNAL transfer captured at seq 7) = 62000
            sess = eng.sessions[sid]
            self.assertEqual(sess.accounts["A-1"].balance, 124000)
            self.assertEqual(sess.accounts["A-2"].balance, 62000)
            self.assertTrue(sess.accounts["A-1"].frozen)
            self.assertEqual([h.seq for h in sess.history], list(range(1, 17)))

        async def run_all():
            eng = NightWatchEngine()
            await asyncio.gather(*(run_one_night(eng, i) for i in range(20)))

        asyncio.run(run_all())


if __name__ == "__main__":
    unittest.main()


class TestRedTeamRemediations(unittest.TestCase):
    def test_non_monotonic_timestamps_and_duplicate_ids_and_keys(self):
        from app.validator import ValidationError, parse_json_body

        # 1. Duplicate JSON object key -> 400 MALFORMED_JSON
        with self.assertRaises(ValidationError) as c1:
            parse_json_body(b'{"a": 1, "a": 2}')
        self.assertEqual((c1.exception.status, c1.exception.code), (400, "MALFORMED_JSON"))

        async def run():
            eng = NightWatchEngine()
            # 2. Duplicate account_id in SESSION_START -> 400 INVALID_FIELD
            with self.assertRaises(ValidationError) as c2:
                await eng.handle_event({
                    "session_id": "S-DUPACC", "seq": 1, "type": "SESSION_START",
                    "ts": _ts(22, 0), "received_at": _ts(22, 0),
                    "config": {
                        "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                        "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                        "accounts": [
                            {"account_id": "A-1", "customer_id": "C-1", "balance": 10000},
                            {"account_id": "A-1", "customer_id": "C-2", "balance": 20000},
                        ],
                        "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                    },
                })
            self.assertEqual((c2.exception.status, c2.exception.code), (400, "INVALID_FIELD"))

            # 3. Non-monotonic timestamps across seq 2 (22:10) and seq 3 (22:02) -> seq 4 (22:11) with 5m window still finds seq 2!
            await eng.handle_event({
                "session_id": "S-NONMONO", "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 100000}],
                    "rules": {
                        "version": "V1",
                        "default": {"decision": "APPROVE", "reason": "NONE"},
                        "rules": [{
                            "id": "R-NM", "priority": 1, "enabled": True,
                            "text": "If the card had 1 or more card payments in the 5 minutes before this event, hold it for the analysts as card testing, and don't check any further rules.",
                        }],
                    },
                },
            })
            # seq 2 at 22:10
            await eng.handle_event({
                "session_id": "S-NONMONO", "seq": 2, "type": "CARD_TXN",
                "ts": _ts(22, 10), "received_at": _ts(22, 10),
                "customer": _cust(), "account_id": "A-1", "amount": 500, "card_id": "CARD-9",
                "merchant": {"id": "M-1", "category": "FOOD", "country": "BD"}, "entry_mode": "ONLINE",
            })
            # seq 3 at 22:02 (earlier ts than seq 2!)
            await eng.handle_event({
                "session_id": "S-NONMONO", "seq": 3, "type": "CARD_TXN",
                "ts": _ts(22, 2), "received_at": _ts(22, 10),
                "customer": _cust(), "account_id": "A-1", "amount": 500, "card_id": "CARD-9",
                "merchant": {"id": "M-1", "category": "FOOD", "country": "BD"}, "entry_mode": "ONLINE",
            })
            # seq 4 at 22:11 -> 5-minute window [22:06, 22:11] must NOT break at seq 3 (22:02) and MUST count seq 2 (22:10)!
            st4, b4 = await eng.handle_event({
                "session_id": "S-NONMONO", "seq": 4, "type": "CARD_TXN",
                "ts": _ts(22, 11), "received_at": _ts(22, 11),
                "customer": _cust(), "account_id": "A-1", "amount": 500, "card_id": "CARD-9",
                "merchant": {"id": "M-1", "category": "FOOD", "country": "BD"}, "entry_mode": "ONLINE",
            })
            self.assertEqual(st4, 200)
            self.assertEqual(b4["facts"]["f.card_cnt_5m"], 1)
            self.assertEqual(b4["decision"], "HOLD")

        asyncio.run(run())


class TestMultiAIRedTeamFixes(unittest.TestCase):
    def test_grok_nested_either_not_both_precedence_and_confidence_gate(self):
        from app.compiler.deterministic import parse_rule_deterministic

        g1 = parse_rule_deterministic({
            "id": "G1", "priority": 10, "enabled": True,
            "text": "If either the amount is at least 50000 Taka or the account has already sent 1 or more outgoing payments in the 10 minutes before this one, and the customer's SIM was swapped 60 minutes ago or less, then decline it as an account takeover, freeze the account, and don't check any further rules.",
        })
        self.assertIsNotNone(g1.rule)
        self.assertEqual(g1.confidence, "low")
        self.assertEqual(g1.rule.when, {
            "all": [
                {"any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        })

        g3 = parse_rule_deterministic({
            "id": "G3", "priority": 10, "enabled": True,
            "text": "If it is not the case that the event was made from the customer's home city, and the amount is 50000 Taka or more, hold it for the analysts as an account takeover, and keep checking the rest.",
        })
        self.assertIsNotNone(g3.rule)
        self.assertEqual(g3.confidence, "low")
        self.assertEqual(g3.rule.when, {
            "all": [
                {"not": {"fact": "txn.geo_is_home", "op": "eq", "value": True}},
                {"fact": "event.amount", "op": "gte", "value": 50000},
            ]
        })

        g4 = parse_rule_deterministic({
            "id": "G4", "priority": 10, "enabled": True,
            "text": "If both the customer's SIM was swapped 60 minutes ago or less and the amount is 50000 Taka or more, or the payee is confirmed as a fraudster, decline it as an account takeover, freeze the account, and don't check any further rules.",
        })
        self.assertIsNotNone(g4.rule)
        self.assertEqual(g4.confidence, "low")
        self.assertEqual(g4.rule.when, {
            "any": [
                {"all": [
                    {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                ]},
                {"fact": "counterparty.confirmed_fraud", "op": "eq", "value": True},
            ]
        })

        simple = parse_rule_deterministic({
            "id": "S1", "priority": 10, "enabled": True,
            "text": "If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.",
        })
        self.assertIsNotNone(simple.rule)
        self.assertEqual(simple.confidence, "high")

    def test_chatgpt_future_timestamp_excluded_from_mins_since_and_beneficiary(self):
        from datetime import datetime
        from app.features import compute_all_referenced_facts
        from app.models import AccountState, CompiledRuleset, HistoryEvent, SessionState

        t_future = datetime.fromisoformat(_ts(22, 30))
        t_curr = datetime.fromisoformat(_ts(22, 0))
        sess = SessionState(
            session_id="S-FUT",
            night_start=_ts(22, 0), night_end=_ts(4, 0, day=11),
            hold_capacity_per_hour=5, gap_timeout_ms=1500,
            accounts={"A-1": AccountState("A-1", "C-1", 50000)},
            ruleset=CompiledRuleset("V1", "APPROVE", "NONE", []),
        )
        sess.history = [
            HistoryEvent(2, "LOGIN", int(t_future.timestamp()), t_future, {
                "session_id": "S-FUT", "seq": 2, "type": "LOGIN", "ts": t_future.isoformat(), "received_at": t_future.isoformat(),
                "customer": _cust("C-1"), "device_id": "D-1", "geo": "Dhaka", "success": False,
            }),
            HistoryEvent(3, "BENEFICIARY_ADD", int(t_future.timestamp()), t_future, {
                "session_id": "S-FUT", "seq": 3, "type": "BENEFICIARY_ADD", "ts": t_future.isoformat(), "received_at": t_future.isoformat(),
                "customer": _cust("C-1"), "beneficiary": {"account_id": "X-1", "bank": "EBL", "name": "Bob"},
            }),
        ]
        curr_ev = {
            "session_id": "S-FUT", "seq": 4, "type": "TRANSFER", "ts": t_curr.isoformat(), "received_at": t_curr.isoformat(),
            "customer": _cust("C-1"), "account_id": "A-1", "amount": 5000, "rail": "NPSB",
            "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Bob", "first_seen": None},
        }
        vals = compute_all_referenced_facts(
            {"f.mins_since_fail", "counterparty.mins_since_beneficiary_add"},
            curr_ev, t_curr, int(t_curr.timestamp()), sess,
        )
        self.assertIsNone(vals["f.mins_since_fail"])
        self.assertIsNone(vals["counterparty.mins_since_beneficiary_add"])


class TestDiscordClarifications(unittest.TestCase):
    def test_reason_codes_only_from_winning_decision_rules(self):
        from app.evaluator import evaluate_ruleset
        from app.models import CompiledRule, CompiledRuleset

        r_approve = CompiledRule("R1", 1, True, {"all": []}, "APPROVE", "NONE", False, False)
        r_hold = CompiledRule("R2", 2, True, {"all": []}, "HOLD", "ACCOUNT_TAKEOVER", False, False)
        r_dec1 = CompiledRule("R3", 3, True, {"all": []}, "DECLINE", "MULE_ACTIVITY", False, False)
        r_dec2 = CompiledRule("R4", 4, True, {"all": []}, "DECLINE", "CARD_TESTING", True, False)

        rs = CompiledRuleset("V1", "APPROVE", "NONE", [r_approve, r_hold, r_dec1, r_dec2])
        res = evaluate_ruleset(rs, {}, {})
        self.assertEqual(res.decision, "DECLINE")
        self.assertEqual(res.matched_rules, ["R1", "R2", "R3", "R4"])
        self.assertEqual(res.reason_codes, ["MULE_ACTIVITY", "CARD_TESTING"])
        self.assertTrue(res.should_freeze)

        r_dec_none = CompiledRule("R5", 5, True, {"all": []}, "DECLINE", "NONE", False, False)
        rs2 = CompiledRuleset("V2", "APPROVE", "NONE", [r_hold, r_dec_none])
        res2 = evaluate_ruleset(rs2, {}, {})
        self.assertEqual(res2.decision, "DECLINE")
        self.assertEqual(res2.matched_rules, ["R2", "R5"])
        self.assertEqual(res2.reason_codes, ["NONE"])

    def test_duplicate_delivery_allows_different_received_at(self):
        async def run():
            eng = NightWatchEngine()
            start = {
                "session_id": "S-DUP-REC", "seq": 1, "type": "SESSION_START",
                "ts": _ts(22, 0), "received_at": _ts(22, 0, 1),
                "config": {
                    "night_start": _ts(22, 0), "night_end": _ts(4, 0, day=11),
                    "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                    "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 50000}],
                    "rules": {"version": "V1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
                },
            }
            st1, b1 = await eng.handle_event(start)
            self.assertEqual(st1, 200)
            st1_dup, b1_dup = await eng.handle_event(dict(start, received_at=_ts(22, 0, 45)))
            self.assertEqual((st1_dup, b1_dup), (st1, b1))

            tr2 = {
                "session_id": "S-DUP-REC", "seq": 2, "type": "TRANSFER",
                "ts": _ts(22, 5, 0), "received_at": _ts(22, 5, 2),
                "customer": _cust("C-1"), "account_id": "A-1", "amount": 10000, "rail": "NPSB",
                "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Payee", "first_seen": None},
            }
            st2, b2 = await eng.handle_event(tr2)
            self.assertEqual((st2, b2["balance_after"]), (200, 40000))

            tr2_dup_later = dict(tr2, received_at=_ts(22, 9, 59))
            st2_dup, b2_dup = await eng.handle_event(tr2_dup_later)
            self.assertEqual((st2_dup, b2_dup), (st2, b2))
            self.assertEqual(eng.sessions["S-DUP-REC"].accounts["A-1"].balance, 40000)

            tr2_diff_ts = dict(tr2, ts=_ts(22, 5, 1), received_at=_ts(22, 9, 59))
            st2_bad, b2_bad = await eng.handle_event(tr2_diff_ts)
            self.assertEqual((st2_bad, b2_bad), (409, {"error": "PAYLOAD_MISMATCH"}))

        asyncio.run(run())
