"""VoltVoice — Modul CLOSELOOP: E-Mail-Agent (Stub, kein echter Versand).

Nach einem Clearing-Call leitet die Pipeline je nach ``next_action`` eine
Folgeaktion ein. Dieser Stub baut den passenden deutschen E-Mail-Entwurf
(Kunden- oder interne Folge-Mail), loggt die Aktion und gibt ein dict zurueck:

    trigger_email(case, outcome) -> {triggered: True, kind, draft, action, logged_at}

Es wird NICHTS wirklich versendet. ``draft`` ist ein {to, subject, body}-dict.
Crasht nie; degradiert sauber bei fehlenden Feldern.

Die Mail-Texte sind Demo-/Vorgangsbearbeitungs-Niveau (kein Rechtsrat). Eine
KI-Offenlegung wird im Body angefuegt (AI-Act-Bewusstsein, vgl. Architektur).
"""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

logger = logging.getLogger("voltvoice.email_agent")


# ──────────────────────────── Helfer ────────────────────────────


def _as_dict(obj: Any) -> dict:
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


_DISCLOSURE = (
    "\n\nHinweis: Diese Nachricht wurde durch einen KI-gestuetzten "
    "Sprachassistenten im Auftrag von Nomos vorbereitet (Offenlegung gemaess "
    "geltender Vorgaben). Inhalte dienen der Vorgangsbearbeitung und stellen "
    "keinen Rechtsrat dar."
)


def _ctx(case: dict, outcome: dict) -> dict:
    """Sammelt die im Draft genutzten Kontextfelder (mit Defaults)."""
    return {
        "case_id": case.get("case_id") or "",
        "vnb": case.get("vnb_name") or "dem Netzbetreiber",
        "stelle": case.get("lieferstelle") or "der Lieferstelle",
        "malo_alt": case.get("malo_id") or "",
        "zaehler": case.get("zaehlernummer") or "",
        "kunde_email": case.get("customer_email") or case.get("email") or None,
        "diagnosis": outcome.get("diagnosis") or "",
        "next_step": outcome.get("next_step") or "",
        "vorgangsnummer": outcome.get("vorgangsnummer") or "",
        "corrected_malo": outcome.get("corrected_malo") or "",
        "plain_note": outcome.get("plain_note") or "",
    }


# ──────────────────────────── Draft-Builder je next_action ────────────────────────────


def _draft_create_new_anlage(c: dict) -> dict:
    """Kunde muss informiert werden: alte MaLo tot, neue Anlage noetig."""
    subject = f"Ihr Stromanschluss: neue Anlage erforderlich (Vorgang {c['case_id']})"
    body = (
        "Guten Tag,\n\n"
        f"wir haben uns mit {c['vnb']} zu Ihrem Anschluss in {c['stelle']} abgestimmt. "
        "Dabei hat sich herausgestellt, dass der bisherige Zaehler ein temporaerer "
        "Baustromzaehler war und bereits ausgebaut wurde. Die bisherige Marktlokation "
        "ist damit nicht mehr nutzbar.\n\n"
        "Was das fuer Sie bedeutet: Es muss ein neuer Anschluss bzw. eine neue Anlage "
        "eingerichtet werden, bevor wir Sie als Ihr Stromlieferant anmelden koennen. "
        "Wir melden uns mit den naechsten Schritten bei Ihnen.\n\n"
        + (f"Vereinbarter naechster Schritt: {c['next_step']}\n\n" if c["next_step"] else "")
        + "Bei Rueckfragen sind wir gern fuer Sie da.\n\n"
        "Freundliche Gruesse\nIhr Nomos-Team"
        + _DISCLOSURE
    )
    return {"to": c["kunde_email"], "subject": subject, "body": body}


def _draft_email_customer(c: dict) -> dict:
    """Allgemeine Kunden-Folgemail (Rueckmeldung/Klaerung erforderlich)."""
    subject = f"Update zu Ihrem Lieferantenwechsel (Vorgang {c['case_id']})"
    body = (
        "Guten Tag,\n\n"
        f"wir haben Ihren Anschluss in {c['stelle']} mit {c['vnb']} besprochen.\n\n"
        + (f"Ergebnis: {c['diagnosis']}\n\n" if c["diagnosis"] else "")
        + (f"Naechster Schritt: {c['next_step']}\n\n" if c["next_step"] else "")
        + "Wir kommen mit weiteren Informationen auf Sie zu.\n\n"
        "Freundliche Gruesse\nIhr Nomos-Team"
        + _DISCLOSURE
    )
    return {"to": c["kunde_email"], "subject": subject, "body": body}


def _draft_resubmit(c: dict) -> dict:
    """Interne Folge-Mail: Netzanmeldung gegen korrigierte MaLo neu senden."""
    subject = f"Netzanmeldung erneut senden — korrigierte MaLo (Vorgang {c['case_id']})"
    malo = c["corrected_malo"] or "(siehe Notiz)"
    body = (
        "Interne Notiz / Folgeaktion:\n\n"
        f"Netzbetreiber: {c['vnb']}\n"
        f"Lieferstelle: {c['stelle']}\n"
        f"Korrigierte Marktlokation: {malo}\n"
        + (f"(bisher gefuehrt: {c['malo_alt']})\n" if c["malo_alt"] else "")
        + "\nBitte die Netzanmeldung gegen die korrigierte Marktlokation erneut "
        "ausloesen (GPKE/Anmeldung NB).\n\n"
        + (f"Kontext: {c['diagnosis']}\n" if c["diagnosis"] else "")
        + _DISCLOSURE
    )
    return {"to": None, "subject": subject, "body": body}


def _draft_log_and_wait(c: dict) -> dict:
    """Interne Folge-Mail: Vorgangsnummer notiert, auf Rueckmeldung warten."""
    subject = f"Vorgang notiert — warten auf Rueckmeldung (Vorgang {c['case_id']})"
    body = (
        "Interne Notiz / Folgeaktion:\n\n"
        f"Netzbetreiber: {c['vnb']}\n"
        f"Lieferstelle: {c['stelle']}\n"
        + (f"Vorgangsnummer: {c['vorgangsnummer']}\n" if c["vorgangsnummer"] else "")
        + (f"\nStand: {c['plain_note']}\n" if c["plain_note"] else "")
        + "\nKein Neusenden noetig. Auf die zugesagte Rueckmeldung des "
        "Netzbetreibers warten und Vorgang nachhalten.\n"
        + _DISCLOSURE
    )
    return {"to": None, "subject": subject, "body": body}


def _draft_human_review(c: dict) -> dict:
    subject = f"Manuelle Pruefung erforderlich (Vorgang {c['case_id']})"
    body = (
        "Interne Notiz / Folgeaktion:\n\n"
        f"Netzbetreiber: {c['vnb']}\n"
        f"Lieferstelle: {c['stelle']}\n"
        + (f"\nSachstand: {c['plain_note'] or c['diagnosis']}\n" if (c['plain_note'] or c['diagnosis']) else "")
        + "\nBitte manuell pruefen und entscheiden.\n"
        + _DISCLOSURE
    )
    return {"to": None, "subject": subject, "body": body}


# next_action -> (kind, draft-builder)
_DRAFTERS = {
    "create_new_anlage": ("kunde_neue_anlage", _draft_create_new_anlage),
    "email_customer": ("kunde_update", _draft_email_customer),
    "resubmit_registration": ("intern_resubmit", _draft_resubmit),
    "write_malo": ("intern_resubmit", _draft_resubmit),
    "log_and_wait": ("intern_log_and_wait", _draft_log_and_wait),
    "human_review": ("intern_human_review", _draft_human_review),
}


# ──────────────────────────── Public API ────────────────────────────


def trigger_email(case: Any, outcome: Any) -> dict:
    """Stoesst die zur ``outcome.next_action`` passende Folge-Mail an (Stub).

    Baut den deutschen Draft, loggt die Aktion und gibt
    ``{triggered, kind, draft, action, logged_at}`` zurueck. Versendet NICHTS.

    Faellt ``next_action`` auf ``none``/unbekannt, wird kein Draft gebaut
    (``triggered=False``, ``draft=None``).
    """
    case_d = _as_dict(case)
    outcome_d = _as_dict(outcome)
    action = (outcome_d.get("next_action") or "none").strip().lower()

    drafter = _DRAFTERS.get(action)
    if drafter is None:
        logger.info("email_agent: keine Folge-Mail fuer next_action=%r (case=%s)",
                    action, case_d.get("case_id"))
        return {
            "triggered": False,
            "kind": "none",
            "draft": None,
            "action": action,
            "logged_at": time.time(),
        }

    kind, build = drafter
    try:
        draft = build(_ctx(case_d, outcome_d))
    except Exception as exc:  # pragma: no cover - Draft-Bau darf nie crashen
        logger.warning("email_agent: Draft-Bau fehlgeschlagen (%s); Minimaldraft.", exc)
        draft = {
            "to": None,
            "subject": f"Folgeaktion {action} (Vorgang {case_d.get('case_id', '')})",
            "body": (outcome_d.get("plain_note") or outcome_d.get("diagnosis") or "") + _DISCLOSURE,
        }

    logger.info(
        "email_agent: Folge-Mail vorbereitet kind=%s action=%s case=%s to=%s (KEIN Versand)",
        kind, action, case_d.get("case_id"), draft.get("to"),
    )
    return {
        "triggered": True,
        "kind": kind,
        "draft": draft,
        "action": action,
        "logged_at": time.time(),
    }
