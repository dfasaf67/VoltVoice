"""VoltVoice — Nachfass-Mail (Modul F).

`draft_followup(case, outcome) -> FollowupMail`

Erzeugt die zentrale Nachfass-Mail nach einem Anruf: eine hoefliche, deutsche
Bitte an die Gegenseite (Altlieferant / Netzbetreiber bzw. den Kunden) um die
schriftliche Bestaetigung der Kuendigung/Identifikation. Diese Mail ist der
WICHTIGSTE rechtliche Nachweis (vgl. ARCHITECTURE.md §1 / Spec 05) — wichtiger
als das Audio des Telefonats.

Vorgehen:
1. Laedt `mail_templates.json` ueber den Store (kind=bestaetigung_erbitten).
2. Waehlt eine passende Vorlage (Vollmacht-Variante, wenn Vollmacht im Spiel ist).
3. Fuellt Platzhalter aus Case/Customer (Name, malo_id, Datum).
4. Optional: Verfeinerung des Body per Anthropic-LLM, wenn ein API-Key gesetzt ist.
   Ohne Key -> deterministischer Template-Fallback (Demo laeuft ohne Keys).

Rechtsaussagen in der Mail sind Demo-Niveau, kein Rechtsrat.
"""
from __future__ import annotations

import datetime
from typing import Optional, Union

# ── Kontrakte aus models.py (NICHT neu definieren). Tolerant importieren. ──
try:  # pragma: no cover - abhaengig vom Importpfad (backend/ als cwd)
    from models import Case, CallOutcome, FollowupMail  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.models import Case, CallOutcome, FollowupMail  # type: ignore
    except Exception:  # pragma: no cover
        Case = None  # type: ignore
        CallOutcome = None  # type: ignore
        FollowupMail = None  # type: ignore

# ── Store (Templates + Customer-Lookup). Tolerant importieren. ──
try:  # pragma: no cover
    from engine import store  # type: ignore
except Exception:  # pragma: no cover
    try:
        import store  # type: ignore
    except Exception:  # pragma: no cover
        try:
            from backend.engine import store  # type: ignore
        except Exception:
            store = None  # type: ignore

# ── Settings (API-Key). Tolerant importieren. ──
try:  # pragma: no cover
    from config import settings  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.config import settings  # type: ignore
    except Exception:  # pragma: no cover
        settings = None  # type: ignore


KIND = "bestaetigung_erbitten"

# Fallback-Vorlage, falls mail_templates.json fehlt/leer ist (Store gibt dann []
# zurueck). Damit crasht das Modul nie, auch ohne erzeugte Datendateien.
_HARD_FALLBACK = {
    "id": "tmpl_fallback",
    "kind": KIND,
    "subject": "Bestätigung Lieferantenwechsel — MaLo {malo_id}",
    "body": (
        "Sehr geehrte Damen und Herren,\n\n"
        "im Anschluss an unser Telefonat vom {datum} bitten wir um schriftliche "
        "Bestätigung des Lieferantenwechsels für unseren Kunden {name} "
        "(Marktlokation {malo_id}).\n\n"
        "Grundlage ist § 20a EnWG (Bestätigungspflicht). Eine Textform-Vollmacht "
        "liegt vor und kann auf Wunsch übermittelt werden.\n\n"
        "Bitte senden Sie die Bestätigung an diese Adresse zurück.\n\n"
        "Mit freundlichen Grüßen\n"
        "VoltVoice — KI-Sachbearbeiter (automatisiert erstellt)\n\n"
        "Hinweis: Diese Nachricht wurde von einem KI-Agenten erstellt "
        "(AI Act Art. 50). Demo-Inhalt, kein Rechtsrat."
    ),
}


# ──────────────────────────── Hilfsfunktionen ────────────────────────────


def _to_dict(obj) -> dict:
    """Akzeptiert pydantic-Model ODER dict -> dict. None -> {}."""
    if obj is None:
        return {}
    if hasattr(obj, "model_dump"):
        try:
            return obj.model_dump(mode="json")
        except Exception:
            pass
    if isinstance(obj, dict):
        return obj
    if hasattr(obj, "dict"):
        try:
            return obj.dict()
        except Exception:
            pass
    try:
        return dict(obj)
    except Exception:
        return {}


def _get_customer(customer_id: Optional[str]) -> dict:
    if not customer_id or store is None:
        return {}
    try:
        c = store.get_customer(customer_id)
        return c or {}
    except Exception:
        return {}


def _load_templates() -> list[dict]:
    """Templates aus Store laden (kind=bestaetigung_erbitten). Tolerant."""
    items: list[dict] = []
    if store is not None:
        try:
            raw = store.get_mail_templates()
            if isinstance(raw, list):
                items = [t for t in raw if isinstance(t, dict)]
        except Exception:
            items = []
    # Nur passende Art behalten; wenn nichts passt, Hard-Fallback verwenden.
    matching = [t for t in items if t.get("kind", KIND) == KIND]
    if not matching:
        matching = items or [_HARD_FALLBACK]
    return matching


def _select_template(templates: list[dict], case: dict, customer: dict) -> dict:
    """Waehlt eine Vorlage. Vollmacht-Variante, wenn Vollmacht relevant ist."""
    vollmacht_aktiv = (
        str(customer.get("vollmacht_form") or "none") != "none"
        or "vollmacht" in [str(t).lower() for t in (case.get("tags") or [])]
    )
    by_id = {t.get("id"): t for t in templates}
    if vollmacht_aktiv and "tmpl_vollmacht" in by_id:
        return by_id["tmpl_vollmacht"]
    if "tmpl_standard" in by_id:
        return by_id["tmpl_standard"]
    return templates[0]


def _format_datum() -> str:
    return datetime.date.today().strftime("%d.%m.%Y")


def _placeholders(case: dict, customer: dict) -> dict:
    name = (
        customer.get("name")
        or case.get("customer_name")
        or "unserem Kunden"
    )
    malo_id = (
        customer.get("malo_id")
        or case.get("malo_id")
        or "(unbekannt)"
    )
    return {
        "name": str(name),
        "malo_id": str(malo_id),
        "datum": _format_datum(),
    }


def _fill(text: str, mapping: dict) -> str:
    """Platzhalter {key} ersetzen, ohne bei unbekannten {..} zu crashen."""
    out = text or ""
    for key, val in mapping.items():
        out = out.replace("{" + key + "}", str(val))
    return out


def _recipient(case: dict, customer: dict) -> Optional[str]:
    """Empfaenger: bevorzugt Kunden-E-Mail (Kunde bestaetigt selbst), sonst
    Gegenseite (counterpart). Fuer die Demo reicht eine deterministische Regel."""
    email = customer.get("email")
    if email:
        return str(email)
    # Counterpart ueber BDEW-Code aufloesen, falls Store es kann.
    code = case.get("counterpart_code")
    if code and store is not None:
        try:
            for p in store.get_bdew():
                if isinstance(p, dict) and p.get("bdew_code") == code and p.get("email"):
                    return str(p["email"])
        except Exception:
            pass
    return None


# ──────────────────────────── LLM-Verfeinerung (optional) ────────────────────────────


def _llm_enabled() -> bool:
    return bool(settings is not None and getattr(settings, "ANTHROPIC_API_KEY", ""))


def _refine_with_llm(subject: str, body: str, case: dict, customer: dict) -> tuple[str, str]:
    """Verfeinert Betreff/Body per Anthropic SDK. Bei jedem Fehler oder fehlendem
    Key -> unveraenderte Template-Werte (sauberer Fallback, nie crashen)."""
    if not _llm_enabled():
        return subject, body
    try:
        import anthropic  # type: ignore
    except Exception:
        return subject, body

    model = getattr(settings, "SIM_MODEL", None) or getattr(
        settings, "SCORING_MODEL", "claude-sonnet-4-6"
    )
    system = (
        "Du bist ein praeziser, hoeflicher deutscher Sachbearbeiter im Energie-"
        "Lieferantenwechsel. Du verfeinerst eine Nachfass-Mail, die um die "
        "SCHRIFTLICHE BESTAETIGUNG der Kuendigung/Identifikation bittet (der "
        "zentrale Nachweis). Behalte Betreff-Struktur, Foermlichkeit und alle "
        "Fakten bei. Aendere keine Namen, MaLo-IDs oder Daten. Erfinde keine "
        "Rechtsansprueche; Rechtsbezuege bleiben auf Demo-Niveau. Der Hinweis "
        "auf KI-Erstellung (AI Act Art. 50) MUSS erhalten bleiben. Antworte "
        "AUSSCHLIESSLICH als JSON-Objekt mit den Schluesseln \"subject\" und "
        "\"body\"."
    )
    user = (
        "Verfeinere diese Mail sprachlich (fluessiger, professioneller), ohne "
        "Inhalt/Fakten zu aendern.\n\n"
        f"BETREFF:\n{subject}\n\nBODY:\n{body}"
    )
    try:
        client = anthropic.Anthropic(api_key=settings.ANTHROPIC_API_KEY)
        resp = client.messages.create(
            model=model,
            max_tokens=1024,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        text = ""
        for block in getattr(resp, "content", []) or []:
            if getattr(block, "type", None) == "text":
                text += getattr(block, "text", "")
        text = text.strip()
        if not text:
            return subject, body
        import json as _json
        # JSON-Block extrahieren (toleriert umgebenden Text).
        start = text.find("{")
        end = text.rfind("}")
        if start == -1 or end == -1 or end <= start:
            return subject, body
        parsed = _json.loads(text[start : end + 1])
        new_subject = str(parsed.get("subject") or subject).strip() or subject
        new_body = str(parsed.get("body") or body).strip() or body
        return new_subject, new_body
    except Exception:
        # Netzwerk-/Auth-/Parsing-Fehler -> deterministischer Template-Fallback.
        return subject, body


# ──────────────────────────── Public API ────────────────────────────


def draft_followup(
    case: Union[dict, "Case"],
    outcome: Union[dict, "CallOutcome", None] = None,
) -> "FollowupMail":
    """Entwirft die Nachfass-Mail (Bestaetigung erbitten) fuer einen Case.

    Args:
        case: Case (pydantic) oder dict.
        outcome: CallOutcome (pydantic) oder dict; optional. Nur fuer Kontext
                 (z.B. Template-Wahl); die Mail wird immer erstellt.

    Returns:
        FollowupMail (pydantic, falls models.py verfuegbar) — sonst ein dict mit
        denselben Feldern (tolerant, falls models nicht importierbar).
    """
    case_d = _to_dict(case)
    _outcome_d = _to_dict(outcome)  # noqa: F841 — Kontext, derzeit nicht erforderlich
    customer_d = _get_customer(case_d.get("customer_id"))

    templates = _load_templates()
    tmpl = _select_template(templates, case_d, customer_d)

    mapping = _placeholders(case_d, customer_d)
    subject = _fill(tmpl.get("subject", _HARD_FALLBACK["subject"]), mapping)
    body = _fill(tmpl.get("body", _HARD_FALLBACK["body"]), mapping)

    # Optionale LLM-Verfeinerung (mit Key); sonst Template unveraendert.
    subject, body = _refine_with_llm(subject, body, case_d, customer_d)

    to = _recipient(case_d, customer_d)
    case_id = case_d.get("case_id")

    payload = {
        "case_id": case_id,
        "to": to,
        "subject": subject,
        "body": body,
        "kind": KIND,
    }

    if FollowupMail is not None:
        try:
            return FollowupMail(**payload)
        except Exception:
            pass
    return payload  # type: ignore[return-value]
