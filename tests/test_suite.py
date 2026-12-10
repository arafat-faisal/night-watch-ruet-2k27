"""Comprehensive 9-dimension torture test suite for Night Watch."""
import asyncio
import unicodedata
import unittest
from datetime import datetime

from app.compiler.deterministic import parse_rule_deterministic
from app.compiler.keyword_registry import BUILTIN_FACT_KEYWORDS, FEATURE_SPECS
from app.compiler.service import CompilationFailedError, RuleCompilerService
from app.evaluator import eval_condition
from app.features import compute_all_referenced_facts
from app.models import AccountState, CompiledRuleset, HistoryEvent, SessionState
from app.sequencer import NightWatchEngine
from app.validator import ValidationError, parse_json_body, validate_event


def make_customer(cid="C-1", segment="SALARIED", age_band="26-35", avg=30000, home="Dhaka"):
    return {
        "id": cid,
        "segment": segment,
        "age_band": age_band,
        "account_age_days": 500,
        "last_active_days": 2,
        "avg_monthly_out": avg,
        "home_geo": home,
    }


def make_session_start(
    sid="S-TEST",
    accounts=None,
    rules=None,
    hold_cap=2,
    gap_ms=150,
    ts="2026-12-10T22:00:00+06:00",
):
    if accounts is None:
        accounts = [
            {"account_id": "A-1", "customer_id": "C-1", "balance": 100000},
            {"account_id": "A-2", "customer_id": "C-2", "balance": 50000},
        ]
    if rules is None:
        rules = {"version": "V-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []}
    return {
        "session_id": sid,
        "seq": 1,
        "type": "SESSION_START",
        "ts": ts,
        "received_at": ts,
        "config": {
            "night_start": ts,
            "night_end": "2026-12-11T04:00:00+06:00",
            "hold_capacity_per_hour": hold_cap,
            "gap_timeout_ms": gap_ms,
            "accounts": accounts,
            "rules": rules,
        },
    }


def make_transfer(
    sid="S-TEST", seq=2, ts="2026-12-10T22:05:00+06:00", acc="A-1", cid="C-1",
    amount=10000, rail="NPSB", cp_acc="X-9", first_seen=None, geo="Dhaka",
    device="D-1", memo="rent", avg=30000, home="Dhaka"
):
    return {
        "session_id": sid, "seq": seq, "type": "TRANSFER",
        "ts": ts, "received_at": ts,
        "customer": make_customer(cid=cid, avg=avg, home=home),
        "account_id": acc, "amount": amount, "rail": rail,
        "device_id": device, "geo": geo,
        "counterparty": {"account_id": cp_acc, "bank": "EBL", "name": "Payee", "first_seen": first_seen},
        "memo": memo,
    }


class TestValidation(unittest.TestCase):
    def test_malformed_json_and_non_object(self):
        with self.assertRaises(ValidationError) as ctx:
            parse_json_body(b"{bad json")
        self.assertEqual((ctx.exception.status, ctx.exception.code), (400, "MALFORMED_JSON"))

        with self.assertRaises(ValidationError) as ctx2:
            parse_json_body(b"[1, 2, 3]")
        self.assertEqual((ctx2.exception.status, ctx2.exception.code), (400, "MALFORMED_JSON"))

    def test_all_400_codes_and_seq_not_consumed(self):
        async def run():
            eng = NightWatchEngine()
            # UNKNOWN_SESSION
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(make_transfer(sid="NOPE", seq=2))
            self.assertEqual((c.exception.status, c.exception.code), (400, "UNKNOWN_SESSION"))

            # Start valid session
            s, _ = await eng.handle_event(make_session_start())
            self.assertEqual(s, 200)

            # UNKNOWN_TYPE
            bad_type = make_transfer(seq=2)
            bad_type["type"] = "WIRE_TRANSFER"
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(bad_type)
            self.assertEqual((c.exception.status, c.exception.code), (400, "UNKNOWN_TYPE"))

            # MISSING_FIELD (amount null)
            missing_amt = make_transfer(seq=2)
            missing_amt["amount"] = None
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(missing_amt)
            self.assertEqual((c.exception.status, c.exception.code), (400, "MISSING_FIELD"))

            # INVALID_FIELD (bool as amount, non-positive amount, bad rail, bad timestamp)
            bool_amt = make_transfer(seq=2)
            bool_amt["amount"] = True
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(bool_amt)
            self.assertEqual((c.exception.status, c.exception.code), (400, "INVALID_FIELD"))

            bad_ts = make_transfer(seq=2, ts="2026-12-10T22:05:00Z")
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(bad_ts)
            self.assertEqual((c.exception.status, c.exception.code), (400, "INVALID_FIELD"))

            # UNKNOWN_ACCOUNT (sender & INTERNAL counterparty)
            unk_acc = make_transfer(seq=2, acc="A-999")
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(unk_acc)
            self.assertEqual((c.exception.status, c.exception.code), (400, "UNKNOWN_ACCOUNT"))

            unk_int = make_transfer(seq=2, rail="INTERNAL", cp_acc="A-999")
            with self.assertRaises(ValidationError) as c:
                await eng.handle_event(unk_int)
            self.assertEqual((c.exception.status, c.exception.code), (400, "UNKNOWN_ACCOUNT"))

            # Verify seq=2 was NOT consumed by any of the 400 errors!
            s2, b2 = await eng.handle_event(make_transfer(seq=2, amount=5000))
            self.assertEqual(s2, 200)
            self.assertEqual(b2["balance_after"], 95000)

        asyncio.run(run())


class TestOperatorsAndStrictTyping(unittest.TestCase):
    def test_bool_not_int_and_missing_semantics(self):
        ev = make_transfer(memo="hello")
        facts = {"counterparty.is_new": True}
        # Rule Language §1.4 explicit example: bool == 1 is FALSE!
        self.assertFalse(eval_condition({"fact": "counterparty.is_new", "op": "eq", "value": 1}, ev, facts))
        # neq with wrong type is ALSO FALSE!
        self.assertFalse(eval_condition({"fact": "counterparty.is_new", "op": "neq", "value": 1}, ev, facts))
        # Surrounding NOT flips FALSE to TRUE!
        self.assertTrue(eval_condition({"not": {"fact": "counterparty.is_new", "op": "eq", "value": 1}}, ev, facts))
        # Missing / unknown fact: eq, neq, not_in are ALL FALSE; is_missing is TRUE!
        self.assertFalse(eval_condition({"fact": "unknown.risk_score", "op": "neq", "value": 5}, ev, facts))
        self.assertFalse(eval_condition({"fact": "unknown.risk_score", "op": "not_in", "value": [1, 2]}, ev, facts))
        self.assertTrue(eval_condition({"fact": "unknown.risk_score", "op": "is_missing"}, ev, facts))
        # Empty lists & groups
        self.assertTrue(eval_condition({"all": []}, ev, facts))
        self.assertFalse(eval_condition({"any": []}, ev, facts))
        self.assertFalse(eval_condition({"fact": "event.rail", "op": "in", "value": []}, ev, facts))
        self.assertTrue(eval_condition({"fact": "event.rail", "op": "not_in", "value": []}, ev, facts))

    def test_bangla_nfc_contains_any(self):
        # Decomposed vs composed Unicode (NFD vs NFC)
        composed = unicodedata.normalize("NFC", "বিকাশ ক্যাশ আউট")
        decomposed = unicodedata.normalize("NFD", "ক্যাশ")
        ev = make_transfer(memo=f"Urgent {composed} bonus")
        self.assertTrue(eval_condition({"fact": "event.memo", "op": "contains_any", "value": [decomposed]}, ev, {}))
        self.assertTrue(eval_condition({"fact": "event.memo", "op": "contains_any", "value": ["BONUS"]}, ev, {}))
        self.assertTrue(eval_condition({"fact": "event.memo", "op": "contains_any", "value": [""]}, ev, {}))
        self.assertFalse(eval_condition({"fact": "event.memo", "op": "contains_any", "value": []}, ev, {}))


class TestAllFactsAndFeatures(unittest.TestCase):
    def test_registry_completeness(self):
        self.assertEqual(len(BUILTIN_FACT_KEYWORDS), 8)
        self.assertEqual(len(FEATURE_SPECS), 49)

    def test_include_vs_exclude_current_and_boundaries(self):
        sess = SessionState(
            session_id="S-F",
            night_start="2026-12-10T22:00:00+06:00",
            night_end="2026-12-11T04:00:00+06:00",
            hold_capacity_per_hour=5,
            gap_timeout_ms=1500,
            accounts={"A-1": AccountState("A-1", "C-1", 50000), "A-2": AccountState("A-2", "C-2", 50000)},
            ruleset=CompiledRuleset("V1", "APPROVE", "NONE", []),
        )
        # Add earlier BENEFICIARY_ADD at 22:00, TRANSFER at 22:00 (exact 30m boundary from 22:30!)
        t0 = datetime.fromisoformat("2026-12-10T22:00:00+06:00")
        t1 = datetime.fromisoformat("2026-12-10T22:10:00+06:00")
        t_now = datetime.fromisoformat("2026-12-10T22:30:00+06:00")

        ben_ev = {
            "session_id": "S-F", "seq": 2, "type": "BENEFICIARY_ADD", "ts": t0.isoformat(), "received_at": t0.isoformat(),
            "customer": make_customer("C-1"),
            "beneficiary": {"account_id": "X-MULE", "bank": "City", "name": "Mule"},
        }
        tr_prev_other = make_transfer(sid="S-F", seq=3, ts=t0.isoformat(), acc="A-2", cid="C-2", amount=7000, cp_acc="X-MULE", first_seen=None, memo="first")
        tr_prev_self = make_transfer(sid="S-F", seq=4, ts=t1.isoformat(), acc="A-1", cid="C-1", amount=4000, cp_acc="X-OTHER", first_seen=None, memo=None)
        sess.history = [
            HistoryEvent(2, "BENEFICIARY_ADD", int(t0.timestamp()), t0, ben_ev),
            HistoryEvent(3, "TRANSFER", int(t0.timestamp()), t0, tr_prev_other),
            HistoryEvent(4, "TRANSFER", int(t1.timestamp()), t1, tr_prev_self),
        ]

        curr = make_transfer(sid="S-F", seq=5, ts=t_now.isoformat(), acc="A-1", cid="C-1", amount=6000, cp_acc="X-MULE", first_seen="2026-12-05", geo="Chattogram", home="Dhaka", avg=20000)
        wanted = {
            "account.balance", "txn.hour", "txn.geo_is_home", "txn.amount_pct_of_monthly_avg",
            "counterparty.is_new", "counterparty.first_seen_days", "counterparty.confirmed_fraud",
            "counterparty.mins_since_beneficiary_add",
            "f.out_sum_30m", "f.out_sum_30m_inc",
            "f.payers_60m", "f.senders_to_cp_60m", "f.cp_senders_30m", "f.senders_15m",
            "f.last_memo", "f.card_count_10m", "f.out_new_sum_90m",
        }
        res = compute_all_referenced_facts(wanted, curr, t_now, int(t_now.timestamp()), sess)
        self.assertEqual(res["account.balance"], 50000)
        self.assertEqual(res["txn.hour"], 22)
        self.assertFalse(res["txn.geo_is_home"])
        self.assertEqual(res["txn.amount_pct_of_monthly_avg"], 30)  # 6000*100 // 20000
        self.assertFalse(res["counterparty.is_new"])
        self.assertEqual(res["counterparty.first_seen_days"], 5)
        self.assertFalse(res["counterparty.confirmed_fraud"])
        self.assertEqual(res["counterparty.mins_since_beneficiary_add"], 30)
        # Exclude vs include current!
        self.assertEqual(res["f.out_sum_30m"], 4000)
        self.assertEqual(res["f.out_sum_30m_inc"], 10000)
        # Payee senders: A-2 sent at 22:00 (30m ago, inside 30m inclusive, outside 15m); A-1 is current
        self.assertEqual(res["f.payers_60m"], 1)         # excludes current (only A-2)
        self.assertEqual(res["f.senders_to_cp_60m"], 2)  # includes current (A-2 + A-1)
        self.assertEqual(res["f.cp_senders_30m"], 2)     # exact 30m inclusive boundary + current!
        self.assertEqual(res["f.senders_15m"], 1)        # only current A-1 (A-2 was 30m ago)
        # Latest earlier TRANSFER for A-1 had memo=None -> f.last_memo MUST be None!
        self.assertIsNone(res["f.last_memo"])
        # Current TRANSFER has no card_id -> f.card_count_10m MUST be None (missing key, NOT 0)!
        self.assertIsNone(res["f.card_count_10m"])
        self.assertEqual(res["f.out_new_sum_90m"], 4000)


class TestConcurrencyOOOAndLedger(unittest.TestCase):
    def test_30_way_rush_burst_atomic_balance(self):
        async def run():
            eng = NightWatchEngine()
            # Balance = 10000; 30 concurrent transfers of 1000 each -> EXACTLY 10 APPROVE, 20 INSUFFICIENT_FUNDS!
            await eng.handle_event(make_session_start(
                sid="S-BURST",
                accounts=[{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
            ))
            # Send seq 2..31 in shuffled order concurrently!
            seqs = list(range(2, 32))
            shuffled = list(reversed(seqs))
            tasks = []
            for s in shuffled:
                sec = f"{s:02d}"
                ev = make_transfer(sid="S-BURST", seq=s, ts=f"2026-12-10T22:01:{sec}+06:00", amount=1000)
                tasks.append(asyncio.create_task(eng.handle_event(ev)))
            results = await asyncio.gather(*tasks)
            approves = [b for st, b in results if st == 200 and b["decision"] == "APPROVE"]
            insuff = [b for st, b in results if st == 200 and b["reason_codes"] == ["INSUFFICIENT_FUNDS"]]
            self.assertEqual(len(approves), 10)
            self.assertEqual(len(insuff), 20)
            self.assertEqual(eng.sessions["S-BURST"].accounts["A-1"].balance, 0)
        asyncio.run(run())

    def test_dropped_seq_gap_skip_and_stale_seq_and_idempotency(self):
        async def run():
            eng = NightWatchEngine()
            await eng.handle_event(make_session_start(sid="S-GAP", gap_ms=120))
            # Drop seq=2; send seq=3 -> should wait ~120ms, skip seq=2, process seq=3
            ev3 = make_transfer(sid="S-GAP", seq=3, ts="2026-12-10T22:05:00+06:00", amount=5000)
            st3, b3 = await eng.handle_event(ev3)
            self.assertEqual(st3, 200)
            self.assertEqual(b3["balance_after"], 95000)

            # Late copy of dropped seq=2 arrives -> 409 STALE_SEQ
            ev2_late = make_transfer(sid="S-GAP", seq=2, ts="2026-12-10T22:04:00+06:00", amount=1000)
            st2, b2 = await eng.handle_event(ev2_late)
            self.assertEqual((st2, b2), (409, {"error": "STALE_SEQ"}))

            # Duplicate of seq=3 returns exact same response
            st3_dup, b3_dup = await eng.handle_event(ev3)
            self.assertEqual((st3_dup, b3_dup), (st3, b3))

            # Mismatched payload on seq=3 -> 409 PAYLOAD_MISMATCH
            ev3_diff = dict(ev3)
            ev3_diff["amount"] = 5001
            st3_bad, b3_bad = await eng.handle_event(ev3_diff)
            self.assertEqual((st3_bad, b3_bad), (409, {"error": "PAYLOAD_MISMATCH"}))
        asyncio.run(run())

    def test_hold_capacity_midnight_internal_verdicts_and_freeze(self):
        async def run():
            eng = NightWatchEngine()
            rules = {
                "version": "R-MIX",
                "default": {"decision": "APPROVE", "reason": "NONE"},
                "rules": [
                    {
                        "id": "R-HOLD", "priority": 10, "enabled": True,
                        "text": "If the amount is 5000 Taka or more, hold it for the analysts as mule activity, and keep checking the rest."
                    },
                    {
                        "id": "R-FRAUD-CP", "priority": 5, "enabled": True,
                        "text": "If the payee is confirmed as a fraudster, decline it as mule activity, freeze the account, and don't check any further rules."
                    }
                ]
            }
            await eng.handle_event(make_session_start(sid="S-BANK", rules=rules, hold_cap=1))

            # seq 2 (23:50): INTERNAL transfer A-1 -> A-2 of 10000 -> HOLD (uses 23h capacity: 1/1). A-1=90000, A-2 still 50000!
            st, b = await eng.handle_event(make_transfer(sid="S-BANK", seq=2, ts="2026-12-10T23:50:00+06:00", amount=10000, rail="INTERNAL", cp_acc="A-2"))
            self.assertEqual((st, b["decision"], b["balance_after"]), (200, "HOLD", 90000))
            self.assertEqual(eng.sessions["S-BANK"].accounts["A-2"].balance, 50000)

            # seq 3 (23:55): Another 10000 -> exceeds 23h hold capacity -> flips to APPROVE ["HOLD_CAPACITY_EXCEEDED"], matched_rules preserved!
            st, b = await eng.handle_event(make_transfer(sid="S-BANK", seq=3, ts="2026-12-10T23:55:00+06:00", amount=10000, cp_acc="X-BAD"))
            self.assertEqual(b["decision"], "APPROVE")
            self.assertEqual(b["reason_codes"], ["HOLD_CAPACITY_EXCEEDED"])
            self.assertEqual(b["matched_rules"], ["R-HOLD"])
            self.assertEqual(b["balance_after"], 80000)

            # seq 4 (23:56): ANALYST_VERDICT LEGIT on seq 2 -> credits A-2 (50000 -> 60000), does NOT free 23h hold capacity
            st, _ = await eng.handle_event({
                "session_id": "S-BANK", "seq": 4, "type": "ANALYST_VERDICT",
                "ts": "2026-12-10T23:56:00+06:00", "received_at": "2026-12-10T23:56:00+06:00",
                "ref_seq": 2, "verdict": "LEGIT",
            })
            self.assertEqual(st, 200)
            self.assertEqual(eng.sessions["S-BANK"].accounts["A-2"].balance, 60000)

            # seq 5 (00:05 next day!): New Dhaka hour -> hold capacity resets to 0/1!
            st, b = await eng.handle_event(make_transfer(sid="S-BANK", seq=5, ts="2026-12-11T00:05:00+06:00", amount=5000, cp_acc="X-OK"))
            self.assertEqual(b["decision"], "HOLD")
            self.assertEqual(b["balance_after"], 75000)

            # seq 6: ANALYST_VERDICT FRAUD on seq 3 (which was APPROVED, NOT HELD!) -> no money refund, BUT X-BAD is now confirmed_fraud!
            await eng.handle_event({
                "session_id": "S-BANK", "seq": 6, "type": "ANALYST_VERDICT",
                "ts": "2026-12-11T00:06:00+06:00", "received_at": "2026-12-11T00:06:00+06:00",
                "ref_seq": 3, "verdict": "FRAUD",
            })
            self.assertEqual(eng.sessions["S-BANK"].accounts["A-1"].balance, 75000)

            # seq 7: Transfer to X-BAD -> hits R-FRAUD-CP -> DECLINE + FREEZE!
            st, b = await eng.handle_event(make_transfer(sid="S-BANK", seq=7, ts="2026-12-11T00:07:00+06:00", amount=1000, cp_acc="X-BAD"))
            self.assertEqual(b["decision"], "DECLINE")
            self.assertEqual(b["actions"], [{"type": "FREEZE", "account_id": "A-1"}])
            self.assertEqual(b["facts"]["counterparty.confirmed_fraud"], True)

            # seq 8: Incoming SALARY_CREDIT to FROZEN account A-1 -> STILL CREDITED!
            st, b = await eng.handle_event({
                "session_id": "S-BANK", "seq": 8, "type": "SALARY_CREDIT",
                "ts": "2026-12-11T00:08:00+06:00", "received_at": "2026-12-11T00:08:00+06:00",
                "customer": make_customer("C-1"), "account_id": "A-1", "amount": 25000, "source": "ACME",
            })
            self.assertEqual((b["decision"], b["balance_after"]), ("APPROVE", 100000))

            # seq 9: Outgoing on FROZEN account A-1 -> ACCOUNT_FROZEN, skips rules
            st, b = await eng.handle_event(make_transfer(sid="S-BANK", seq=9, ts="2026-12-11T00:09:00+06:00", amount=100))
            self.assertEqual((b["decision"], b["reason_codes"], b["matched_rules"]), ("DECLINE", ["ACCOUNT_FROZEN"], []))
        asyncio.run(run())

    def test_session_isolation(self):
        async def run():
            eng = NightWatchEngine()
            await eng.handle_event(make_session_start(sid="S-ISO-1"))
            await eng.handle_event(make_session_start(sid="S-ISO-2"))
            _, b1 = await eng.handle_event(make_transfer(sid="S-ISO-1", seq=2, amount=40000))
            _, b2 = await eng.handle_event(make_transfer(sid="S-ISO-2", seq=2, amount=1000))
            self.assertEqual(b1["balance_after"], 60000)
            self.assertEqual(b2["balance_after"], 99000)
        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
