"""Verknuepft die benannten Clearing-Faelle (CASE-A..G) mit ihren Transkripten und
finalisiert sie (Outcome/Diagnose/Status), damit das Fall-Board die Wins zeigt.

Lauf:  cd backend && .venv/bin/python link_cases.py
"""
import engine.store as store
import pipeline.transcript_pipeline as tp

LINK = {
    "CASE-A": "bounced_marktlokation_0",
    "CASE-B": "silent_aperak_0",
    "CASE-C": "wrong_malo_0",
    "CASE-D": "bounced_marktlokation_1",
    "CASE-E": "silent_aperak_1",
    "CASE-F": "wrong_malo_1",
    # CASE-G ist bereits an 'seed' (example-4) gekoppelt
}
STATUS = {
    "diagnose_neue_anlage": "identifiziert",
    "malo_korrigiert": "bestaetigt",
    "in_bearbeitung_vorgangsnummer": "bestaetigt",
    "eskaliert_warten": "in_arbeit",
    "ergebnisoffen": "human_review",
}


def finalize(cid: str, tid: str | None = None):
    case = store.get_case(cid)
    if not case:
        print("?", cid, "fehlt"); return
    tid = tid or case.get("transcript_id")
    t = store.get_transcript(tid) if tid else None
    if not t:
        print("?", cid, "kein Transkript"); return
    case["transcript_id"] = tid
    t["case_id"] = cid
    store.save_transcript(t)
    res = tp.run_case(t, case)
    oc = res.get("outcome", {}) or {}
    case["outcome"] = oc
    case["score"] = res.get("score")
    case["followup_mail"] = res.get("mail")
    case["status"] = STATUS.get(oc.get("outcome_class"), case.get("status"))
    if oc.get("corrected_malo"):
        case["malo_id"] = oc["corrected_malo"]
    store.save_case(case)
    print(f"{cid} -> {tid}: {oc.get('outcome_class')} won={oc.get('won')} action={oc.get('next_action')}")


if __name__ == "__main__":
    for cid, tid in LINK.items():
        finalize(cid, tid)
    finalize("CASE-G")
