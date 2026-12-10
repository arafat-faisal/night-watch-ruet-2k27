"""End-to-end live HTTP verification script (works against http://127.0.0.1:8941 or Render URL)."""
from __future__ import annotations

import asyncio
import json
import os
import sys
import time
import uuid

import httpx

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))
from tests.test_night0 import NIGHT_0


async def main() -> None:
    base_url = sys.argv[1].rstrip("/") if len(sys.argv) > 1 else "http://127.0.0.1:8941"
    print(f"=== Night Watch Live HTTP E2E Audit against {base_url} ===")

    async with httpx.AsyncClient(base_url=base_url, timeout=8.0) as client:
        # 1. GET /health
        t0 = time.monotonic()
        r = await client.get("/health")
        assert r.status_code == 200 and r.json() == {"status": "ok"}, f"Health failed: {r.status_code} {r.text}"
        print(f"[PASS] GET /health -> 200 {r.json()} ({(time.monotonic()-t0)*1000:.1f} ms)")

        # 2. Malformed JSON -> 400 MALFORMED_JSON
        r = await client.post("/decide", content=b"{not-valid-json", headers={"Content-Type": "application/json"})
        assert r.status_code == 400 and r.json() == {"error": "MALFORMED_JSON"}, f"Malformed failed: {r.status_code} {r.text}"
        print("[PASS] Malformed JSON -> 400 MALFORMED_JSON")

        # 3. Night 0 full live HTTP replay with unique session_id + OOO wave [4, 3]
        sid = f"S-LIVE-{uuid.uuid4().hex[:8]}"
        deliveries = json.loads(json.dumps(NIGHT_0["deliveries"]))
        for d in deliveries:
            d["event"]["session_id"] = sid

        for d in deliveries[:2]:
            resp = await client.post("/decide", json=d["event"])
            assert resp.status_code == 200
            for k, v in d["body"].items():
                assert resp.json()[k] == v

        # Fire seq 4 then seq 3 over real HTTP sockets
        t4 = asyncio.create_task(client.post("/decide", json=deliveries[3]["event"]))
        await asyncio.sleep(0.05)
        t3 = asyncio.create_task(client.post("/decide", json=deliveries[2]["event"]))
        r4, r3 = await asyncio.gather(t4, t3)
        assert r3.status_code == 200 and r4.status_code == 200

        for d in deliveries[4:]:
            resp = await client.post("/decide", json=d["event"])
            assert resp.status_code == 200
            body = resp.json()
            for k, v in d["body"].items():
                assert body[k] == v, f"Mismatch on {k}: {body[k]} != {v}"
        print(f"[PASS] Night 0 live HTTP replay ({sid}) including OOO wave [4, 3] & RULES_UPDATE")

        # 4. 30-request concurrent HTTP burst on single account
        burst_sid = f"S-BURST-{uuid.uuid4().hex[:8]}"
        await client.post("/decide", json={
            "session_id": burst_sid, "seq": 1, "type": "SESSION_START",
            "ts": "2026-12-10T22:00:00+06:00", "received_at": "2026-12-10T22:00:00+06:00",
            "config": {
                "night_start": "2026-12-10T22:00:00+06:00", "night_end": "2026-12-11T04:00:00+06:00",
                "hold_capacity_per_hour": 5, "gap_timeout_ms": 1500,
                "accounts": [{"account_id": "A-1", "customer_id": "C-1", "balance": 10000}],
                "rules": {"version": "B-1", "default": {"decision": "APPROVE", "reason": "NONE"}, "rules": []},
            },
        })
        t_burst = time.monotonic()
        tasks = []
        for s in range(31, 1, -1):
            ev = {
                "session_id": burst_sid, "seq": s, "type": "TRANSFER",
                "ts": f"2026-12-10T22:01:{s:02d}+06:00", "received_at": f"2026-12-10T22:01:{s:02d}+06:00",
                "customer": {"id": "C-1", "segment": "SALARIED", "age_band": "26-35", "avg_monthly_out": 30000, "home_geo": "Dhaka", "account_age_days": 500, "last_active_days": 1},
                "account_id": "A-1", "amount": 1000, "rail": "NPSB", "device_id": "D-1", "geo": "Dhaka",
                "counterparty": {"account_id": "X-1", "bank": "EBL", "name": "Test", "first_seen": None},
            }
            tasks.append(asyncio.create_task(client.post("/decide", json=ev)))
        resps = await asyncio.gather(*tasks)
        elapsed_ms = (time.monotonic() - t_burst) * 1000
        approves = sum(1 for x in resps if x.json()["decision"] == "APPROVE")
        insuffs = sum(1 for x in resps if x.json()["reason_codes"] == ["INSUFFICIENT_FUNDS"])
        assert approves == 10 and insuffs == 20, f"Expected 10/20, got {approves}/{insuffs}"
        print(f"[PASS] 30-way concurrent HTTP burst -> 10 APPROVE, 20 INSUFFICIENT_FUNDS in {elapsed_ms:.1f} ms")

    print("=== ALL LIVE HTTP E2E CHECKS PASSED 100%! ===")


if __name__ == "__main__":
    asyncio.run(main())
