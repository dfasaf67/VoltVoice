"""VoltVoice End-to-End-Smoke-Test (keyless). Laeuft in-process via TestClient."""
import json
import traceback

from fastapi.testclient import TestClient
import app as appmod

client = TestClient(appmod.app)

PASS, FAIL = 0, 0


def check(name, fn):
    global PASS, FAIL
    try:
        r = fn()
        ok = r is True or (hasattr(r, "status_code") and r.status_code < 400)
        code = getattr(r, "status_code", "-")
        print(f"  {'OK ' if ok else 'ERR'} [{code}] {name}")
        if not ok and hasattr(r, "text"):
            print("       ->", r.text[:200])
        PASS += ok
        FAIL += (not ok)
        return r
    except Exception as e:
        print(f"  ERR [xx] {name}: {e}")
        traceback.print_exc()
        FAIL += 1
        return None


print("=== Registrierte Routen ===")
paths = sorted({getattr(r, "path", str(getattr(r, "prefix", r))) for r in appmod.app.routes})
for p in paths:
    print("   ", p)

print("\n=== Health / Graphen / Quellen ===")
check("GET /api/health", lambda: client.get("/api/health"))
r = check("GET /api/cases", lambda: client.get("/api/cases"))
cases = (r.json().get("cases") if r else []) or []
first_case = cases[0]["case_id"] if cases else None
print(f"     cases={len(cases)} first={first_case}")
if first_case:
    check(f"GET /api/cases/{first_case}", lambda: client.get(f"/api/cases/{first_case}"))
    check("PATCH case (notes)", lambda: client.patch(f"/api/cases/{first_case}", json={"notes": "smoke", "autonomy_level": 2}))
    check("POST autonomy", lambda: client.post(f"/api/cases/{first_case}/autonomy", json={"autonomy_level": 1}))

check("GET /api/graph/strategy", lambda: client.get("/api/graph/strategy"))
check("GET /api/graph/legal", lambda: client.get("/api/graph/legal"))
check("GET /api/sources/bdew", lambda: client.get("/api/sources/bdew"))
check("GET /api/sources/malu", lambda: client.get("/api/sources/malu"))

print("\n=== Triangulation (echter Kunde) ===")
custs = client.get("/api/sources/malu").json()
malu = custs if isinstance(custs, list) else custs.get("records", custs.get("malu", []))
# nimm einen echten Kunden aus customers.json fuer einen erwartbaren Treffer
import engine.store as store
cu = store.get_customers()
sample = next((c for c in cu if c.get("malo_id") and c.get("address")), cu[0] if cu else None)
if sample:
    payload = {"malo_id": sample.get("malo_id"), "meter_number": sample.get("meter_number"),
               "name": sample.get("name"), "address": sample.get("address")}
    r = check("POST /api/sources/triangulate", lambda: client.post("/api/sources/triangulate", json=payload))
    if r and r.status_code < 400:
        print("     ->", json.dumps(r.json(), ensure_ascii=False)[:240])

print("\n=== Pipeline ===")
check("POST /api/pipeline/run", lambda: client.post("/api/pipeline/run"))
check("GET /api/pipeline/results", lambda: client.get("/api/pipeline/results"))
tids = store.list_transcripts()
tid = next((t for t in tids if t != "seed"), tids[0] if tids else None)
print(f"     transcripts={len(tids)} replay={tid}")
if tid:
    r = check(f"POST /api/pipeline/replay/{tid}", lambda: client.post(f"/api/pipeline/replay/{tid}"))
    if r and r.status_code < 400:
        d = r.json()
        ev = d.get("propagation_events") or d.get("events") or []
        print(f"     propagation_events={len(ev)}")
    check(f"GET /api/graph/propagation/{tid}", lambda: client.get(f"/api/graph/propagation/{tid}"))

print("\n=== ElevenLabs (keyless -> Replay/503) ===")
check("GET /api/elevenlabs/signed-url", lambda: client.get("/api/elevenlabs/signed-url"))
r = check("GET /api/elevenlabs/agent-config", lambda: client.get("/api/elevenlabs/agent-config"))
if r and r.status_code < 400:
    cfg = r.json()
    has_tools = "tools" in json.dumps(cfg)
    has_disclosure = "KI" in json.dumps(cfg, ensure_ascii=False) or "ki" in json.dumps(cfg).lower()
    print(f"     agent-config tools={has_tools} disclosure={has_disclosure}")

print("\n=== Voice-Tools (ElevenLabs-Webhooks) ===")
if sample:
    check("POST /voice/tools/identify", lambda: client.post("/voice/tools/identify",
          json={"stated_name": sample.get("name"), "phone_number": sample.get("phone")}))
check("POST /voice/tools/get_legal_basis", lambda: client.post("/voice/tools/get_legal_basis",
      json={"topic": "vollmacht kuendigung"}))

print(f"\n=== ERGEBNIS: {PASS} ok / {FAIL} fehler ===")
