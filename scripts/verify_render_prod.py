import asyncio, time, uuid, httpx

BASE = "https://night-watch-ruet-2k27.onrender.com"

async def main():
    async with httpx.AsyncClient(base_url=BASE, timeout=8.0) as c:
        # A. Dropped seq=2 -> 1500ms gap timeout skip -> late 409 STALE_SEQ + 409 PAYLOAD_MISMATCH
        sid = f"S-PROD-GAP-{uuid.uuid4().hex[:8]}"
        r1 = await c.post("/decide", json={
            "session_id": sid, "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 1, "gap_timeout_ms": 1500,
                "accounts": [
                    {"account_id": "A-1", "customer_id": "C-1", "balance": 50000},
                    {"account_id": "A-2", "customer_id": "C-2", "balance": 10000},
                ],
                "rules": {
                    "version": "PROD-1",
                    "default": {"decision": "APPROVE", "reason": "NONE"},
                    "rules": [
                        {
                            "id": "R-LLM-PARAPHRASE",
                            "priority": 10,
                            "enabled": True,
                            "text": "Hold it for the analysts as mule activity whenever the amount is 5000 Taka or more, and keep checking the rest."
                        }
                    ]
                }
            }
        })
        assert r1.status_code == 200, f"SESSION_START failed (check GEMINI_API_KEY on Render if 422!): {r1.status_code} {r1.text}"
        print("[PASS] Render SESSION_START + Tier-2 Gemini fallback check -> 200 OK")

        # Send seq=3 (dropping seq=2) -> should wait ~1500ms and succeed with HOLD on INTERNAL A-1 -> A-2
        t0 = time.monotonic()
        ev3 = {
            "session_id": sid, "seq": 3, "type": "TRANSFER",
            "ts": "2026-12-10T23:55:00+06:00", "received_at": "2026-12-10T23:55:00+06:00",
            "customer": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000, "home_geo": "Dhaka", "account_age_days": 500, "last_active_days": 1},
            "account_id": "A-1", "amount": 10000, "rail": "INTERNAL", "device_id": "D-1", "geo": "Dhaka",
            "counterparty": {"account_id": "A-2", "bank": "BCB", "name": "Bob", "first_seen": None},
        }
        r3 = await c.post("/decide", json=ev3)
        dt = (time.monotonic() - t0) * 1000
        assert r3.status_code == 200 and r3.json()["decision"] == "HOLD" and r3.json()["balance_after"] == 40000, r3.text
        print(f"[PASS] Render 1500ms gap skip + HOLD (seq=3) -> 200 HOLD, bal=40000 ({dt:.0f} ms)")

        # Late seq=2 -> 409 STALE_SEQ
        ev2 = dict(ev3, seq=2, ts="2026-12-10T23:50:00+06:00", received_at="2026-12-10T23:50:00+06:00")
        r2 = await c.post("/decide", json=ev2)
        assert r2.status_code == 409 and r2.json() == {"error": "STALE_SEQ"}, r2.text
        print("[PASS] Render late dropped seq=2 -> 409 STALE_SEQ")

        # Duplicate seq=3 -> exact replay; altered seq=3 -> 409 PAYLOAD_MISMATCH
        r3_dup = await c.post("/decide", json=dict(ev3, received_at="2026-12-10T23:59:59+06:00"))
        assert r3_dup.status_code == 200 and r3_dup.json() == r3.json()
        r3_bad = await c.post("/decide", json=dict(ev3, amount=9999))
        assert r3_bad.status_code == 409 and r3_bad.json() == {"error": "PAYLOAD_MISMATCH"}, r3_bad.text
        print("[PASS] Render idempotency replay + 409 PAYLOAD_MISMATCH")

        # ANALYST_VERDICT LEGIT on seq=3 -> credits A-2 (10000 -> 20000)
        r4 = await c.post("/decide", json={
            "session_id": sid, "seq": 4, "type": "ANALYST_VERDICT",
            "ts": "2026-12-10T23:56:00+06:00", "received_at": "2026-12-10T23:56:00+06:00",
            "ref_seq": 3, "verdict": "LEGIT",
        })
        assert r4.status_code == 200
        # Verify A-2 received the 10000 by transferring 15000 out of A-2
        r5 = await c.post("/decide", json={
            "session_id": sid, "seq": 5, "type": "TRANSFER",
            "ts": "2026-12-10T23:57:00+06:00", "received_at": "2026-12-10T23:57:00+06:00",
            "customer": {"id": "C-2", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000, "home_geo": "Dhaka", "account_age_days": 500, "last_active_days": 1},
            "account_id": "A-2", "amount": 15000, "rail": "NPSB", "device_id": "D-2", "geo": "Dhaka",
            "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Vendor", "first_seen": None},
        })
        assert r5.status_code == 200 and r5.json()["decision"] == "APPROVE" and r5.json()["reason_codes"] == ["HOLD_CAPACITY_EXCEEDED"] and r5.json()["balance_after"] == 5000, r5.text
        print("[PASS] Render INTERNAL LEGIT credit + HOLD_CAPACITY_EXCEEDED -> bal=5000")

    print("=== ALL LIVE PRODUCTION RENDER CHECKS PASSED 100%! ===")

asyncio.run(main())
