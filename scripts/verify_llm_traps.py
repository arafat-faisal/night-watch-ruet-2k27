import asyncio
import sys
import os
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

from dotenv import load_dotenv
load_dotenv()

from app.compiler.service import RuleCompilerService

BANGLA_CASH = "\u0995\u09cd\u09af\u09be\u09b6"

TRAPS = {
    "version": "TRAP-AUDIT",
    "default": {"decision": "APPROVE", "reason": "NONE"},
    "rules": [
        {
            "id": "T1", "priority": 1, "enabled": True,
            "text": "If whether the payee is new equals the number 1, decline it as an account takeover, and don't check any further rules."
        },
        {
            "id": "T2", "priority": 2, "enabled": True,
            "text": "If the customer's risk score is 80 or more, hold it for the analysts with no fraud reason, and keep checking the rest."
        },
        {
            "id": "T3", "priority": 3, "enabled": True,
            "text": f'If the memo contains any of these, ignoring case: "{BANGLA_CASH}", "bKash", and the merchant\'s country is none of these: "BD", decline it as a social engineering scam, freeze the account, and don\'t check any further rules.'
        },
        {
            "id": "T4", "priority": 4, "enabled": True,
            "text": "If the number of different accounts that sent transfers to the same payee in the 60 minutes before this event (including this one) is 4 or more, hold it for the analysts as mule activity, and keep checking the rest."
        },
        {
            "id": "T5", "priority": 5, "enabled": True,
            "text": "If the number of different accounts that sent earlier transfers to the same payee in the 60 minutes before this event is 4 or more, hold it for the analysts as mule activity, and keep checking the rest."
        },
    ],
}

async def check() -> None:
    svc = RuleCompilerService()
    rs = await svc.compile_ruleset(TRAPS)
    by_id = {r.id: r for r in rs.rules}
    for rid in ("T1", "T2", "T3", "T4", "T5"):
        r = by_id[rid]
        print(f"{rid} | tier={r.compiler_tier} | freeze={r.freeze} | stop={r.stop} | when={r.when}")

    assert by_id["T1"].when == {"fact": "counterparty.is_new", "op": "eq", "value": 1}
    assert type(by_id["T1"].when["value"]) is int
    assert by_id["T2"].when["fact"].startswith("unknown.")
    assert by_id["T3"].freeze is True and by_id["T3"].stop is True
    assert by_id["T4"].when["fact"] == "f.senders_to_cp_60m"
    assert by_id["T5"].when["fact"] == "f.payers_60m"
    print("[PASS] ALL 5 HIDDEN-NIGHT LLM TRAPS VERIFIED EXACT!")
    await svc.llm.close()

if __name__ == "__main__":
    asyncio.run(check())
