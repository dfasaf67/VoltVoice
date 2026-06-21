"""VoltVoice — Cases-Router (Modul L).

Workflow-Einträge: Liste (Board), Detail, Editieren, Droppen, Autonomie-Stufe.
Nutzt engine.store. Robust gegen fehlende Felder; nie crashen.
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel

from engine import store

router = APIRouter(prefix="/api", tags=["cases"])

# editierbare Felder via PATCH
_EDITABLE = {"status", "notes", "autonomy_level", "tags", "counterpart_code", "type"}


# ──────────────────────────── Helfer ────────────────────────────

def _partner_name(code: Optional[str]) -> Optional[str]:
    if not code:
        return None
    for p in store.get_bdew():
        if p.get("bdew_code") == code:
            return p.get("name")
    return None


def _customer_name(customer_id: Optional[str]) -> Optional[str]:
    c = store.get_customer(customer_id) if customer_id else None
    return c.get("name") if c else None


def _outcome_for(case: dict) -> Optional[dict]:
    """Outcome eines Case: eingebettet oder über transcript_id aus outcomes.json."""
    if case.get("outcome"):
        return case["outcome"]
    tid = case.get("transcript_id")
    if not tid:
        return None
    for o in store.get_outcomes():
        if o.get("transcript_id") == tid:
            return o
    return None


def _confidence(case: dict) -> Optional[str]:
    tri = case.get("triangulation")
    if isinstance(tri, dict):
        return tri.get("confidence_level")
    return None


def _score_summary(case: dict) -> Optional[str]:
    sc = case.get("score")
    if isinstance(sc, dict):
        return sc.get("summary") or None
    return None


def _project(case: dict) -> dict:
    """Schlanke Board-Projektion eines Case.

    Enthaelt zusaetzlich die Clearing-Call-Felder (symptom/goal/statustext/
    vnb_name/malo_id) sowie die Close-the-loop-Outcome-Felder (diagnosis/
    next_step/plain_note/next_action/vorgangsnummer) — robust gegen fehlende Daten.
    """
    outcome = _outcome_for(case) or {}
    return {
        "case_id": case.get("case_id"),
        "customer_id": case.get("customer_id"),
        "customer_name": _customer_name(case.get("customer_id")),
        "type": case.get("type"),
        "status": case.get("status", "neu"),
        "autonomy_level": case.get("autonomy_level", 0),
        "counterpart_code": case.get("counterpart_code"),
        "counterpart_name": _partner_name(case.get("counterpart_code")),
        "confidence_level": _confidence(case),
        "score_summary": _score_summary(case),
        "outcome_class": outcome.get("outcome_class"),
        "won": outcome.get("won"),
        "tags": case.get("tags", []),
        "created_at": case.get("created_at", 0.0),
        "notes": case.get("notes", ""),
        # Clearing-Call-Kontext (aus fixtures.json / Fall-Akte)
        "symptom": case.get("symptom"),
        "goal": case.get("goal"),
        "statustext": case.get("statustext"),
        "vnb_name": case.get("vnb_name"),
        "malo_id": case.get("malo_id"),
        # Close-the-loop: Ergebnis-Extraktion
        "diagnosis": outcome.get("diagnosis"),
        "next_step": outcome.get("next_step"),
        "plain_note": outcome.get("plain_note"),
        "next_action": outcome.get("next_action"),
        "vorgangsnummer": outcome.get("vorgangsnummer"),
    }


# ──────────────────────────── Endpoints ────────────────────────────

@router.get("/cases")
def list_cases():
    cases = store.get_cases()
    return {"cases": [_project(c) for c in cases], "count": len(cases)}


@router.get("/cases/{case_id}")
def get_case(case_id: str):
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} nicht gefunden")
    customer = store.get_customer(case.get("customer_id"))
    transcript = store.get_transcript(case["transcript_id"]) if case.get("transcript_id") else None
    outcome = _outcome_for(case)
    oc = outcome or {}
    return {
        "case": case,
        "projection": _project(case),
        "customer": customer,
        "counterpart": {
            "bdew_code": case.get("counterpart_code"),
            "name": _partner_name(case.get("counterpart_code")),
        },
        "transcript": transcript,
        "outcome": outcome,
        "score": case.get("score"),
        "followup_mail": case.get("followup_mail"),
        # Clearing-Call-Kontext gebuendelt (aus fixtures.json / Fall-Akte)
        "clearing": {
            "symptom": case.get("symptom"),
            "goal": case.get("goal"),
            "statustext": case.get("statustext"),
            "vnb_name": case.get("vnb_name"),
            "malo_id": case.get("malo_id"),
            "case_title": case.get("case_title"),
            "lieferstelle": case.get("lieferstelle"),
            "zaehlernummer": case.get("zaehlernummer"),
            "anmeldung_datum": case.get("anmeldung_datum"),
            "lieferbeginn": case.get("lieferbeginn"),
        },
        # Close-the-loop: Ergebnis-Extraktion gebuendelt
        "close_loop": {
            "diagnosis": oc.get("diagnosis"),
            "next_step": oc.get("next_step"),
            "plain_note": oc.get("plain_note"),
            "next_action": oc.get("next_action"),
            "vorgangsnummer": oc.get("vorgangsnummer"),
            "corrected_malo": oc.get("corrected_malo"),
            "extracted": oc.get("extracted", {}),
        },
    }


class CasePatch(BaseModel):
    status: Optional[str] = None
    notes: Optional[str] = None
    autonomy_level: Optional[int] = None
    tags: Optional[list[str]] = None
    counterpart_code: Optional[str] = None
    type: Optional[str] = None


@router.patch("/cases/{case_id}")
def patch_case(case_id: str, patch: CasePatch):
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} nicht gefunden")
    changes = {k: v for k, v in patch.model_dump(exclude_none=True).items() if k in _EDITABLE}
    if "autonomy_level" in changes:
        changes["autonomy_level"] = max(0, min(3, int(changes["autonomy_level"])))
    case.update(changes)
    saved = store.save_case(case)
    return {"ok": True, "case": saved, "projection": _project(saved), "changed": list(changes.keys())}


@router.post("/cases/{case_id}/drop")
def drop_case(case_id: str):
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} nicht gefunden")
    case["status"] = "dropped"
    saved = store.save_case(case)
    return {"ok": True, "case_id": case_id, "status": saved.get("status")}


class AutonomyBody(BaseModel):
    autonomy_level: int


@router.post("/cases/{case_id}/autonomy")
def set_autonomy(case_id: str, body: AutonomyBody):
    case = store.get_case(case_id)
    if case is None:
        raise HTTPException(status_code=404, detail=f"Case {case_id} nicht gefunden")
    case["autonomy_level"] = max(0, min(3, int(body.autonomy_level)))
    saved = store.save_case(case)
    return {"ok": True, "case_id": case_id, "autonomy_level": saved.get("autonomy_level")}
