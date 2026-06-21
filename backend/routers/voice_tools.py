"""VoltVoice — Modul J: ElevenLabs-Tool-Webhooks.

ElevenLabs Conversational AI ruft diese HTTP-Endpunkte waehrend eines Gespraechs auf
(siehe docs/extract/06_elevenlabs_rtc.md §B.3/§B.4). Jeder Endpunkt nimmt die vom LLM
extrahierten Parameter als JSON entgegen und antwortet mit HTTP 200 + JSON, das der
Agent direkt in seiner naechsten Aussage verwenden kann.

Endpunkte (KEIN /api-Prefix — die Webhook-URLs zeigen direkt auf /voice/tools/*):
  POST /voice/tools/identify            -> Triangulation gegen Stammdaten (Modul A)
  POST /voice/tools/get_legal_basis     -> Rechtsgraph-Abfrage (Modul B)
  POST /voice/tools/log_outcome         -> Outcome speichern + Case-Status aktualisieren
  POST /voice/tools/draft_followup_mail -> Nachfass-Mail entwerfen (Modul F)

Auth: Bearer-Token im Authorization-Header == f"Bearer {settings.VOICE_AGENT_SECRET}".
In der Demo TOLERANT: fehlt der Header, wird trotzdem mit 200 geantwortet, aber das Feld
`unauthenticated`/`auth` im Response markiert das. Ein FALSCHES Token wird mit 401
abgewiesen. So bleibt die Demo ohne konfiguriertes Secret lauffaehig, ein aktiv falsches
Token wird aber erkannt.

Robustheit: Die Engine-Module (A/B/F) werden LAZY importiert. Fehlt ein Modul oder wirft
es, faellt der Endpunkt auf einen deterministischen Wert zurueck und antwortet trotzdem
mit 200 — ElevenLabs darf nie eine 5xx zu sehen bekommen, sonst bricht der Dialog.

Rechtliche Inhalte sind Demo-Niveau (kein Rechtsrat).
"""
from __future__ import annotations

from typing import Optional

from fastapi import APIRouter, Header
from pydantic import BaseModel

try:  # zentrale Settings (Konvergenz-Datei, nicht hier definiert)
    from config import settings  # type: ignore
except Exception:  # pragma: no cover - Importpfad-Toleranz
    try:
        from backend.config import settings  # type: ignore
    except Exception:  # letzter Fallback: minimaler Stub, damit nichts crasht
        class _S:  # type: ignore
            VOICE_AGENT_SECRET = "dev-secret"
        settings = _S()  # type: ignore

# Store (Modul L) — Stammdaten, Cases, Outcomes.
try:
    from engine import store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store  # type: ignore
    except Exception:
        store = None  # type: ignore

# Geteilte Kontrakte (models.py) — optional, nur fuer Typkonstruktion.
try:
    import models as _models  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend import models as _models  # type: ignore
    except Exception:
        _models = None  # type: ignore


router = APIRouter(tags=["voice-tools"])


# ──────────────────────────── Auth-Helfer ────────────────────────────


def _check_auth(authorization: Optional[str]) -> dict:
    """Prueft den Bearer-Token tolerant.

    Rueckgabe-dict:
      {"ok": True,  "unauthenticated": False}  -> korrektes Token
      {"ok": True,  "unauthenticated": True }  -> Header fehlt (Demo-tolerant, 200)
      {"ok": False, ...}                       -> Header vorhanden, aber FALSCH (401)
    """
    expected = f"Bearer {getattr(settings, 'VOICE_AGENT_SECRET', 'dev-secret')}"
    if not authorization or not authorization.strip():
        # Header fehlt komplett -> Demo-tolerant durchlassen, aber markieren.
        return {"ok": True, "unauthenticated": True}
    if authorization.strip() == expected:
        return {"ok": True, "unauthenticated": False}
    # Header vorhanden, aber falsch -> ablehnen.
    return {"ok": False, "unauthenticated": True}


def _unauthorized() -> dict:
    return {
        "ok": False,
        "error": "unauthorized",
        "message": "Ungueltiges Bearer-Token.",
        "auth": {"authenticated": False},
    }


# ──────────────────────────── Lazy Engine-Loader ────────────────────────────


def _load(modname: str):
    """Importiert engine.<modname> lazy. None wenn (noch) nicht vorhanden."""
    try:
        mod = __import__(f"engine.{modname}", fromlist=[modname])
        return mod
    except Exception:
        try:
            mod = __import__(f"backend.engine.{modname}", fromlist=[modname])
            return mod
        except Exception:
            return None


def _to_dict(obj) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json")
        except Exception:
            pass
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:
            pass
    try:
        return dict(obj)
    except Exception:
        return {}


# ──────────────────────────── Request-Modelle ────────────────────────────
# Tolerant: alle Felder optional, damit ein unvollstaendiger ElevenLabs-Payload nie
# einen 422-Validierungsfehler ausloest (der den Dialog abbrechen wuerde).


class IdentifyRequest(BaseModel):
    phone_number: Optional[str] = None
    stated_name: Optional[str] = None
    phone: Optional[str] = None          # Alias-Toleranz
    malo: Optional[str] = None
    malo_id: Optional[str] = None
    meter: Optional[str] = None
    meter_number: Optional[str] = None
    address: Optional[str] = None
    birthdate: Optional[str] = None


class GetLegalBasisRequest(BaseModel):
    topic: Optional[str] = None
    contact_id: Optional[str] = None


class LogOutcomeRequest(BaseModel):
    conversation_id: Optional[str] = None
    case_id: Optional[str] = None
    contact_id: Optional[str] = None
    outcome_summary: Optional[str] = None
    outcome_class: Optional[str] = None
    sentiment: Optional[str] = "neutral"
    won: Optional[bool] = None


class DraftFollowupMailRequest(BaseModel):
    contact_id: Optional[str] = None
    case_id: Optional[str] = None
    email_address: Optional[str] = None
    key_points: Optional[list[str]] = None


class SpellForDictationRequest(BaseModel):
    # Tolerant: alle Felder optional, damit ein unvollstaendiger Payload nie 422 wirft.
    value: Optional[str] = None
    mode: Optional[str] = "digits"   # "digits" (ziffernweise) | "nato" (Buchstabieralphabet)


class ReadbackConfirmRequest(BaseModel):
    expected: Optional[str] = None   # was der Agent vorher angesagt/erwartet hat
    heard: Optional[str] = None      # was der Clerk genannt hat (vom ASR transkribiert)


# ──────────────────────────── identify ────────────────────────────


@router.post("/voice/tools/identify")
async def identify(
    req: IdentifyRequest,
    authorization: Optional[str] = Header(default=None),
):
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    # Eingabefelder normalisieren (Alias-Toleranz).
    stated_name = req.stated_name
    phone = req.phone_number or req.phone
    malo = req.malo_id or req.malo
    meter = req.meter_number or req.meter

    base = {
        "auth": {"authenticated": not auth["unauthenticated"]},
        "stated_name": stated_name,
    }

    # Stammdaten aus dem Store ziehen (tolerant).
    customers: list = []
    malu: list = []
    if store is not None:
        try:
            customers = store.get_customers() or []
        except Exception:
            customers = []
        try:
            malu = store.get_malu() or []
        except Exception:
            malu = []

    tri = _load("triangulation")
    result_dict: dict = {}

    # Triangulation versuchen (Modul A). Erwartete Signatur:
    #   triangulate(inp: TriangulationInput, malu, customers) -> TriangulationResult
    if tri is not None and hasattr(tri, "triangulate"):
        try:
            inp = _build_triangulation_input(
                name=stated_name, malo=malo, meter=meter,
                address=req.address, birthdate=req.birthdate,
            )
            res = tri.triangulate(inp, malu, customers)
            result_dict = _to_dict(res)
        except Exception:
            result_dict = {}

    if result_dict:
        # Kontakt (Kunde) anhand des MaLo/Triangulations-Ergebnisses auflesen.
        contact = _resolve_contact(result_dict, customers, phone, stated_name)
        conf = result_dict.get("confidence_level") or result_dict.get("confidence")
        known = bool(contact)
        return {
            **base,
            "triangulation": result_dict,
            "confidence_level": conf,
            "score": result_dict.get("score", 0.0),
            "recommended_action": result_dict.get("recommended_action", ""),
            "contact_id": (contact or {}).get("customer_id"),
            "full_name": (contact or {}).get("name"),
            "malo_id": result_dict.get("malo_id") or (contact or {}).get("malo_id"),
            "known_to_system": known,
            "preferred_language": "de",
            "degraded": False,
        }

    # ── Deterministischer Fallback (kein Triangulations-Modul / kein Match) ──
    contact = _fallback_match(customers, phone, stated_name, malo, meter)
    if contact:
        return {
            **base,
            "contact_id": contact.get("customer_id"),
            "full_name": contact.get("name"),
            "malo_id": contact.get("malo_id"),
            "known_to_system": True,
            "preferred_language": "de",
            "confidence_level": "B",
            "recommended_action": "zusatzabfrage",
            "degraded": True,
            "note": "Fallback-Abgleich ohne Triangulations-Engine (Demo).",
        }

    return {
        **base,
        "contact_id": None,
        "full_name": None,
        "malo_id": malo,
        "known_to_system": False,
        "preferred_language": "de",
        "confidence_level": "REJECT",
        "recommended_action": "weitere_daten_erfragen",
        "degraded": True,
        "note": "Kein Treffer in den Stammdaten (Demo).",
    }


def _build_triangulation_input(name=None, malo=None, meter=None, address=None, birthdate=None):
    """Baut ein TriangulationInput (models.py) wenn verfuegbar, sonst ein dict."""
    addr_obj = None
    if address and _models is not None and hasattr(_models, "Address"):
        try:
            addr_obj = _models.Address(street=str(address))
        except Exception:
            addr_obj = None
    payload = {
        "malo_id": malo,
        "meter_number": meter,
        "name": name,
        "birthdate": birthdate,
        "address": addr_obj,
    }
    if _models is not None and hasattr(_models, "TriangulationInput"):
        try:
            return _models.TriangulationInput(**payload)
        except Exception:
            pass
    # Fallback: schlichtes Objekt mit Attributzugriff.
    return type("TI", (), payload)()


def _resolve_contact(tri_dict: dict, customers: list, phone, stated_name) -> Optional[dict]:
    """Findet den Kunden, dessen malo_id zum Triangulations-Ergebnis passt."""
    malo = tri_dict.get("malo_id")
    if malo:
        for c in customers:
            if c.get("malo_id") == malo:
                return c
    return _fallback_match(customers, phone, stated_name, malo, None)


def _fallback_match(customers: list, phone, stated_name, malo, meter) -> Optional[dict]:
    """Einfacher deterministischer Abgleich: exakte MaLo/Zaehler/Telefon, dann Name-Substring."""
    if malo:
        for c in customers:
            if c.get("malo_id") and c.get("malo_id") == malo:
                return c
    if meter:
        for c in customers:
            if c.get("meter_number") and c.get("meter_number") == meter:
                return c
    if phone:
        norm = _norm_phone(phone)
        for c in customers:
            if c.get("phone") and _norm_phone(c["phone"]) == norm:
                return c
    if stated_name:
        needle = stated_name.strip().lower()
        if needle:
            for c in customers:
                nm = (c.get("name") or "").lower()
                if needle in nm or nm in needle:
                    return c
    return None


def _norm_phone(p: str) -> str:
    return "".join(ch for ch in str(p) if ch.isdigit())


# ──────────────────────────── get_legal_basis ────────────────────────────


@router.post("/voice/tools/get_legal_basis")
async def get_legal_basis(
    req: GetLegalBasisRequest,
    authorization: Optional[str] = Header(default=None),
):
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    topic = (req.topic or "").strip()
    base = {"auth": {"authenticated": not auth["unauthenticated"]}, "topic": topic}

    if not topic:
        return {
            **base,
            "legal_basis": "",
            "talking_points": ["Bitte nennen Sie kurz Ihr Anliegen."],
            "summary": "Kein Thema angegeben.",
            "citations": [],
            "degraded": True,
            "disclaimer": "Demo-Niveau, kein Rechtsrat.",
        }

    legal = _load("legal_graph")
    if legal is not None and hasattr(legal, "query_legal"):
        try:
            res = legal.query_legal(topic, {})
            d = _to_dict(res)
            if d:
                return {
                    **base,
                    "legal_basis": d.get("claim") or d.get("summary", ""),
                    "talking_points": d.get("talking_points", []),
                    "norms": d.get("norms", []),
                    "summary": d.get("summary", ""),
                    "citations": d.get("citations", []),
                    "confidence": d.get("confidence", "b"),
                    "degraded": False,
                    "disclaimer": "Demo-Niveau, kein Rechtsrat.",
                }
        except Exception:
            pass

    # ── Deterministischer Fallback aus legal_rules.json ──
    return _legal_fallback(topic, base)


def _legal_fallback(topic: str, base: dict) -> dict:
    rules: list = []
    if store is not None:
        try:
            rules = store.get_legal_rules() or []
        except Exception:
            rules = []

    needle = topic.lower()
    hits = []
    for r in rules:
        hay = " ".join(
            str(r.get(k, "")) for k in ("fact", "norm", "result")
        ).lower()
        tags = " ".join(str(t) for t in (r.get("tags") or [])).lower()
        if needle in hay or needle in tags or any(
            w in hay or w in tags for w in needle.split() if len(w) > 3
        ):
            hits.append(r)

    if hits:
        norms = [r.get("norm", "") for r in hits if r.get("norm")]
        points = []
        for r in hits[:3]:
            res = r.get("result") or r.get("fact") or ""
            if res:
                points.append(res)
        return {
            **base,
            "legal_basis": norms[0] if norms else "",
            "talking_points": points or ["Wir handeln auf vertraglicher Grundlage."],
            "norms": norms,
            "summary": (hits[0].get("result") or hits[0].get("fact") or ""),
            "citations": norms,
            "confidence": "c",
            "degraded": True,
            "disclaimer": "Demo-Niveau, kein Rechtsrat.",
        }

    return {
        **base,
        "legal_basis": "Art. 6 Abs. 1 lit. b DSGVO (Vertragserfuellung)",
        "talking_points": [
            "Der Kunde hat uns mit dem Lieferantenwechsel beauftragt.",
            "Wir bitten lediglich um die Bestaetigung der Kuendigung.",
        ],
        "norms": ["Art. 6 Abs. 1 lit. b DSGVO"],
        "summary": "Die Verarbeitung ist zur Vertragserfuellung erforderlich.",
        "citations": ["Art. 6 Abs. 1 lit. b DSGVO"],
        "confidence": "c",
        "degraded": True,
        "disclaimer": "Demo-Niveau, kein Rechtsrat.",
    }


# ──────────────────────────── log_outcome ────────────────────────────


@router.post("/voice/tools/log_outcome")
async def log_outcome(
    req: LogOutcomeRequest,
    authorization: Optional[str] = Header(default=None),
):
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    base = {"auth": {"authenticated": not auth["unauthenticated"]}}

    # Outcome-Klasse ableiten (tolerant gegen freie Eingaben).
    outcome_class = _map_outcome_class(req.outcome_class, req.sentiment, req.won)
    won = req.won if req.won is not None else (outcome_class == "bestaetigt")

    outcome_dict = {
        "case_id": req.case_id,
        "transcript_id": req.conversation_id,
        "won": bool(won),
        "outcome_class": outcome_class,
        "summary": req.outcome_summary or "",
        "mail_required": outcome_class != "bestaetigt",
    }

    saved = outcome_dict
    persisted = False
    if store is not None:
        try:
            # Outcome-Objekt (models.py) bauen, falls verfuegbar.
            obj = outcome_dict
            if _models is not None and hasattr(_models, "CallOutcome"):
                try:
                    obj = _models.CallOutcome(**outcome_dict)
                except Exception:
                    obj = outcome_dict
            saved = _to_dict(store.save_outcome(obj)) or outcome_dict
            persisted = True
        except Exception:
            persisted = False

    # Case-Status aktualisieren (best effort).
    case_updated = False
    new_status = None
    if store is not None and req.case_id:
        try:
            case = store.get_case(req.case_id)
            if case:
                new_status = _status_for_outcome(outcome_class)
                if new_status:
                    case["status"] = new_status
                if not case.get("transcript_id") and req.conversation_id:
                    case["transcript_id"] = req.conversation_id
                store.save_case(case)
                case_updated = True
        except Exception:
            case_updated = False

    return {
        **base,
        "logged": True,
        "persisted": persisted,
        "record_id": saved.get("transcript_id") or req.conversation_id,
        "outcome_class": outcome_class,
        "case_id": req.case_id,
        "case_status": new_status,
        "case_updated": case_updated,
        "degraded": not persisted,
    }


def _map_outcome_class(raw: Optional[str], sentiment: Optional[str], won: Optional[bool]) -> str:
    valid = {
        "bestaetigt", "vollmacht_verlangt", "nur_schriftlich",
        "identifikation_gescheitert", "abgelehnt", "human_review",
    }
    if raw:
        r = raw.strip().lower()
        if r in valid:
            return r
        # weiche Zuordnung aus freiem Text
        if "vollmacht" in r:
            return "vollmacht_verlangt"
        if "schrift" in r:
            return "nur_schriftlich"
        if "ident" in r:
            return "identifikation_gescheitert"
        if "ablehn" in r or "abgelehnt" in r:
            return "abgelehnt"
        if "review" in r or "mensch" in r or "eskal" in r:
            return "human_review"
        if "bestaet" in r or "bestät" in r or "erfolg" in r:
            return "bestaetigt"
    if won is True:
        return "bestaetigt"
    if won is False:
        return "abgelehnt"
    if sentiment == "negative":
        return "abgelehnt"
    return "human_review"


def _status_for_outcome(outcome_class: str) -> Optional[str]:
    mapping = {
        "bestaetigt": "bestaetigt",
        "vollmacht_verlangt": "human_review",
        "nur_schriftlich": "human_review",
        "identifikation_gescheitert": "human_review",
        "abgelehnt": "abgebrochen",
        "human_review": "human_review",
    }
    return mapping.get(outcome_class)


# ──────────────────────────── draft_followup_mail ────────────────────────────


@router.post("/voice/tools/draft_followup_mail")
async def draft_followup_mail(
    req: DraftFollowupMailRequest,
    authorization: Optional[str] = Header(default=None),
):
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    base = {"auth": {"authenticated": not auth["unauthenticated"]}}

    # Case + Outcome aus dem Store ziehen (tolerant).
    case = None
    outcome = None
    if store is not None and req.case_id:
        try:
            case = store.get_case(req.case_id)
        except Exception:
            case = None
        try:
            for o in (store.get_outcomes() or []):
                if o.get("case_id") == req.case_id:
                    outcome = o
                    break
        except Exception:
            outcome = None

    fm = _load("followup_mail")
    if fm is not None and hasattr(fm, "draft_followup"):
        try:
            res = fm.draft_followup(case, outcome)
            d = _to_dict(res)
            if d:
                # Ziel-Mail ggf. mit der vom Nutzer genannten Adresse ueberschreiben.
                if req.email_address:
                    d["to"] = req.email_address
                return {
                    **base,
                    "draft_id": f"draft_{req.case_id or 'demo'}",
                    "status": "created",
                    "to": d.get("to") or req.email_address,
                    "preview_subject": d.get("subject", ""),
                    "subject": d.get("subject", ""),
                    "body": d.get("body", ""),
                    "kind": d.get("kind", "bestaetigung_erbitten"),
                    "degraded": False,
                }
        except Exception:
            pass

    # ── Deterministischer Template-Fallback ──
    return _mail_fallback(req, case, base)


def _mail_fallback(req: DraftFollowupMailRequest, case: Optional[dict], base: dict) -> dict:
    to = req.email_address
    if not to and case:
        cid = case.get("customer_id")
        if cid and store is not None:
            try:
                cust = store.get_customer(cid)
                if cust:
                    to = cust.get("email")
            except Exception:
                pass

    points = req.key_points or []
    bullet_block = ""
    if points:
        bullet_block = "\n".join(f"- {p}" for p in points) + "\n\n"

    subject = "Bestaetigung Ihres Lieferantenwechsels"
    body = (
        "Sehr geehrte Damen und Herren,\n\n"
        "vielen Dank fuer das Gespraech. Wie besprochen fassen wir die wichtigsten "
        "Punkte zusammen und bitten um Ihre Bestaetigung des Lieferantenwechsels:\n\n"
        f"{bullet_block}"
        "Bitte bestaetigen Sie uns kurz schriftlich, dass die Kuendigung beim "
        "bisherigen Lieferanten vorgemerkt ist.\n\n"
        "Mit freundlichen Gruessen\n"
        "Ihr VoltVoice-Team\n\n"
        "(Hinweis: Diese Nachricht wurde im Rahmen einer Demo erstellt — kein Rechtsrat.)"
    )

    return {
        **base,
        "draft_id": f"draft_{req.case_id or 'demo'}",
        "status": "created",
        "to": to,
        "preview_subject": subject,
        "subject": subject,
        "body": body,
        "kind": "bestaetigung_erbitten",
        "degraded": True,
        "note": "Template-Fallback ohne Mail-Engine (Demo).",
    }


# ──────────────────────────── Ziffern-/Buchstabier-Hilfen ────────────────────────────
# In den echten Calls (recordings/example-1..4) werden MaLo, Zaehlernummer und
# Vorgangsnummer IMMER Zeichen fuer Zeichen angesagt und zurueckgelesen. Diese Helfer
# erzeugen den deutschen, ziffernweisen Sprechtext mit Pausen-Markern (Ellipse "…"),
# gruppiert in 3er-/4er-Bloecke, damit der Clerk mitschreiben kann.
# WICHTIG: Der Sprechtext nutzt AUSSCHLIESSLICH Satzzeichen/Ellipsen als Pausen —
# NIEMALS XML-/`<break>`-Tags (die wuerden von der TTS woertlich vorgelesen) — und
# echte deutsche Umlaute (ä/ö/ü/ß), nie ae/oe/ue/ss.

_DIGIT_WORDS = {
    "0": "null", "1": "eins", "2": "zwei", "3": "drei", "4": "vier",
    "5": "fünf", "6": "sechs", "7": "sieben", "8": "acht", "9": "neun",
}

# NATO/ICAO-Buchstabieralphabet (in den Calls werden Buchstaben oft schlicht als
# Buchstabe genannt — "K R T" —; NATO macht sie ueber Funk/Leitung eindeutig).
_NATO_WORDS = {
    "A": "Alpha", "B": "Bravo", "C": "Charlie", "D": "Delta", "E": "Echo",
    "F": "Foxtrot", "G": "Golf", "H": "Hotel", "I": "India", "J": "Juliett",
    "K": "Kilo", "L": "Lima", "M": "Mike", "N": "November", "O": "Oscar",
    "P": "Papa", "Q": "Quebec", "R": "Romeo", "S": "Sierra", "T": "Tango",
    "U": "Uniform", "V": "Victor", "W": "Whiskey", "X": "X-Ray",
    "Y": "Yankee", "Z": "Zulu",
}


def _spell_char(ch: str, mode: str) -> str:
    """Wandelt EIN Zeichen in seinen gesprochenen deutschen Ausdruck um."""
    if ch.isdigit():
        return _DIGIT_WORDS.get(ch, ch)
    up = ch.upper()
    if up.isalpha():
        if mode == "nato" and up in _NATO_WORDS:
            return _NATO_WORDS[up]
        # Modus "digits": Buchstaben werden trotzdem als Buchstabe genannt
        # (wie in example-4: "eins K R T ..."). NATO nur, wenn ausdruecklich gewuenscht.
        return up
    return ch


def _significant_chars(value: str) -> list[str]:
    """Filtert Leerzeichen/Trenner heraus; behaelt Ziffern und Buchstaben."""
    return [c for c in str(value) if c.isalnum()]


def spell_for_dictation_core(value: Optional[str], mode: Optional[str]) -> dict:
    """Erzeugt den ziffernweisen Sprechtext mit Pausen-Markern (deterministisch, kein LLM)."""
    mode_norm = (mode or "digits").strip().lower()
    if mode_norm not in ("digits", "nato"):
        mode_norm = "digits"

    chars = _significant_chars(value or "")
    per_digit = [
        {"char": c, "spoken": _spell_char(c, mode_norm)} for c in chars
    ]

    if not per_digit:
        return {
            "spoken": "",
            "per_digit": [],
            "groups": [],
            "mode": mode_norm,
            "degraded": True,
            "note": "Kein zu buchstabierender Wert uebergeben.",
        }

    # In Gruppen zu 3-4 buendeln (3er bevorzugt; letzte Gruppe darf bis 4 wachsen,
    # damit kein einzelnes Zeichen allein steht).
    groups: list[list[dict]] = []
    i = 0
    n = len(per_digit)
    while i < n:
        rest = n - i
        size = 4 if rest == 4 else 3
        if rest < 3:
            size = rest
        groups.append(per_digit[i:i + size])
        i += size
    # Falls am Ende ein 1er-Rest entstand, an die vorletzte Gruppe anhaengen.
    if len(groups) >= 2 and len(groups[-1]) == 1:
        groups[-2].extend(groups[-1])
        groups.pop()

    # Sprechtext: Zeichen mit ", " getrennt, Gruppen mit Ellipse "…" als Pause.
    # NUR Satzzeichen/Ellipsen als Pausen — KEINE XML-/`<break>`-Tags, die die TTS
    # sonst woertlich vorliest. Nach jeder Gruppe eine etwas laengere Pause
    # (Doppel-Ellipse), damit der Clerk Zeit zum Mitschreiben hat.
    group_strings = [", ".join(d["spoken"] for d in g) for g in groups]
    spoken = " …… ".join(group_strings)

    return {
        "spoken": spoken,
        "per_digit": per_digit,
        "groups": [[d["char"] for d in g] for g in groups],
        "mode": mode_norm,
        "degraded": False,
    }


# ──────────────────────────── spell_for_dictation ────────────────────────────


@router.post("/voice/tools/spell_for_dictation")
async def spell_for_dictation(
    req: SpellForDictationRequest,
    authorization: Optional[str] = Header(default=None),
):
    """Liefert eine ID/Zahl ziffernweise mit Pausen-Markern, gruppiert zu 3-4.

    Der Agent nutzt das, um MaLo/Zaehlernummer/Vorgangsnummer so anzusagen, dass
    der Clerk sie mitschreiben kann (wie in den echten Recordings).
    """
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    base = {"auth": {"authenticated": not auth["unauthenticated"]}}
    result = spell_for_dictation_core(req.value, req.mode)
    return {**base, **result}


# ──────────────────────────── readback_confirm ────────────────────────────


def _normalize_for_compare(value: Optional[str]) -> list[str]:
    """Reduziert auf alphanumerische Zeichen in Grossschrift fuer den Positionsvergleich.

    Toleriert auch ausgeschriebene deutsche Ziffernwoerter ("eins" -> "1"), damit
    ein ASR-Transkript wie 'drei null fuenf neun' direkt mit '3059' vergleichbar ist.
    """
    if value is None:
        return []
    s = str(value)
    # Ziffernwoerter -> Ziffern (tolerant gegen Umlaut-Varianten).
    word_map = {
        "null": "0", "eins": "1", "ein": "1", "zwei": "2", "zwo": "2",
        "drei": "3", "vier": "4", "fuenf": "5", "fünf": "5", "funf": "5",
        "sechs": "6", "sieben": "7", "acht": "8", "neun": "9",
    }
    tokens = s.replace(",", " ").replace(".", " ").replace("-", " ").split()
    if tokens and any(t.lower().strip() in word_map for t in tokens):
        out: list[str] = []
        for t in tokens:
            key = t.lower().strip()
            if key in word_map:
                out.append(word_map[key])
            else:
                out.extend(c.upper() for c in t if c.isalnum())
        return out
    return [c.upper() for c in s if c.isalnum()]


@router.post("/voice/tools/readback_confirm")
async def readback_confirm(
    req: ReadbackConfirmRequest,
    authorization: Optional[str] = Header(default=None),
):
    """Vergleicht das Gehoerte mit dem Erwarteten Zeichen fuer Zeichen.

    Liefert match=True/False, die abweichenden Positionen und einen fertig
    formulierten Korrektur-Sprechtext, den der Agent direkt sagen kann.
    """
    auth = _check_auth(authorization)
    if not auth["ok"]:
        return _unauthorized()

    base = {"auth": {"authenticated": not auth["unauthenticated"]}}

    exp = _normalize_for_compare(req.expected)
    heard = _normalize_for_compare(req.heard)

    if not exp and not heard:
        return {
            **base,
            "match": False,
            "mismatched_positions": [],
            "expected_normalized": "",
            "heard_normalized": "",
            "spoken_correction": "Mir liegt noch keine Nummer zum Abgleich vor. Koennen Sie sie bitte noch einmal ansagen?",
            "degraded": True,
        }

    mismatched: list[dict] = []
    longest = max(len(exp), len(heard))
    for idx in range(longest):
        e = exp[idx] if idx < len(exp) else None
        h = heard[idx] if idx < len(heard) else None
        if e != h:
            mismatched.append({
                "position": idx + 1,   # 1-basiert, menschenlesbar
                "expected": e,
                "heard": h,
            })

    match = len(mismatched) == 0 and len(exp) == len(heard) and bool(exp)

    if match:
        # Bestaetigung: korrekt zurueckgelesen.
        spell = spell_for_dictation_core("".join(exp), "digits")
        spoken_correction = (
            f"Genau, das stimmt: {spell['spoken']}. Vielen Dank."
        )
    else:
        # Abweichung: die korrekte (erwartete) Nummer noch einmal ziffernweise ansagen.
        spell = spell_for_dictation_core("".join(exp), "digits")
        if len(exp) != len(heard):
            spoken_correction = (
                "Da ist mir glaube ich ein Fehler unterlaufen. "
                f"Ich lese sie noch einmal ganz langsam vor: {spell['spoken']}. "
                "Habe ich sie jetzt richtig?"
            )
        else:
            positions = ", ".join(str(m["position"]) for m in mismatched)
            spoken_correction = (
                f"Eine kleine Korrektur an Stelle {positions}. "
                f"Richtig ist: {spell['spoken']}. Stimmt das so?"
            )

    return {
        **base,
        "match": match,
        "mismatched_positions": mismatched,
        "expected_normalized": "".join(exp),
        "heard_normalized": "".join(heard),
        "spoken_correction": spoken_correction,
        "degraded": False,
    }
