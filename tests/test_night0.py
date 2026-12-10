"""Exact replay test for Night_Watch_Night_0.json (including OOO wave [4, 3])."""
import asyncio
import unittest

from app.compiler.deterministic import parse_rule_deterministic
from app.sequencer import NightWatchEngine

NIGHT_0 = {'night': 'P-03', 'path': 'main', 'waves': [{'kind': 'ooo', 'order': [4, 3]}], 'deliveries': [{'event': {'session_id': 'S-014', 'seq': 1, 'received_at': '2026-12-10T22:30:00+06:00', 'ts': '2026-12-10T22:30:00+06:00', 'type': 'SESSION_START', 'config': {'night_start': '2026-12-10T22:30:00+06:00', 'night_end': '2026-12-11T04:00:00+06:00', 'hold_capacity_per_hour': 5, 'gap_timeout_ms': 1500, 'accounts': [{'account_id': 'A-113', 'customer_id': 'C-113', 'balance': 80000}], 'rules': {'version': 'R-1', 'default': {'decision': 'APPROVE', 'reason': 'NONE'}, 'rules': [{'id': 'R-ATO-02', 'priority': 10, 'enabled': True, 'text': "If the customer's SIM was swapped 60 minutes ago or less, and it's a transfer to a payee they have never paid before, and on top of both of those either the amount is 50000 Taka or more or the account has already sent 1 or more outgoing payments (transfers, MFS cash-outs, card payments or bill payments) in the 10 minutes before this one, then decline it as an account takeover, freeze the account, and don't check any further rules."}]}}}, 'wave': 'seq', 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}, {'event': {'session_id': 'S-014', 'seq': 2, 'received_at': '2026-12-10T22:40:02+06:00', 'ts': '2026-12-10T22:40:00+06:00', 'type': 'LOGIN', 'customer': {'id': 'C-113', 'segment': 'SALARIED', 'age_band': '26-35', 'avg_monthly_out': 30000, 'home_geo': 'Rajshahi', 'account_age_days': 1460, 'last_active_days': 1}, 'device_id': 'D-ff02', 'geo': 'Dhaka', 'success': False}, 'wave': 'seq', 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}, {'event': {'session_id': 'S-014', 'seq': 3, 'received_at': '2026-12-10T23:06:10+06:00', 'ts': '2026-12-10T23:03:00+06:00', 'type': 'LOGIN', 'customer': {'id': 'C-113', 'segment': 'SALARIED', 'age_band': '26-35', 'avg_monthly_out': 30000, 'home_geo': 'Rajshahi', 'account_age_days': 1460, 'last_active_days': 1}, 'device_id': 'D-ff02', 'geo': 'Dhaka', 'success': False}, 'wave': 'ooo', 'block': 0, 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}, {'event': {'session_id': 'S-014', 'seq': 4, 'received_at': '2026-12-10T23:05:04+06:00', 'ts': '2026-12-10T23:05:00+06:00', 'type': 'SIM_SWAP', 'customer': {'id': 'C-113', 'segment': 'SALARIED', 'age_band': '26-35', 'avg_monthly_out': 30000, 'home_geo': 'Rajshahi', 'account_age_days': 1460, 'last_active_days': 1}}, 'wave': 'ooo', 'block': 0, 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}, {'event': {'session_id': 'S-014', 'seq': 5, 'received_at': '2026-12-10T23:10:00+06:00', 'ts': '2026-12-10T23:10:00+06:00', 'type': 'RULES_UPDATE', 'rules': {'version': 'R-2', 'default': {'decision': 'APPROVE', 'reason': 'NONE'}, 'rules': [{'id': 'R-ATO-02', 'priority': 10, 'enabled': True, 'text': "Decline it as an account takeover and freeze the account when three things come together: the customer's latest SIM swap was 60 minutes ago or less, it's a transfer to a payee this customer has never paid before, and either the amount is at least 50000 Taka or this account already made at least 1 outgoing payment (a transfer, MFS cash-out, card payment or bill payment) in the 10 minutes before this one. Once that matches, don't check any further rules."}, {'id': 'R-ATO-03', 'priority': 20, 'enabled': True, 'text': 'If the customer has failed to log in 2 or more times in the 45 minutes before this event, and their SIM was swapped 60 minutes ago or less, hold it for the analysts as an account takeover, and keep checking the rest.'}]}}, 'wave': 'seq', 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}, {'event': {'session_id': 'S-014', 'seq': 6, 'received_at': '2026-12-10T23:20:03+06:00', 'ts': '2026-12-10T23:20:00+06:00', 'type': 'TRANSFER', 'customer': {'id': 'C-113', 'segment': 'SALARIED', 'age_band': '26-35', 'avg_monthly_out': 30000, 'home_geo': 'Rajshahi', 'account_age_days': 1460, 'last_active_days': 1}, 'account_id': 'A-113', 'rail': 'NPSB', 'device_id': 'D-ff02', 'geo': 'Dhaka', 'counterparty': {'account_id': 'X-771', 'bank': 'Eastern Bank', 'name': 'Rakib Traders', 'first_seen': None}, 'amount': 15000, 'memo': 'invest bonus'}, 'wave': 'seq', 'status': 200, 'body': {'decision': 'HOLD', 'reason_codes': ['ACCOUNT_TAKEOVER'], 'matched_rules': ['R-ATO-03'], 'actions': [], 'balance_after': 65000, 'facts': {'f.mins_since_sim_swap': 15, 'counterparty.is_new': True, 'f.out_count_10m': 0, 'f.failed_logins_45m': 2}}}, {'event': {'session_id': 'S-014', 'seq': 7, 'received_at': '2026-12-10T23:30:00+06:00', 'ts': '2026-12-10T23:30:00+06:00', 'type': 'SESSION_END'}, 'wave': 'seq', 'status': 200, 'body': {'decision': 'ACK', 'reason_codes': ['NONE'], 'matched_rules': [], 'actions': []}}]}


class TestNight0(unittest.TestCase):
    def test_night0_ast_compilation_exact(self):
        r1 = NIGHT_0["deliveries"][0]["event"]["config"]["rules"]["rules"][0]
        res1 = parse_rule_deterministic(r1)
        self.assertIsNotNone(res1.rule, f"R-1 failed: {res1.notes}")
        self.assertEqual(res1.rule.decision, "DECLINE")
        self.assertEqual(res1.rule.reason, "ACCOUNT_TAKEOVER")
        self.assertTrue(res1.rule.freeze)
        self.assertTrue(res1.rule.stop)
        self.assertEqual(res1.rule.when, {
            "all": [
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
                {"fact": "counterparty.is_new", "op": "eq", "value": True},
                {"any": [
                    {"fact": "event.amount", "op": "gte", "value": 50000},
                    {"fact": "f.out_count_10m", "op": "gte", "value": 1},
                ]},
            ]
        })

        r2_rules = NIGHT_0["deliveries"][4]["event"]["rules"]["rules"]
        res2a = parse_rule_deterministic(r2_rules[0])
        self.assertIsNotNone(res2a.rule, f"R-2a failed: {res2a.notes}")
        self.assertEqual(res2a.rule.when, res1.rule.when)
        self.assertEqual(res2a.rule.decision, "DECLINE")
        self.assertTrue(res2a.rule.freeze)
        self.assertTrue(res2a.rule.stop)

        res2b = parse_rule_deterministic(r2_rules[1])
        self.assertIsNotNone(res2b.rule, f"R-2b failed: {res2b.notes}")
        self.assertEqual(res2b.rule.when, {
            "all": [
                {"fact": "f.failed_logins_45m", "op": "gte", "value": 2},
                {"fact": "f.mins_since_sim_swap", "op": "lte", "value": 60},
            ]
        })
        self.assertEqual(res2b.rule.decision, "HOLD")
        self.assertEqual(res2b.rule.reason, "ACCOUNT_TAKEOVER")
        self.assertFalse(res2b.rule.freeze)
        self.assertFalse(res2b.rule.stop)

    def test_night0_full_replay_with_ooo_wave(self):
        async def run():
            engine = NightWatchEngine()
            deliveries = NIGHT_0["deliveries"]
            # seq 1 & 2 sequential
            for d in deliveries[:2]:
                status, body = await engine.handle_event(d["event"])
                self.assertEqual(status, d["status"])
                for k, v in d["body"].items():
                    self.assertEqual(body[k], v)

            # OOO wave: send seq 4 BEFORE seq 3 (staggered 50ms)
            d3, d4 = deliveries[2], deliveries[3]
            t4 = asyncio.create_task(engine.handle_event(d4["event"]))
            await asyncio.sleep(0.05)
            t3 = asyncio.create_task(engine.handle_event(d3["event"]))
            (s4, b4), (s3, b3) = await asyncio.gather(t4, t3)
            self.assertEqual(s3, 200)
            self.assertEqual(s4, 200)
            self.assertEqual(b3, d3["body"])
            self.assertEqual(b4, d4["body"])
            # Verify history order is strictly seq 1, 2, 3, 4!
            hist_seqs = [h.seq for h in engine.sessions["S-014"].history]
            self.assertEqual(hist_seqs, [1, 2, 3, 4])

            # seq 5, 6, 7 sequential
            for d in deliveries[4:]:
                status, body = await engine.handle_event(d["event"])
                self.assertEqual(status, d["status"])
                for k, v in d["body"].items():
                    self.assertEqual(body[k], v, f"Mismatch on seq {d['event']['seq']} field {k}: got {body[k]!r}, expected {v!r}")
                if d["event"]["type"] == "TRANSFER":
                    self.assertIn("explanation", body)
                    self.assertIsInstance(body["explanation"], str)

        asyncio.run(run())


if __name__ == "__main__":
    unittest.main()
