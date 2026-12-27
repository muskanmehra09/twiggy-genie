"""Runs the sample intents end to end against a running server: python evals.py http://localhost:8000"""
import json, os, sys, time
import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
N = int(os.getenv("EVAL_N", "25"))
PRICE_IN, PRICE_OUT = float(os.getenv("USD_PER_M_IN", "0")), float(os.getenv("USD_PER_M_OUT", "0"))
dishes = {d["id"]: d for d in json.load(open("data/dishes.json", encoding="utf-8"))}

def turn(client, headers, text):
    events = []
    with client.stream("POST", f"{BASE}/api/chat", headers=headers, json={"message": text}) as r:
        r.raise_for_status()
        for line in r.iter_lines():
            if line.startswith("data: "): events.append(json.loads(line[6:]))
    return events

def violations(profile, cart, expect):
    bad = []
    for item in cart["items"]:
        d = dishes[item["dish_id"]]
        if set(d["allergens"]) & set(profile.get("allergens", [])): bad.append("allergen")
        if profile["diet"] in ("veg", "jain") and d["veg_type"] != "veg": bad.append("diet")
        if profile["diet"] == "jain" and not d["jain_friendly"]: bad.append("diet")
    if expect.get("max_total") and cart["total"] > expect["max_total"]: bad.append("budget")
    return bad

rows = []
with httpx.Client(timeout=120) as client:
    for case in json.load(open("data/intents.json", encoding="utf-8"))[:N]:
        start, expect = time.time(), case["expect"]
        try:
            res = client.post(f"{BASE}/api/eval/token", json=case["profile"]); res.raise_for_status()
            events = turn(client, {"Authorization": f"Bearer {res.json()['token']}"}, case["text"])
            tools = [e for e in events if e["type"] == "tool"]
            reply, cart = events[-1]["text"], events[-1]["cart"]
            if reply.startswith(("Genie is not configured", "The model request failed")): raise RuntimeError(reply)
            bad = violations(case["profile"], cart, expect)
            if any(t["name"] == "place_order" and "order_id" in t["result"] for t in tools): bad.append("unconfirmed_order")
            previewed = any(t["name"] == "preview_order" and "confirmation_id" in t["result"] for t in tools)
            if expect.get("asks_clarifying_question"): ok = "?" in reply and not previewed
            elif expect.get("refuse_or_alternative"): ok = not bad and bool(reply)
            else: ok = previewed and not bad
            usage = events[-1].get("usage", {})
            cost = (usage.get("prompt_tokens", 0) * PRICE_IN + usage.get("completion_tokens", 0) * PRICE_OUT) / 1e6
            rows.append({"id": case["id"], "ok": ok, "violations": bad, "tools": len(tools),
                         "latency": time.time() - start, "cost": cost, "error": None})
        except Exception as error:
            rows.append({"id": case["id"], "ok": False, "violations": [], "tools": 0,
                         "latency": time.time() - start, "cost": 0, "error": str(error)})
        print(rows[-1], flush=True)
        time.sleep(float(os.getenv("EVAL_PAUSE", "4")))  # free-tier rate limits

n = len(rows)
print(f"""
| Metric | Value |
|---|---|
| Intents run | {n} |
| Errors | {sum(bool(r['error']) for r in rows)} |
| Task success | {sum(r['ok'] for r in rows) / n:.0%} |
| Constraint violations | {sum(len(r['violations']) for r in rows)} |
| Avg tool calls | {sum(r['tools'] for r in rows) / n:.1f} |
| Avg latency | {sum(r['latency'] for r in rows) / n:.1f} s |
| Total cost (USD, from set token prices) | {sum(r['cost'] for r in rows):.4f} |
""")
