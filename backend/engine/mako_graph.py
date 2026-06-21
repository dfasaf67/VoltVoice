"""VoltVoice — MaKo-Prozesswissen (Modul MAKO, Realignment v2).

Klärfall-Wissen für ausgehende Clearing-Calls beim Netzbetreiber (Nomos-Task).
Lädt `data/mako_rules.json` (via `engine.store.load_json('mako_rules')`) und beantwortet
zu einem Symptom/Statustext ODER einem ganzen Case das beste Fehlerbild.

Öffentliche API:
  * ``query_mako(symptom_or_case) -> MaKoResult``
        Akzeptiert einen str (Symptom/Statustext) ODER ein Case-dict. Matcht über
        ``symptom_keys``/Schlagworte das passendste Fehlerbild und liefert
        ``likely_diagnosis``, ``diagnosis_hypotheses``, ``next_steps``,
        ``talking_points`` (deutsch, fürs Telefon), einen ``glossary``-Auszug der
        relevanten Begriffe und den ``path`` (getroffene mako_rule-ids).
  * ``glossary() -> dict``      — alle Begriffe (CHEATSHEET-Glossar).
  * ``mako_as_graph() -> dict`` — {nodes, edges}: Symptom→Diagnose→nächster-Schritt
        als Knoten/Kanten für die Visualisierung.

Robust & keyless: kein LLM, kein Netz. Fehlt die Datendatei oder ist sie kaputt,
degradiert das Modul auf einen kleinen eingebauten Default-Regelsatz statt zu crashen.
Deutsch. Hinweise sind Demo-Niveau, kein verbindlicher Prozessrat.
"""
from __future__ import annotations

import re
from typing import Any, Optional

# ──────────────────────────── Geteilte Kontrakte (tolerant) ────────────────────────────
# MaKoResult aus models.py. Falls der Importpfad abweicht, fällt das Modul auf ein
# internes Leichtgewicht-Surrogat zurück (gleiche Felder), damit es nie crasht.
try:  # pragma: no cover - abhängig vom Lauf-Kontext
    from models import MaKoResult  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.models import MaKoResult  # type: ignore
    except Exception:  # pragma: no cover
        MaKoResult = None  # type: ignore

# ──────────────────────────── Store (Datenquelle, tolerant) ────────────────────────────
try:  # pragma: no cover
    from engine import store as _store  # type: ignore
except Exception:  # pragma: no cover
    try:
        import store as _store  # type: ignore
    except Exception:  # pragma: no cover
        try:
            from backend.engine import store as _store  # type: ignore
        except Exception:  # pragma: no cover
            _store = None  # type: ignore


# ──────────────────────────── Eingebauter Fallback-Regelsatz ────────────────────────────
# Greift nur, wenn data/mako_rules.json fehlt/kaputt ist. Hält das Modul keyless lauffähig.
_FALLBACK_RULES: list[dict] = [
    {
        "id": "MK01",
        "symptom_keys": [
            "marktlokation nimmt nicht teil", "nimmt nicht teil", "anmeldung abgelehnt",
            "bounced", "baustromzaehler", "zaehler ausgebaut",
        ],
        "symptom": "Netzanmeldung wird mit 'Marktlokation nimmt nicht teil' abgelehnt.",
        "hypotheses": [
            "Der Zähler hinter der MaLo war ein Baustromzähler und wurde bereits ausgebaut.",
            "Die Marktlokation ist deshalb 'tot' (nicht mehr aktiv).",
            "Für den Anschluss muss eine komplett neue Anlage angelegt werden.",
        ],
        "likely_diagnosis": "Baustromzähler ausgebaut → alte MaLo ist tot → es braucht eine neue Anlage.",
        "next_steps": [
            "Erfragen, ob hinter der MaLo ein Baustromzähler stand und wann er ausgebaut wurde.",
            "Klären, dass auf die alte MaLo nichts mehr angemeldet werden kann.",
            "Zurück zum Kunden: neue Anlage / neuen Anschluss anstoßen.",
        ],
        "talking_points": [
            "Wir haben die MaLo von Ihnen bekommen, aber die Anmeldung wird mit 'Marktlokation nimmt nicht teil' abgelehnt — können Sie sehen, woran das liegt?",
            "Verstanden: Der Zähler war ein Baustromzähler und ist ausgebaut. Dann ist die alte MaLo tot.",
            "Dann melden wir uns beim Kunden und stoßen eine neue Anlage an. Vielen Dank!",
        ],
        "next_action": "email_customer",
    },
    {
        "id": "MK02",
        "symptom_keys": [
            "aperak", "keine anmeldebestaetigung", "frist verstrichen", "frist abgelaufen",
            "still", "keine antwort", "liegt unbearbeitet", "nachfassen",
        ],
        "symptom": "APERAK erhalten, aber keine Anmeldebestätigung; Frist verstrichen.",
        "hypotheses": [
            "Die Anmeldung ist angekommen und korrekt, wurde aber noch nicht weiterbearbeitet.",
            "Der Vorgang liegt unbearbeitet im System des Netzbetreibers.",
            "Es muss von unserer Seite nichts neu gesendet werden.",
        ],
        "likely_diagnosis": "Anmeldung liegt unbearbeitet beim NB → wird in Bearbeitung genommen, Vorgangsnummer notieren.",
        "next_steps": [
            "Bestätigen lassen, dass die Anmeldung angekommen und korrekt ist.",
            "Klären, dass nichts neu gesendet werden muss.",
            "Vorgangsnummer entgegennehmen und ziffernweise zurücklesen.",
        ],
        "talking_points": [
            "Wir haben die Netzanmeldung geschickt, Eingangsbestätigung erhalten, aber seitdem keine Anmeldebestätigung — die Frist ist abgelaufen.",
            "Heißt das, von unserer Seite muss nichts neu geschickt werden?",
            "Dürfte ich die Vorgangsnummer haben? Ich lese kurz zurück, um sicherzugehen.",
        ],
        "next_action": "log_and_wait",
    },
    {
        "id": "MK03",
        "symptom_keys": [
            "malo passt nicht", "keine eindeutige malo", "falsche malo", "mehrere lieferstellen",
            "adresse nicht eindeutig", "malo-ident", "maluident",
        ],
        "symptom": "Vorliegende MaLo passt nicht zur Adresse / keine eindeutige MaLo.",
        "hypotheses": [
            "Das Gebäude hat mehrere Lieferstellen, daher ist die Adresse allein nicht eindeutig.",
            "Die Zählernummer des Kunden disambiguiert die korrekte Marktlokation.",
        ],
        "likely_diagnosis": "Zählernummer disambiguiert → korrekte MaLo wird genannt und zurückgelesen.",
        "next_steps": [
            "Die Zählernummer des Kunden ziffernweise ansagen.",
            "Die korrekte MaLo entgegennehmen und ziffernweise zurücklesen.",
            "Netzanmeldung gegen die korrigierte MaLo neu senden.",
        ],
        "talking_points": [
            "Die Adresse allein ist nicht eindeutig, das Haus hat mehrere Lieferstellen. Ich habe aber die Zählernummer und sage sie Ziffer für Ziffer an.",
            "Darf ich die korrekte MaLo kurz zurücklesen, um sicherzugehen?",
            "Wunderbar, dann melden wir den Kunden mit dieser Marktlokation neu an.",
        ],
        "next_action": "write_malo",
    },
]

_FALLBACK_GLOSSARY: dict[str, str] = {
    "MaLo": "Marktlokation / MaLo-ID: die offizielle 11-stellige Kennung des Lieferpunkts. Die 'Fallnummer', die man am Telefon vorliest.",
    "Zähler": "Der physische Zähler mit Seriennummer (Zählernummer) in anderem Format als die MaLo. Kann getauscht oder ausgebaut werden.",
    "Netzanmeldung": "Die Anmeldung, die der Lieferant an den Netzbetreiber schickt, um die Belieferung zu starten. Das, was klemmt.",
    "APERAK": "Die automatische Empfangs-/Ablehnungsquittung. APERAK ohne Anmeldebestätigung heißt: die Bearbeitung stockt.",
    "Baustromzähler": "Ein temporärer Baustellen-Zähler. Wird nach Fertigstellung ausgebaut — dann braucht der Anschluss eine neue Einrichtung.",
    "neue Anlage": "Eine neue Installation/ein neuer Anschluss muss angelegt werden. Oft der eigentliche nächste Schritt.",
    "Vorgangsnummer": "Eine Ticket-/Referenznummer. Schön zu bekommen, aber selten der eigentliche Erfolg — der ist Diagnose + nächster Schritt.",
}


# ──────────────────────────── Laden ────────────────────────────


def _load_rules_doc() -> dict:
    """Lädt das mako_rules-Dokument. Toleriert fehlenden Store/fehlende Datei und
    fällt dann auf den eingebauten Default-Regelsatz zurück. Nie Crash."""
    doc: Any = None
    if _store is not None:
        try:
            doc = _store.load_json("mako_rules", default={})
        except Exception:
            doc = None
    if not isinstance(doc, dict) or not doc.get("rules"):
        return {"rules": list(_FALLBACK_RULES), "glossary": dict(_FALLBACK_GLOSSARY)}
    # Glossar fehlt evtl. -> mit Fallback auffüllen, vorhandenes hat Vorrang.
    gloss = doc.get("glossary")
    if not isinstance(gloss, dict) or not gloss:
        doc = dict(doc)
        doc["glossary"] = dict(_FALLBACK_GLOSSARY)
    return doc


def _rules() -> list[dict]:
    rules = _load_rules_doc().get("rules") or []
    return [r for r in rules if isinstance(r, dict)]


# ──────────────────────────── Glossar ────────────────────────────


def glossary() -> dict:
    """Alle MaKo-Begriffe (Term -> Klartext) aus dem CHEATSHEET-Glossar."""
    g = _load_rules_doc().get("glossary")
    if isinstance(g, dict) and g:
        return dict(g)
    return dict(_FALLBACK_GLOSSARY)


# ──────────────────────────── Text-Normalisierung & Matching ────────────────────────────

_UMLAUT_MAP = {
    "ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss",
    "Ä": "ae", "Ö": "oe", "Ü": "ue",
}


def _normalize(text: str) -> str:
    """Kleinschreiben, Umlaute entschärfen, Satzzeichen zu Leerzeichen — robust für
    Schlüsselwort-Matching unabhängig von Schreibweise/Diakritika."""
    if not text:
        return ""
    s = str(text)
    for k, v in _UMLAUT_MAP.items():
        s = s.replace(k, v)
    s = s.lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    return s


def _case_to_text(case: dict) -> str:
    """Extrahiert die für das Matching relevanten Klartext-Felder eines Case-dicts."""
    parts: list[str] = []
    for key in (
        "symptom", "statustext", "case_title", "goal", "notes",
    ):
        val = case.get(key)
        if isinstance(val, str) and val.strip():
            parts.append(val)
    # CaseType liefert ebenfalls einen Hinweis (z.B. netzanmeldung / maluident_fallback).
    ctype = case.get("type")
    if isinstance(ctype, str) and ctype:
        parts.append(ctype.replace("_", " "))
    return " ".join(parts)


def _score_rule(text_norm: str, rule: dict) -> tuple[float, list[str]]:
    """Bewertet, wie gut eine Regel zum normalisierten Text passt.

    Punkte je getroffenem ``symptom_key`` (längere/spezifischere Keys zählen mehr),
    plus ein kleiner Bonus, wenn das Regel-``symptom`` selbst Stichworte teilt.
    Liefert (score, getroffene_keys)."""
    if not text_norm:
        return 0.0, []
    hits: list[str] = []
    score = 0.0
    for key in rule.get("symptom_keys", []) or []:
        kn = _normalize(key)
        if not kn:
            continue
        if kn in text_norm:
            hits.append(key)
            # Mehrwort-Treffer sind aussagekräftiger als ein einzelnes Allerweltswort.
            score += 2.0 + 0.5 * kn.count(" ")
    # Leichter Bonus für Wortüberschneidung mit dem Regel-Symptom (Robustheit bei
    # Statustexten, die nicht wörtlich einem Key entsprechen).
    sym_norm = _normalize(rule.get("symptom", ""))
    if sym_norm:
        text_words = set(w for w in text_norm.split() if len(w) >= 4)
        sym_words = set(w for w in sym_norm.split() if len(w) >= 4)
        overlap = text_words & sym_words
        if overlap:
            score += 0.25 * min(len(overlap), 4)
    return score, hits


def _relevant_glossary(rule: dict, full_glossary: dict, text_norm: str = "") -> dict:
    """Wählt aus dem Gesamt-Glossar die Begriffe, die zur Regel (und ggf. zum Text)
    relevant sind: Begriff kommt im Symptom/Diagnose/Talking-Points/Keys oder im
    Anfrage-Text vor. Fällt nie leer aus, solange ein Glossar existiert."""
    if not isinstance(full_glossary, dict) or not full_glossary:
        return {}
    haystack_parts = [
        rule.get("symptom", ""),
        rule.get("likely_diagnosis", ""),
        " ".join(rule.get("symptom_keys", []) or []),
        " ".join(rule.get("hypotheses", []) or []),
        " ".join(rule.get("next_steps", []) or []),
        " ".join(rule.get("talking_points", []) or []),
    ]
    haystack = _normalize(" ".join(p for p in haystack_parts if p)) + " " + text_norm
    out: dict = {}
    for term, expl in full_glossary.items():
        if _normalize(term) in haystack:
            out[term] = expl
    # Garantierter Mindestkontext: MaLo + Vorgangsnummer sind in fast jedem Call relevant.
    if not out:
        for term in ("MaLo", "Vorgangsnummer", "Netzanmeldung"):
            if term in full_glossary:
                out[term] = full_glossary[term]
    return out


# ──────────────────────────── Hauptabfrage ────────────────────────────


def _make_result(
    symptom: str,
    rule: Optional[dict],
    full_glossary: dict,
    path: list[str],
    text_norm: str = "",
):
    """Baut ein MaKoResult (pydantic, sonst dict-Surrogat) aus einer getroffenen Regel."""
    if rule is None:
        # Kein Treffer: ehrlich ergebnisoffen, mit Mindest-Glossar — nie crashen.
        diagnosis = ""
        hypotheses: list[str] = []
        next_steps = [
            "Fall ergebnisoffen protokollieren und genau zuhören, was die Gegenseite sagt.",
            "Etwaige Vorgangs-/Referenznummer ziffernweise entgegennehmen und zurücklesen.",
            "Zugesagte Rückmeldung festhalten und keine Lösung vortäuschen, die nicht erreicht wurde.",
        ]
        talking_points = [
            "Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos.",
            "Können Sie im System sehen, woran der Vorgang aktuell hängt?",
            "Dürfte ich eine Vorgangsnummer haben? Ich lese sie kurz zurück, um sicherzugehen.",
        ]
        gloss = _relevant_glossary({}, full_glossary, text_norm)
    else:
        diagnosis = rule.get("likely_diagnosis", "") or ""
        hypotheses = list(rule.get("hypotheses", []) or [])
        next_steps = list(rule.get("next_steps", []) or [])
        talking_points = list(rule.get("talking_points", []) or [])
        gloss = _relevant_glossary(rule, full_glossary, text_norm)

    payload = dict(
        symptom=symptom,
        likely_diagnosis=diagnosis,
        diagnosis_hypotheses=hypotheses,
        next_steps=next_steps,
        talking_points=talking_points,
        glossary=gloss,
        path=path,
    )
    if MaKoResult is not None:
        try:
            return MaKoResult(**payload)
        except Exception:  # pragma: no cover - Robustheit
            pass
    return payload


def query_mako(symptom_or_case):
    """Beantwortet ein Symptom/Statustext (str) ODER einen Case (dict) und liefert
    das passendste MaKo-Fehlerbild als ``MaKoResult``.

    - str  -> direkt als Symptomtext gematcht.
    - dict -> relevante Klartextfelder (symptom/statustext/case_title/goal/notes/type)
              werden zusammengeführt und gematcht.

    Kein Treffer -> ergebnisoffenes MaKoResult mit generischen Clearing-Talking-Points
    (nie None, nie Crash)."""
    full_glossary = glossary()
    rules = _rules()

    # Eingang normalisieren.
    if isinstance(symptom_or_case, dict):
        raw_text = _case_to_text(symptom_or_case)
        symptom_label = (
            symptom_or_case.get("symptom")
            or symptom_or_case.get("statustext")
            or symptom_or_case.get("case_title")
            or raw_text
            or ""
        )
    else:
        raw_text = "" if symptom_or_case is None else str(symptom_or_case)
        symptom_label = raw_text

    text_norm = _normalize(raw_text)

    # Beste Regel suchen.
    best_rule: Optional[dict] = None
    best_score = 0.0
    best_hits: list[str] = []
    for rule in rules:
        score, hits = _score_rule(text_norm, rule)
        if score > best_score:
            best_score = score
            best_rule = rule
            best_hits = hits

    path = [best_rule["id"]] if (best_rule and best_rule.get("id")) else []
    return _make_result(symptom_label, best_rule, full_glossary, path, text_norm)


# ──────────────────────────── Graph für die Visualisierung ────────────────────────────


def mako_as_graph() -> dict:
    """Repräsentiert das MaKo-Wissen als Graph für die Viz:

        Symptom-Knoten  → Diagnose-Knoten  → nächster-Schritt-Knoten

    Knoten-Typen: ``symptom`` | ``diagnose`` | ``schritt``. Kanten verbinden
    Symptom→Diagnose und Diagnose→(erster) nächster-Schritt; zusätzlich trägt der
    Diagnose-Knoten die ``next_action`` als Attribut für die Folgeaktion.

    Robust: leerer/kaputter Regelsatz -> {"nodes": [], "edges": []}.
    """
    nodes: list[dict] = []
    edges: list[dict] = []
    seen_nodes: set[str] = set()

    def _add_node(node_id: str, **attrs) -> None:
        if node_id in seen_nodes:
            return
        seen_nodes.add(node_id)
        nodes.append({"id": node_id, **attrs})

    for rule in _rules():
        rid = rule.get("id") or "MK?"
        sym_id = f"{rid}:symptom"
        diag_id = f"{rid}:diagnose"

        _add_node(
            sym_id,
            type="symptom",
            rule_id=rid,
            label=rule.get("symptom", "") or rid,
            symptom_keys=list(rule.get("symptom_keys", []) or []),
        )
        _add_node(
            diag_id,
            type="diagnose",
            rule_id=rid,
            label=rule.get("likely_diagnosis", "") or "(ergebnisoffen)",
            next_action=rule.get("next_action", "none") or "none",
            hypotheses=list(rule.get("hypotheses", []) or []),
        )
        edges.append({
            "id": f"{rid}:sym->diag",
            "source": sym_id,
            "target": diag_id,
            "rule_id": rid,
            "label": "Diagnose",
        })

        for i, step in enumerate(rule.get("next_steps", []) or []):
            step_id = f"{rid}:schritt{i}"
            _add_node(
                step_id,
                type="schritt",
                rule_id=rid,
                label=step,
                order=i,
            )
            src = diag_id if i == 0 else f"{rid}:schritt{i-1}"
            edges.append({
                "id": f"{rid}:step{i}",
                "source": src,
                "target": step_id,
                "rule_id": rid,
                "label": "nächster Schritt" if i == 0 else "danach",
            })

    return {"nodes": nodes, "edges": edges}


__all__ = ["query_mako", "glossary", "mako_as_graph", "MaKoResult"]
