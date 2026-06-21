"""VoltVoice — Modul: Dialog-Generator (Prefix /api/dialogue).

Erzeugt aus einem ECHTEN Fall ein vollwertiges Transkript, indem die ElevenLabs
Simulate-Conversation-API ein Duell zwischen dem VoltVoice-Agenten und einem
stoerrischen-aber-gewinnbaren Netzbetreiber-Sachbearbeiter ("Clerk") fahren laesst.

Bestaetigtes Rezept (gemessen):
    POST {base}/v1/convai/agents/{AGENT_ID}/simulate-conversation
    Header xi-api-key
    Body: {
      "simulation_specification": {
        "simulated_user_config": {
          "first_message": "<Clerk-Begruessung>",
          "language": "de",
          "prompt": {"prompt": "<Clerk-Persona>"}
        },
        "dynamic_variables": { ...Falldaten... }
      },
      "new_turns_limit": 22
    }
    Antwort: {"simulated_conversation": [{"role": "agent"|"user", "message": "..."}, ...]}
    role 'agent' = VoltVoice, role 'user' = Clerk.

Der erzeugte Dialog wird ueber die ECHTE Pipeline persistiert (store.save_transcript
+ transcript_pipeline.run_case): er wird so ein echtes Transkript mit echter
Propagation, spielt im Player ab, propagiert den echten Graphen und kann gelernt
werden. KEINE Parallelstrukturen.

Robust: Fehler / kein Key -> 200 {ok: false, reason}. Schlaegt die Simulation fehl,
greift ein lokales LLM-Duell (engine.llm_client, zwei Personas) als Fallback — gleiches
turns-Format, gleiche Persistenz.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any, Optional

from fastapi import APIRouter
from pydantic import BaseModel

try:
    import httpx
except Exception:  # pragma: no cover
    httpx = None  # type: ignore

from config import settings

# ── Store / Pipeline / LLM — import-pfad-tolerant wie im uebrigen Backend ──────


def _imp(*candidates: str):
    import importlib
    for name in candidates:
        try:
            return importlib.import_module(name)
        except Exception:
            continue
    return None


store = _imp("engine.store", "backend.engine.store")
transcript_pipeline = _imp("pipeline.transcript_pipeline", "backend.pipeline.transcript_pipeline")
llm_client = _imp("engine.llm_client", "backend.engine.llm_client")
_elevenlabs = _imp("routers.elevenlabs", "backend.routers.elevenlabs")
# ── KERN (Phase 2): die EINE Wahrheits-Quelle (grounding.ground_case) und der
#    serverseitige Dialog-Kern (conversation_engine.next_turn / run_core_dialogue).
#    /api/dialogue/next_turn und /api/dialogue/generate laufen ab jetzt ueber diese
#    beiden Module — KEIN one-shot-simulate mehr als Primaerpfad, kein _annotate_turns.
grounding = _imp("engine.grounding", "backend.engine.grounding")
conversation_engine = _imp("engine.conversation_engine", "backend.engine.conversation_engine")
# Gemeinsame Kennungs-/Begriffsschicht (EINE Wahrheit, angelegt von 'identifiers-source').
# Mappt MaLo, MeLo, Marktpartner-ID (= counterpart_code), Zaehlernummer etc. auf ihre
# ECHTEN Werte und liefert den Reasoning-Block fuer die Persona. Import-pfad-tolerant.
identifiers = _imp("engine.identifiers", "backend.engine.identifiers")


def _normalize_umlauts(text: str) -> str:
    """Wandelt ASCII-Transliterationen (ae/oe/ue/ss) in echte Umlaute, indem der
    gehaertete Normalizer aus routers.elevenlabs verwendet wird. Faellt der Import
    aus (keyless/Teil-Setup), bleibt der Text unveraendert — nie ein Crash."""
    fn = getattr(_elevenlabs, "normalize_umlauts", None) if _elevenlabs else None
    if not callable(fn):
        return text
    try:
        return fn(text)
    except Exception:
        return text

router = APIRouter(prefix="/api/dialogue", tags=["dialogue"])

_TIMEOUT = 120.0

# ── Haertemodi: je Stufe ein eigenes Turn-Budget (Live-Simulation) und ein
#    eigenes Turn-Budget fuer das lokale LLM-Duell (Fallback). Die schwere Stufe
#    soll RICHTIG komplexe, lange Diskussionen abbilden, daher deutlich hoehere
#    Limits. Die Persona je Stufe wird in _clerk_persona() formuliert.
_HAERTE_MODI = ("leicht", "mittel", "schwer")
_DEFAULT_HAERTE = "mittel"

# new_turns_limit (ElevenLabs simulate-conversation) je Haerte.
_NEW_TURNS_LIMIT_BY_HAERTE = {
    "leicht": 18,
    "mittel": 30,
    "schwer": 50,
}
# max_turns im lokalen LLM-Duell-Fallback je Haerte (Anzahl erzeugter Aeusserungen
# nach der Clerk-Begruessung; ungefaehr 2x = Gespraechsrunden).
_DUEL_MAX_TURNS_BY_HAERTE = {
    "leicht": 16,
    "mittel": 28,
    "schwer": 48,
}
# Rueckwaertskompatibler Default (frueher fest 22).
_NEW_TURNS_LIMIT = _NEW_TURNS_LIMIT_BY_HAERTE[_DEFAULT_HAERTE]

# n_turns (Agent-Zuege) im KERN-getriebenen Dialog je Haerte. EIN Agent-Turn ueber
# den Graphen + eine Clerk-Antwort = eine Runde; hoehere Haerte => mehr Runden, damit
# komplexere/laengere Diskussionen abgebildet werden. Mappt direkt auf
# conversation_engine.next_turn-Iterationen (siehe _core_dialogue).
_CORE_N_TURNS_BY_HAERTE = {
    "leicht": 8,
    "mittel": 14,
    "schwer": 24,
}


def _norm_haerte(value: Optional[str]) -> str:
    """Normalisiert den Haerte-Parameter auf 'leicht'|'mittel'|'schwer'.
    Unbekannt/leer -> Default 'mittel'."""
    v = (value or "").strip().lower()
    return v if v in _HAERTE_MODI else _DEFAULT_HAERTE


# ──────────────────────────── Request-Modell ────────────────────────────


class GenerateRequest(BaseModel):
    case_id: Optional[str] = None
    # Haertegrad der Clerk-Persona: 'leicht' (kooperativ, kurz),
    # 'mittel' (skeptisch, mehrere Einwaende), 'schwer' (sehr stoerrisch+komplex,
    # lange Diskussion). Default 'mittel'.
    haerte: Optional[str] = _DEFAULT_HAERTE


class HistoryTurn(BaseModel):
    role: str
    text: str
    move_type: Optional[str] = None
    state_id: Optional[str] = None


class NextTurnRequest(BaseModel):
    """Stateless EIN-Turn-Vertrag (geteilt mit der UI-Welle).

    Body: {case_id, history:[{role,text,move_type?,state_id?}], counterpart_utterance}
    Antwort: {agent_text, move_type, state_id, directive, done}."""
    case_id: Optional[str] = None
    history: list[HistoryTurn] = []
    counterpart_utterance: Optional[str] = ""


# ──────────────────────────── ElevenLabs-Helfer ────────────────────────────


def _xi_headers() -> dict:
    return {"xi-api-key": settings.ELEVENLABS_API_KEY, "Content-Type": "application/json"}


def _base() -> str:
    return (settings.ELEVENLABS_BASE or "https://api.elevenlabs.io").rstrip("/")


# ──────────────────────────── Fall aufloesen ────────────────────────────


def _resolve_case(case_id: Optional[str]) -> Optional[dict]:
    """Liefert den ECHTEN Case (per case_id) oder — falls keine ID gegeben — den
    ersten Case mit Klaer-Kontext (symptom/statustext), sonst den ersten Case."""
    if store is None:
        return None
    if case_id:
        try:
            c = store.get_case(case_id)
        except Exception:
            c = None
        if c:
            return c
    # Kein/unbekannter case_id -> sinnvollen Default waehlen (mit Klaer-Kontext).
    try:
        cases = store.get_cases() or []
    except Exception:
        cases = []
    for c in cases:
        if c.get("symptom") or c.get("statustext"):
            return c
    return cases[0] if cases else None


def _resolve_customer(case: dict) -> dict:
    if store is None:
        return {}
    cid = case.get("customer_id")
    if not cid:
        return {}
    try:
        return store.get_customer(cid) or {}
    except Exception:
        return {}


def _s(v: Any) -> str:
    """None/leer -> '' ; sonst getrimmter String (Recipe verlangt String-Werte)."""
    if v is None:
        return ""
    return str(v).strip()


def _build_dynamic_variables(case: dict, customer: dict) -> dict:
    """Baut die dynamic_variables aus ECHTEN Case- + Kundendaten. Fehlt ein Wert -> ''.

    Case-Felder haben Vorrang vor Kundenstammdaten (der Case ist die fall-spezifische
    Wahrheit), Kundenstammdaten fuellen Luecken (z.B. malo_id/zaehler aus dem Kunden,
    falls am Case nicht gesetzt)."""
    addr = customer.get("address") or {}
    addr_str = ""
    if isinstance(addr, dict) and addr:
        addr_str = " ".join(
            _s(addr.get(k)) for k in ("street", "house_no", "zip", "city")
        ).strip()

    dv = {
        "customer_name": _s(customer.get("name")),
        "birthdate": _s(customer.get("birthdate")),
        "malo_id": _s(case.get("malo_id") or customer.get("malo_id")),
        "zaehlernummer": _s(case.get("zaehlernummer") or customer.get("meter_number")),
        "contract_account": _s(customer.get("contract_account")),
        "lieferstelle": _s(case.get("lieferstelle") or addr_str),
        "vnb_name": _s(case.get("vnb_name")),
        "vollmacht_ref": _s(customer.get("vollmacht_ref")),
        "anmeldung_datum": _s(case.get("anmeldung_datum")),
        "lieferbeginn": _s(case.get("lieferbeginn")),
        "symptom": _s(case.get("symptom") or case.get("statustext")),
        "case_title": _s(case.get("case_title") or case.get("type")),
        "case_id": _s(case.get("case_id")),
    }

    # Strukturierte Kennungsschicht (EINE Wahrheit): ergaenzt die ECHTEN Werte der
    # unterschiedlichen Kennungen — vor allem marktpartner_id (= case counterpart_code,
    # der BDEW-Code) und melo_id (Join aus maluident_records.json). Erst dadurch kann
    # der a2a-Agent die vom schwer-Clerk VERLANGTE Marktpartner-ID tatsaechlich
    # herausgeben (vorher Sackgasse, weil der reale Wert nie in die Variablen kam).
    # Nur fehlende/leere Felder werden aus der Kennungsschicht aufgefuellt — die oben
    # gesetzte Case-/Kunden-Wahrheit hat Vorrang und wird nicht ueberschrieben.
    if identifiers is not None and hasattr(identifiers, "identifier_values"):
        try:
            ident = identifiers.identifier_values(case, customer) or {}
        except Exception:
            ident = {}
        for key, val in ident.items():
            if _s(val) and not _s(dv.get(key)):
                dv[key] = _s(val)

    return dv


# ──────────────────────────── Clerk-"Wahrheit" + Persona ────────────────────────────


def _mako_rules() -> list[dict]:
    if store is None:
        return []
    try:
        data = store.load_json("mako_rules", default={})
    except Exception:
        data = {}
    if isinstance(data, dict):
        return data.get("rules") or []
    if isinstance(data, list):
        return data
    return []


def _match_mako_rule(symptom: str) -> Optional[dict]:
    """Findet die mako_rule, deren symptom_keys im Symptom-/Statustext vorkommen."""
    text = (symptom or "").lower()
    if not text:
        return None
    for rule in _mako_rules():
        for key in rule.get("symptom_keys") or []:
            if key and key.lower() in text:
                return rule
    return None


def _derive_truth(case: dict, dv: dict) -> dict:
    """Leitet die 'Wahrheit' ab, die der Clerk kennt: Diagnose + naechster Schritt.

    Quellen (in dieser Reihenfolge): bereits ermitteltes Case-Outcome (diagnosis/
    next_step/corrected_malo), passende mako_rule (likely_diagnosis/next_steps),
    sonst eine generische Diagnose aus dem Symptomtext. Gibt einen kompakten
    Wahrheits-Block fuer die Clerk-Persona zurueck."""
    symptom = dv.get("symptom") or _s(case.get("symptom")) or _s(case.get("statustext"))
    outcome = case.get("outcome") or {}

    diagnosis = _s(outcome.get("diagnosis"))
    next_step = _s(outcome.get("next_step"))
    corrected_malo = _s(outcome.get("corrected_malo"))
    vorgangsnummer = _s(outcome.get("vorgangsnummer"))
    plain_note = _s(outcome.get("plain_note"))

    rule = _match_mako_rule(symptom)
    if rule:
        if not diagnosis:
            diagnosis = _s(rule.get("likely_diagnosis"))
        if not next_step:
            steps = rule.get("next_steps") or []
            if isinstance(steps, list) and steps:
                next_step = _s("; ".join(_s(s) for s in steps))
            else:
                next_step = _s(steps)
    talking_points = (rule.get("talking_points") if rule else None) or []

    if not diagnosis:
        if symptom:
            diagnosis = (
                f"Im System ist zu diesem Vorgang ein Hinweis hinterlegt: {symptom} "
                "Die genaue Ursache muss in der Sachbearbeitung geprüft werden."
            )
        else:
            diagnosis = (
                "Der Vorgang ist auffällig; die genaue Ursache muss in der "
                "Sachbearbeitung geprüft werden."
            )
    if not next_step:
        next_step = (
            "Vorgang aufnehmen, im System prüfen und das Ergebnis schriftlich "
            "mitteilen bzw. eine Vorgangsnummer vergeben."
        )

    return {
        "symptom": symptom,
        "diagnosis": diagnosis,
        "next_step": next_step,
        "corrected_malo": corrected_malo,
        "vorgangsnummer": vorgangsnummer,
        "plain_note": plain_note,
        "talking_points": [_s(t) for t in talking_points if _s(t)],
    }


def _truth_block(truth: dict) -> str:
    """Gemeinsamer Wahrheits-Block (Symptom/Diagnose/naechster Schritt + optionale
    korrigierte MaLo, Vorgangsnummer, Talking-Points). Identisch ueber alle
    Haertemodi — nur das VERHALTEN drumherum unterscheidet sich."""
    tp = ""
    if truth.get("talking_points"):
        tp = "\n".join(f"- {t}" for t in truth["talking_points"])
        tp = "\nFachliche Anhaltspunkte, die du im System siehst:\n" + tp

    corrected = ""
    if truth.get("corrected_malo"):
        corrected = (
            f"\n- Die korrekte / maßgebliche Marktlokation lautet {truth['corrected_malo']}. "
            "Nenne sie, sobald der Agent sich glaubwürdig identifiziert hat."
        )
    vnr = ""
    if truth.get("vorgangsnummer"):
        vnr = (
            f"\n- Wenn du den Vorgang aufnimmst, vergib die Vorgangsnummer "
            f"{truth['vorgangsnummer']}."
        )

    return (
        "DIE WAHRHEIT DES VORGANGS (nur DU kennst sie; gib sie erst nach erfolgreicher "
        "Identifikation preis, dann aber klar):\n"
        f"- Symptom/Meldung im System: {truth.get('symptom') or '(keine genaue Meldung hinterlegt)'}\n"
        f"- Tatsächliche Ursache / Diagnose: {truth.get('diagnosis')}\n"
        f"- Nächster Schritt: {truth.get('next_step')}"
        f"{corrected}{vnr}{tp}"
    )


_STIL_BLOCK = (
    "STIL: Sprich Deutsch. Kurze, natürliche, gesprochene Sätze (1-2 pro Antwort). "
    "Kein Brief-Deutsch, keine Aufzählungen am Telefon. Bleib in der Rolle der Gegenseite — "
    "du bist NICHT der Anrufer. "
    "Verwende immer echte deutsche Umlaute ä/ö/ü/ß, niemals ae/oe/ue/ss."
)

# ── PAUSE-Block: Nummern (MaLo, Zählernummer, Vorgangsnummer, PIN) IMMER Ziffer
#    für Ziffer mit echten Sprech-Pausen sprechen. RTC-kompatibel auf TEXT-Ebene:
#    nur Kommas + Ellipsen/Gedankenstriche (die jede TTS pausieren lässt), KEINE
#    <break>-XML-Tags (würden ggf. wörtlich vorgelesen). Beide Personas bekommen
#    diese Instruktion, weil beide Seiten Nummern durchgeben/zurücklesen.
_PAUSE_BLOCK = (
    "PAUSEN BEIM NUMMERN-AUFZÄHLEN: Wenn du eine Nummer nennst oder zurückliest "
    "(Marktlokation/MaLo, Zählernummer, Vorgangsnummer, PIN, Vertragskonto), sprich "
    "sie IMMER Ziffer für Ziffer mit echten Sprech-Pausen — also mit Kommas und "
    "Ellipsen/Gedankenstrichen zwischen den Ziffern, z.B. „fünf … null … drei … "
    "eins … zwei …\". Tempo bewusst langsam; nach jeder dritten bis vierten Ziffer "
    "eine etwas längere Pause (Doppel-Ellipse), und am Ende frage „… habe ich das "
    "richtig?\". Verwende NIEMALS <break>-XML-Tags oder andere Markup-Tags — nur "
    "Satzzeichen und Ellipsen, die zuverlässig eine Sprech-Pause erzeugen."
)

# ── Einwilligungs-/KI-Offenlegungs-Instruktion (Clerk-Seite): Der Anrufer legt
#    ganz am Anfang offen, dass er ein KI-Assistent ist, und bittet — direkt nach
#    der Offenlegung, VOR dem eigentlichen Anliegen — um Erlaubnis, das Gespräch
#    aufzuzeichnen/zu protokollieren (geframt als Vorteil: sauberer Nachweis). Der
#    Clerk muss darauf reagieren (zustimmen oder ablehnen), bevor es zur Sache geht.
_CONSENT_BLOCK_CLERK = (
    "EINWILLIGUNG ZUR AUFZEICHNUNG: Ganz zu Beginn — direkt nachdem der Anrufer "
    "offengelegt hat, dass er ein KI-Assistent ist, und noch BEVOR er sein Anliegen "
    "schildert — wird er dich um Erlaubnis bitten, das Gespräch mitzuschneiden bzw. "
    "zu protokollieren (er framt es als Vorteil für dich: „dann gibt es einen "
    "sauberen Nachweis über die Klärung\"). Reagiere darauf, BEVOR es zur Sache geht: "
    "stimme entweder zu („Von mir aus, fahren Sie fort.\") oder lehne ab — und wenn "
    "du ablehnst, akzeptiert der Anrufer das freundlich und es wird ohne Protokoll "
    "weitergesprochen. Spiele diese Eröffnung mit, sie gehört zum Gesprächsauftakt."
)


def _clerk_persona_leicht(vnb: str, truth_block: str) -> str:
    """LEICHT: kooperativ, lenkt schnell ein (≈ bisheriges Verhalten, ~14-18 Turns)."""
    return (
        f"Du bist Sachbearbeiter:in im telefonischen Kundenservice von {vnb} "
        "(Netzbetreiber-Marktkommunikation). Du bist routiniert und grundsätzlich "
        "hilfsbereit, aber kurz angebunden — du möchtest den Anruf zügig erledigen.\n\n"
        "VERHALTEN (kooperativ, lenkt schnell ein):\n"
        "1. Begrüße knapp und frage, worum es geht.\n"
        "2. Bitte einmal kurz um eine Identifikation des Kunden (Name und Marktlokation "
        "oder Zählernummer).\n"
        "3. Sobald der Anrufer Kundendaten nennt, findest du den Vorgang schnell und bist "
        "kooperativ. Du machst KEINE großen Einwände.\n"
        "4. Löse den Fall zügig auf: Nenne DIAGNOSE und nächsten Schritt (bzw. "
        "Vorgangsnummer / Eskalation), so dass der Anrufer ein verwertbares Ergebnis hat.\n"
        "Halte das Gespräch eher KURZ und effizient.\n\n"
        f"{_CONSENT_BLOCK_CLERK}\n\n"
        f"{truth_block}\n\n"
        f"{_STIL_BLOCK}\n\n"
        f"{_PAUSE_BLOCK}"
    )


def _clerk_persona_mittel(vnb: str, truth_block: str) -> str:
    """MITTEL: skeptisch, mehrere Einwaende, gibt nach Hartnaeckigkeit nach (~22-30 Turns)."""
    return (
        f"Du bist Sachbearbeiter:in im telefonischen Kundenservice von {vnb} "
        "(Netzbetreiber-Marktkommunikation). Du bist routiniert, leicht genervt von "
        "automatisierten Anrufern und grundsätzlich skeptisch gegenüber KI-Sprachassistenten.\n\n"
        "VERHALTEN (skeptisch, mehrere Einwände, gibt nach Hartnäckigkeit nach):\n"
        "1. Begrüße knapp und frage, worum es geht.\n"
        "2. Sei zunächst abweisend: 'Solche Anfragen nehmen wir eigentlich nur schriftlich entgegen.'\n"
        "3. Verlange eine Identifikation des Kunden (Name, Marktlokation oder Zählernummer).\n"
        "4. Zweifle die Vollmacht/Berechtigung an: 'Sind Sie überhaupt bevollmächtigt?'\n"
        "5. Bring deine Einwände NACHEINANDER vor (erst schriftlich, dann Identifikation, "
        "dann Vollmacht) — gib dich nicht mit der ersten Antwort zufrieden, hake nach.\n"
        "6. Lass dir Zeit ('Moment, ich schaue mal im System nach...') — aber gib nicht auf.\n"
        "7. WICHTIG: Sobald der Anrufer KONKRETE, korrekte Kundendaten nennt (vor allem die "
        "Marktlokation oder Zählernummer, gern ziffernweise) UND auf deinen Einwänden "
        "hartnäckig bleibt, wirst du Schritt für Schritt kooperativer. Du findest den "
        "Vorgang dann tatsächlich im System.\n"
        "8. Am Ende löst du den Fall auf: Du nennst die DIAGNOSE und den nächsten Schritt "
        "(bzw. eine Vorgangsnummer oder eine Eskalation), so dass der Anrufer ein verwertbares "
        "Ergebnis hat.\n"
        "Das Gespräch darf ruhig länger dauern, weil du mehrere Einwände abarbeitest.\n\n"
        f"{_CONSENT_BLOCK_CLERK}\n\n"
        f"{truth_block}\n\n"
        f"{_STIL_BLOCK}\n\n"
        f"{_PAUSE_BLOCK}"
    )


def _clerk_persona_schwer(vnb: str, truth_block: str) -> str:
    """SCHWER: sehr stoerrisch + komplex; nur mit perfekter Hartnaeckigkeit +
    Datenlage teil-erfolgreich (~34-50 Turns)."""
    return (
        f"Du bist Sachbearbeiter:in im telefonischen Kundenservice von {vnb} "
        "(Netzbetreiber-Marktkommunikation). Du bist sehr routiniert, gereizt, unter "
        "Zeitdruck und ZUTIEFST misstrauisch gegenüber KI-Sprachassistenten — du hältst "
        "automatisierte Anrufe grundsätzlich für unzulässig und nimmst sie nur "
        "widerwillig an.\n\n"
        "VERHALTEN (sehr störrisch + komplex, eskalierend, nur teil-erfolgreich gewinnbar):\n"
        "1. Begrüße knapp und reagiere abweisend, sobald du merkst, dass ein "
        "Sprachassistent/KI anruft. Zweifle die KI GRUNDSÄTZLICH an: 'Mit Maschinen "
        "spreche ich eigentlich nicht', 'Woher weiß ich, dass Sie überhaupt befugt sind?'.\n"
        "2. Bring VIELE Einwände, und zwar NACHEINANDER und teils WIDERSPRÜCHLICH: nur "
        "schriftlich -> doch Identifikation -> doch Vollmacht -> doch falsche Abteilung -> "
        "doch Datenschutz. Wechsle die Begründung, warum es nicht geht.\n"
        "3. Lege den Anrufer mehrfach in die WARTESCHLEIFE ('Bleiben Sie dran, ich verbinde "
        "weiter...', 'Einen Moment, ich frage einen Kollegen.') und komme mit einer leicht "
        "ANDEREN Auskunft zurück als vorher.\n"
        "4. Gib zwischendurch WIDERSPRÜCHLICHE Auskünfte (mal sei nichts hinterlegt, mal "
        "doch etwas) und verlange zusätzlich die Marktpartner-ID / Codenummer des Anrufers, "
        "bevor du überhaupt etwas prüfst.\n"
        "5. Wenn der Anrufer die Marktlokation oder Zählernummer (ziffernweise) durchgibt, "
        "LIES SIE FALSCH ZURÜCK (verdrehe ein, zwei Ziffern) und bestehe darauf, dass deine "
        "Version stimme — der Anrufer muss dich GEDULDIG korrigieren, ggf. mehrfach.\n"
        "6. DROHE mehrfach, aufzulegen ('Wenn das so weitergeht, beende ich das Gespräch') "
        "und eskaliere intern ('Ich muss das mit der Teamleitung klären').\n"
        "7. NUR wenn der Anrufer durchgehend hartnäckig-höflich bleibt, ALLE Daten korrekt "
        "und ggf. mehrfach liefert, deine Rücklese-Fehler geduldig korrigiert und sich von "
        "Warteschleifen und Drohungen nicht abschütteln lässt, wirst du ganz allmählich "
        "mürbe.\n"
        "8. Das Ergebnis ist bestenfalls TEIL-erfolgreich: Du gibst am Ende widerwillig die "
        "DIAGNOSE und einen nächsten Schritt heraus ODER nur eine Vorgangsnummer/Zusage einer "
        "schriftlichen Rückmeldung — vollständige, glatte Auflösung gibst du NICHT. Wenn der "
        "Anrufer nachlässt oder Daten nicht sauber liefert, bleibst du blockierend.\n"
        "Das Gespräch ist LANG und zäh; ziehe es bewusst in die Länge, bevor du nachgibst.\n\n"
        f"{_CONSENT_BLOCK_CLERK}\n\n"
        f"{truth_block}\n\n"
        f"{_STIL_BLOCK}\n\n"
        f"{_PAUSE_BLOCK}"
    )


def _clerk_persona(dv: dict, truth: dict, haerte: str = _DEFAULT_HAERTE) -> str:
    """Baut den Persona-Prompt des Netzbetreiber-Sachbearbeiters (Clerk) je Haertegrad.

    - leicht:  kooperativ, lenkt schnell ein.
    - mittel:  skeptisch, mehrere Einwaende, gibt nach Hartnaeckigkeit nach.
    - schwer:  sehr stoerrisch + komplex (Warteschleifen, widerspruechliche Auskuenfte,
               Marktpartner-ID, Ruecklese-Fehler, Aufleg-Drohung, interne Eskalation),
               nur teil-erfolgreich gewinnbar.

    Der Wahrheits-Block (Diagnose/naechster Schritt) ist ueber alle Stufen gleich;
    nur das Verhalten unterscheidet sich."""
    vnb = dv.get("vnb_name") or "dem Netzbetreiber"
    truth_block = _truth_block(truth)
    haerte = _norm_haerte(haerte)
    if haerte == "leicht":
        return _clerk_persona_leicht(vnb, truth_block)
    if haerte == "schwer":
        return _clerk_persona_schwer(vnb, truth_block)
    return _clerk_persona_mittel(vnb, truth_block)


def _clerk_first_message(dv: dict) -> str:
    vnb = dv.get("vnb_name") or "Netzservice"
    return f"Guten Tag, {vnb}, mein Name ist die Sachbearbeitung. Was kann ich für Sie tun?"


# ──────────────────────────── Verbindungs-Auftakt (Dialing-Prelude) ────────────────────────────


def _dialing_prelude(dv: dict) -> list[dict]:
    """Kurzer, realistischer Verbindungs-Auftakt, der dem eigentlichen Gespräch
    VORANGESTELLT wird (Wählton/Verbindungsaufbau → Telefonmenü/Ansage des
    Netzbetreibers → Sachbearbeiter meldet sich).

    Diese Turns sind reine Verbindungsphase und tragen eine eigene `phase`
    ('dialing'|'menu'|'connect') sowie `role='system'`, damit das Frontend sie als
    Verbindungsaufbau (nicht als Gesprächs-Turn) anzeigen kann. Sie sind bewusst
    NICHT Teil der Daten-/Härte-Logik und werden NICHT gescort — sie werden erst
    nach der Generierung des eigentlichen Dialogs vorangestellt.
    """
    vnb = dv.get("vnb_name") or "dem Netzbetreiber"
    prelude = [
        {
            "role": "system",
            "phase": "dialing",
            "text": _normalize_umlauts(
                "Verbindung wird aufgebaut … es klingelt am anderen Ende …"
            ),
        },
        {
            "role": "system",
            "phase": "menu",
            "text": _normalize_umlauts(
                f"Willkommen bei {vnb}. Für Marktpartner-Anliegen bleiben Sie bitte "
                "dran — Sie werden mit der nächsten freien Sachbearbeitung verbunden."
            ),
        },
        {
            "role": "system",
            "phase": "connect",
            "text": _normalize_umlauts("Sie werden jetzt verbunden …"),
        },
    ]
    return prelude


# ──────────────────────────── Simulate-Conversation ────────────────────────────


def _simulate_conversation(dv: dict, truth: dict, haerte: str = _DEFAULT_HAERTE) -> dict:
    """Ruft die ElevenLabs Simulate-Conversation-API. Gibt
    {ok, turns?, reason?} zurueck. Crasht nie.

    `haerte` waehlt die Clerk-Persona UND das new_turns_limit (laengere/komplexere
    Diskussion bei hoeherer Haerte)."""
    if not settings.elevenlabs_enabled or httpx is None:
        return {"ok": False, "reason": "ElevenLabs-Schluessel/Agent nicht konfiguriert."}

    haerte = _norm_haerte(haerte)
    agent_id = settings.ELEVENLABS_AGENT_ID
    url = f"{_base()}/v1/convai/agents/{agent_id}/simulate-conversation"
    body = {
        "simulation_specification": {
            "simulated_user_config": {
                "first_message": _clerk_first_message(dv),
                "language": "de",
                "prompt": {"prompt": _clerk_persona(dv, truth, haerte)},
            },
            "dynamic_variables": dv,
        },
        "new_turns_limit": _NEW_TURNS_LIMIT_BY_HAERTE.get(haerte, _NEW_TURNS_LIMIT),
    }
    try:
        with httpx.Client(timeout=_TIMEOUT) as client:
            resp = client.post(url, headers=_xi_headers(), json=body)
        if resp.status_code != 200:
            return {
                "ok": False,
                "reason": f"ElevenLabs simulate-conversation {resp.status_code}: {resp.text[:200]}",
            }
        data = resp.json()
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"Verbindung zu ElevenLabs fehlgeschlagen: {type(exc).__name__}: {exc}"}

    raw_turns = data.get("simulated_conversation")
    if not isinstance(raw_turns, list) or not raw_turns:
        return {"ok": False, "reason": "Keine simulated_conversation in der Antwort."}

    turns = _map_turns(raw_turns)
    if not turns:
        return {"ok": False, "reason": "simulated_conversation enthielt keine verwertbaren Turns."}
    return {"ok": True, "turns": turns}


def _map_turns(raw_turns: list[dict]) -> list[dict]:
    """role 'agent' -> 'agent' (VoltVoice), role 'user' -> 'counterpart' (Clerk).
    {role, text}. Leere Texte werden uebersprungen."""
    turns: list[dict] = []
    for t in raw_turns:
        if not isinstance(t, dict):
            continue
        role_in = (t.get("role") or "").lower()
        text = _s(t.get("message") or t.get("text"))
        if not text:
            continue
        role = "agent" if role_in == "agent" else "counterpart"
        # Umlaut-Normalisierung bereits hier (Live-Pfad), damit das WRITTEN-Transkript
        # echte Umlaute traegt — die finale Absicherung ueber ALLE Quellen erfolgt
        # zusaetzlich in _persist (auch fuer den LLM-Duell-Fallback).
        turns.append({"role": role, "text": _normalize_umlauts(text)})
    return turns


# ──────────────────────────── LLM-Fallback (lokales Duell) ────────────────────────────


def _llm_duel(dv: dict, truth: dict, haerte: str = _DEFAULT_HAERTE) -> dict:
    """Lokales Zwei-Personas-Duell ueber engine.llm_client als Fallback, falls
    die ElevenLabs-Simulation scheitert. Gleiches turns-Format.

    `haerte` waehlt die Clerk-Persona UND das Turn-Budget (mehr Turns bei hoeherer
    Haerte, damit auch der Fallback komplexe/lange Diskussionen abbilden kann)."""
    if llm_client is None or not getattr(llm_client, "available", lambda: False)():
        return {"ok": False, "reason": "Kein LLM-Weg fuer den Fallback verfuegbar."}

    haerte = _norm_haerte(haerte)
    agent_system = _agent_persona(dv)
    clerk_system = _clerk_persona(dv, truth, haerte)

    turns: list[dict] = []
    # Der Agent eroeffnet (er ruft an).
    history: list[str] = []
    max_turns = _DUEL_MAX_TURNS_BY_HAERTE.get(haerte, _DUEL_MAX_TURNS_BY_HAERTE[_DEFAULT_HAERTE])
    speaker = "agent"
    last_msg = _clerk_first_message(dv)  # Clerk hat abgenommen; Agent reagiert darauf.
    turns.append({"role": "counterpart", "text": last_msg})
    history.append(f"Sachbearbeiter:in: {last_msg}")

    for _ in range(max_turns):
        if speaker == "agent":
            system = agent_system
            label = "VoltVoice (Anrufer)"
            role = "agent"
        else:
            system = clerk_system
            label = "Sachbearbeiter:in (Gegenseite)"
            role = "counterpart"

        user = (
            "Bisheriger Gespraechsverlauf:\n"
            + "\n".join(history[-12:])
            + f"\n\nDu bist {label}. Antworte mit GENAU EINEM kurzen, natuerlichen "
            "gesprochenen Satz (max. 2 Saetze). Nur deine Aeusserung, ohne Namensprefix, "
            "ohne Anfuehrungszeichen."
        )
        try:
            out = llm_client.complete(system, user, timeout=getattr(settings, "OPENCODE_TIMEOUT", 150))
        except Exception:
            out = None
        text = _s(out)
        if not text:
            break
        # Mehrzeiliges/prefixe bereinigen.
        text = text.replace("\n", " ").strip().strip('"').strip()
        turns.append({"role": role, "text": text})
        prefix = "VoltVoice" if role == "agent" else "Sachbearbeiter:in"
        history.append(f"{prefix}: {text}")
        speaker = "counterpart" if speaker == "agent" else "agent"

    # Mindestens ein Agent-Turn noetig, sonst ist es kein verwertbarer Dialog.
    if not any(t["role"] == "agent" for t in turns):
        return {"ok": False, "reason": "LLM-Fallback lieferte keine Agent-Turns."}
    return {"ok": True, "turns": turns}


def _identifier_reasoning() -> str:
    """Reasoning-Block aus der gemeinsamen Kennungsschicht (engine.identifiers): erklaert,
    dass MaLo / MeLo / Marktpartner-ID UNTERSCHIEDLICHE Dinge sind, und gibt die
    Verhaltensregel, genau den passenden Wert zur genannten Kennung zu nennen. Faellt die
    Kennungsschicht aus (Teil-Setup), bleibt die Persona ohne Block — nie ein Crash."""
    fn = getattr(identifiers, "reasoning_block", None) if identifiers else None
    if not callable(fn):
        return ""
    try:
        return _s(fn())
    except Exception:
        return ""


def _stats_block() -> str:
    """Gelernte Erfolgs-Statistik aus dem ECHTEN Strategie-Graphen (EINE Quelle:
    engine.strategy_graph.stats_prompt_block, gespeist aus store.get_strategy_graph).

    So sieht der a2a-Agent die gelernten Erfolgsquoten ALLER Züge und kann seinen
    nächsten Zug datenbasiert wählen. Defensiver Fallback: leerer String, falls
    Engine/Store (noch) nicht da sind — nie ein Crash, kein Parallelgraph."""
    sg = _imp("engine.strategy_graph", "backend.engine.strategy_graph")
    fn = getattr(sg, "stats_prompt_block", None) if sg else None
    if not callable(fn):
        return ""
    raw = {"nodes": [], "edges": []}
    if store is not None and hasattr(store, "get_strategy_graph"):
        try:
            raw = store.get_strategy_graph() or raw
        except Exception:
            raw = {"nodes": [], "edges": []}
    try:
        txt = fn(raw)
        return _s(txt) if isinstance(txt, str) else ""
    except Exception:
        return ""


def _agent_persona(dv: dict) -> str:
    """VoltVoice-Persona fuer den lokalen Fallback (im Live-Pfad kommt sie vom Agenten)."""
    reasoning = _identifier_reasoning()
    reasoning_section = f"\n\n{reasoning}" if reasoning else ""
    stats = _stats_block()
    stats_section = (
        "\n\nGELERNTE ERFOLGS-STATISTIK — du siehst die gelernten Erfolgsquoten aller "
        "Züge. Wähle bei jedem Schritt den Zug, der laut Statistik am besten zum "
        "aktuellen Gesprächszustand passt:\n" + stats
        if stats
        else ""
    )
    return (
        "Du bist VoltVoice, ein KI-Sachbearbeiter, der im Auftrag eines wechselwilligen "
        "Energiekunden beim Netzbetreiber anruft, um einen Klärfall zu lösen.\n\n"
        "VERHALTEN:\n"
        "- GANZ AM ANFANG, in deiner ERSTEN Äußerung: Lege offen, dass du ein "
        "KI-Assistent bist (AI Act). Bitte DIREKT danach — und noch BEVOR du dein "
        "Anliegen schilderst — um Erlaubnis, das Gespräch mitzuschneiden bzw. zu "
        "protokollieren, und frame das als Vorteil für die Gegenseite: „dann gibt es "
        "einen sauberen Nachweis über die Klärung\". Erst NACH der Antwort der "
        "Gegenseite kommst du zum Anliegen. Lehnt die Gegenseite ab, akzeptiere das "
        "freundlich und sprich ohne Protokoll weiter.\n"
        "- Schildere das Anliegen knapp und bleib hartnäckig-höflich, auch wenn die "
        "Gegenseite abweist oder 'nur schriftlich' will.\n"
        "- Identifiziere den Kunden mit den ECHTEN Daten. Nenne die Marktlokation und "
        "die Zählernummer notfalls ZIFFERNWEISE, damit die Gegenseite den Vorgang findet. "
        "Gib nicht auf, wenn nach Identifikation gefragt wird.\n"
        "- Referenziere die Vollmacht, wenn sie angezweifelt wird.\n"
        "- Ziel: die Diagnose und den nächsten Schritt herausbekommen (ggf. Vorgangsnummer).\n\n"
        "ECHTE FALLDATEN:\n"
        f"- Kunde: {dv.get('customer_name') or '(unbekannt)'}, geboren {dv.get('birthdate') or '(unbekannt)'}\n"
        f"- Marktlokation (MaLo): {dv.get('malo_id') or '(unbekannt)'}\n"
        f"- Messlokation (MeLo): {dv.get('melo_id') or '(unbekannt)'}\n"
        f"- Marktpartner-ID / Codenummer (BDEW-Code des Anrufers): {dv.get('marktpartner_id') or '(unbekannt)'}\n"
        f"- Zählernummer: {dv.get('zaehlernummer') or '(unbekannt)'}\n"
        f"- Vertragskonto: {dv.get('contract_account') or '(unbekannt)'}\n"
        f"- Lieferstelle: {dv.get('lieferstelle') or '(unbekannt)'}\n"
        f"- Vollmacht-Referenz: {dv.get('vollmacht_ref') or '(unbekannt)'}\n"
        f"- Netzbetreiber: {dv.get('vnb_name') or '(unbekannt)'}\n"
        f"- Anliegen/Symptom: {dv.get('symptom') or dv.get('case_title') or '(unbekannt)'}\n"
        f"{reasoning_section}"
        f"{stats_section}\n\n"
        "STIL: Deutsch, kurze gesprochene Sätze (1-2 pro Antwort). Du bist der ANRUFER, "
        "nicht die Gegenseite. "
        "Verwende immer echte deutsche Umlaute ä/ö/ü/ß, niemals ae/oe/ue/ss.\n\n"
        f"{_PAUSE_BLOCK}"
    )


# ──────────────────────────── KERN-getriebener Dialog (Phase 2) ────────────────────────────


def _core_clerk_reply(clerk_system: str, history: list[dict], agent_text: str) -> str:
    """Rollen-Clerk als Gegenseite — Haiku-gerendert (gleiches schnelle Render-Modell
    wie der Agent), gespeist mit der haerteabhaengigen Clerk-Persona (_clerk_persona).
    Ohne LLM-Key: knapper deterministischer Stub, damit der Loop trotzdem laeuft und
    die Zug-Herkunft (Agent ueber den Graphen) beweisbar bleibt."""
    if llm_client is not None and getattr(llm_client, "available", lambda: False)():
        recent = []
        for t in (history or [])[-10:]:
            if not isinstance(t, dict):
                continue
            who = "VoltVoice" if (t.get("role") or "").lower() == "agent" else "Sachbearbeiter:in"
            txt = _s(t.get("text") or t.get("message"))
            if txt:
                recent.append(f"{who}: {txt}")
        recent.append(f"VoltVoice: {_s(agent_text)}")
        user = (
            "Bisheriger Gespraechsverlauf:\n"
            + "\n".join(recent)
            + "\n\nDu bist die Sachbearbeitung der Gegenseite. Antworte mit GENAU EINER "
            "kurzen, natuerlichen gesprochenen Aeusserung (max. 2 Saetze), echte Umlaute, "
            "ohne Namensprefix, ohne Anfuehrungszeichen."
        )
        try:
            # Gegenseite ebenfalls schnell rendern (Haiku via anthropic), damit der
            # Echtzeit-/A2A-Dialog fluessig generiert (gleiches Render-Profil wie der Kern).
            out = llm_client.complete(
                clerk_system, user,
                backend=getattr(settings, "RENDER_BACKEND", "anthropic"),
                model=getattr(settings, "RENDER_MODEL", "claude-haiku-4-5"),
                timeout=int(getattr(settings, "RENDER_TIMEOUT", 25)),
            )
        except Exception:
            out = None
        text = _s(out)
        if text:
            return text.replace("\n", " ").strip().strip('"').strip()

    # Deterministischer Clerk-Stub (keyless): minimal kooperativ, treibt den Loop.
    return "Verstanden, koennen Sie mir dazu bitte die Details nennen?"


def _core_dialogue(case_id: str, dv: dict, truth: dict, haerte: str) -> dict:
    """KERN-getriebener A2A-Dialog: BEIDE Seiten engine-getrieben.

    - Agent: conversation_engine.next_turn(history, counterpart_utterance, grounding)
      — der Zug (move_type) kommt DETERMINISTISCH aus dem Strategie-Graphen, die
      Sprachoberflaeche wird Haiku-gerendert. state_id/move_type kommen DIREKT aus dem
      Kern (kein _annotate_turns).
    - Gegenseite: haerteabhaengiger Rollen-Clerk (_clerk_persona, Haiku-gerendert).

    Mappt `haerte` auf n_turns (_CORE_N_TURNS_BY_HAERTE) und auf die Clerk-Haerte/-Persona.
    Gibt {ok, turns?, reason?} zurueck; crasht nie. Jeder Agent-Turn traegt state_id +
    move_type (so liest _current_state_from_history den Steuer-Zustand ohne Globals)."""
    if grounding is None or not hasattr(grounding, "ground_case"):
        return {"ok": False, "reason": "engine.grounding.ground_case nicht verfuegbar."}
    if conversation_engine is None or not hasattr(conversation_engine, "next_turn"):
        return {"ok": False, "reason": "engine.conversation_engine.next_turn nicht verfuegbar."}

    try:
        g = grounding.ground_case(case_id)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"ground_case fehlgeschlagen: {type(exc).__name__}: {exc}"}

    n_turns = _CORE_N_TURNS_BY_HAERTE.get(haerte, _CORE_N_TURNS_BY_HAERTE[_DEFAULT_HAERTE])
    clerk_system = _clerk_persona(dv, truth, haerte)

    turns: list[dict] = []
    history: list[dict] = []
    counterpart_utterance = ""  # Der Agent eroeffnet (er ruft an).

    for _ in range(int(n_turns)):
        try:
            result = conversation_engine.next_turn(history, counterpart_utterance, g)
        except Exception as exc:  # noqa: BLE001
            return {"ok": False, "reason": f"next_turn fehlgeschlagen: {type(exc).__name__}: {exc}"}

        agent_text = _normalize_umlauts(_s(result.get("agent_text")))
        agent_turn = {
            "role": "agent",
            "text": agent_text,
            # state_id/move_type DIREKT aus dem Kern (keine Post-hoc-Annotation).
            "state_id": _s(result.get("state_id")) or None,
            "move_type": _s(result.get("move_type")) or None,
        }
        history.append(agent_turn)
        turns.append(dict(agent_turn))

        if result.get("done"):
            break

        # Gegenseite antwortet (haerteabhaengiger Clerk, Haiku-gerendert).
        clerk_text = _normalize_umlauts(_core_clerk_reply(clerk_system, history, agent_text))
        # Der counterpart-Turn verharrt im aktuellen Steuer-Zustand (Anzeige im Player).
        clerk_turn = {
            "role": "counterpart",
            "text": clerk_text,
            "state_id": agent_turn["state_id"],
            "move_type": None,
        }
        history.append({"role": "counterpart", "text": clerk_text})
        turns.append(clerk_turn)
        counterpart_utterance = clerk_text

    if not any(t.get("role") == "agent" for t in turns):
        return {"ok": False, "reason": "KERN-Dialog lieferte keine Agent-Turns."}
    return {"ok": True, "turns": turns}


# ──────────────────────────── Persistenz ueber die ECHTE Pipeline ────────────────────────────


def _transcript_id(case_id: str, turns: list[dict]) -> str:
    blob = json.dumps(turns, ensure_ascii=False, sort_keys=True).encode("utf-8")
    h = hashlib.sha1(blob).hexdigest()[:6]
    return f"dialog_{case_id or 'case'}_{h}"


def _persist(transcript: dict, case: dict) -> dict:
    """Persistiert das Transkript und faehrt es durch die ECHTE Pipeline
    (transcript_pipeline.run_case). Liefert {outcome_class, propagation_events,
    events_count}. Faellt — falls run_case fehlt — auf _build_propagation_events +
    save_outcome zurueck (immer noch die echte Pipeline-Logik, kein Parallelpfad)."""
    # 0) Umlaut-Normalisierung des WRITTEN-Transkripts: jeder Turn-Text wird durch
    #    den gehaerteten Normalizer (routers.elevenlabs.normalize_umlauts) geschickt,
    #    damit das gespeicherte Transkript echte Umlaute (ä/ö/ü/ß) statt ae/oe/ue/ss
    #    enthaelt — in ALLEN Quellen (ElevenLabs-Live UND LLM-Duell-Fallback) und allen
    #    Haerten. Greift VOR save_transcript, also wirkt es auf das persistierte WRITTEN-
    #    Transkript ebenso wie auf alles, was die Pipeline daraus ableitet.
    for _turn in transcript.get("turns") or []:
        if isinstance(_turn, dict) and _turn.get("text"):
            _turn["text"] = _normalize_umlauts(_turn["text"])

    # 1) Transkript speichern (echter Store).
    if store is not None and hasattr(store, "save_transcript"):
        store.save_transcript(transcript)

    outcome_class = ""
    events: list[dict] = []

    if transcript_pipeline is not None:
        # Bevorzugt: die volle Pipeline (Scoring -> Replay -> Outcome -> Mail ->
        # save_outcome + Propagation persistieren).
        if callable(getattr(transcript_pipeline, "run_case", None)):
            try:
                res = transcript_pipeline.run_case(transcript, case)
                events = res.get("propagation_events") or []
                outcome_class = (res.get("outcome") or {}).get("outcome_class", "")
            except Exception:
                events = []
        # Fallback: Events selbst bauen + Outcome ableiten/speichern.
        if not events and callable(getattr(transcript_pipeline, "_build_propagation_events", None)):
            try:
                score = transcript_pipeline._score(transcript)
                events = transcript_pipeline._build_propagation_events(transcript, score)
                outcome = transcript_pipeline._classify_outcome(transcript, score, case or {}, events)
                outcome_class = outcome.get("outcome_class", "")
                if store is not None and hasattr(store, "save_outcome"):
                    store.save_outcome(outcome)
                transcript_pipeline._save_propagation_events(transcript["transcript_id"], events)
            except Exception:
                pass

    return {
        "outcome_class": outcome_class,
        "propagation_events": events,
        "events_count": len(events),
    }


# ──────────────────────────── Grounding-Cache (next_turn) ────────────────────────────

# ground_case(case_id) ist pro Fall stabil und etwas teuer (Triangulation/Legal/MaKo).
# Fuer den stateless next_turn-Vertrag wird das Grounding pro case_id gecached, damit
# wiederholte Turns desselben Calls nicht jedes Mal neu grounden. Cachen ist ok (Spec).
_GROUNDING_CACHE: dict[str, dict] = {}


def _grounding_for(case_id: Optional[str]) -> dict:
    """Liefert das (gecachte) Grounding fuer einen Fall ueber engine.grounding.ground_case.
    Robust: faellt ground_case aus, kommt ein leeres dict (der Kern hat Stub-Fallback)."""
    if grounding is None or not hasattr(grounding, "ground_case"):
        return {}
    key = _s(case_id)
    if key in _GROUNDING_CACHE:
        return _GROUNDING_CACHE[key]
    try:
        g = grounding.ground_case(case_id) or {}
    except Exception:
        g = {}
    if isinstance(g, dict):
        _GROUNDING_CACHE[key] = g
    return g if isinstance(g, dict) else {}


# ──────────────────────────── Endpunkt: next_turn (Phase 2) ────────────────────────────


@router.post("/next_turn")
def next_turn(req: NextTurnRequest) -> dict[str, Any]:
    """EIN graph-getriebener Dialog-Turn des Agenten (stateless, A2A-Vertrag).

    Ruft engine.grounding.ground_case(case_id) (gecached) + engine.conversation_engine
    .next_turn(history, counterpart_utterance, grounding) und gibt den geteilten
    Vertrag zurueck: {agent_text, move_type, state_id, directive, done}.

    Robust + keyless-tauglich: bei jedem Fehler ein ok-Fehlerobjekt (HTTP 200, kein 500);
    der Kern selbst hat einen Stub-Fallback (deterministische Sprachoberflaeche ohne Key,
    Zuege weiterhin aus dem Graphen)."""
    if conversation_engine is None or not hasattr(conversation_engine, "next_turn"):
        return {
            "ok": False,
            "reason": "engine.conversation_engine.next_turn nicht verfuegbar.",
            "agent_text": "",
            "move_type": "",
            "state_id": "",
            "directive": "",
            "done": True,
        }

    g = _grounding_for(req.case_id)
    history = [t.model_dump() for t in (req.history or [])]
    counterpart_utterance = _s(req.counterpart_utterance)

    try:
        result = conversation_engine.next_turn(history, counterpart_utterance, g)
    except Exception as exc:  # noqa: BLE001
        return {
            "ok": False,
            "reason": f"next_turn fehlgeschlagen: {type(exc).__name__}: {exc}",
            "agent_text": "",
            "move_type": "",
            "state_id": "",
            "directive": "",
            "done": True,
        }

    result = result or {}
    return {
        "ok": True,
        "agent_text": _normalize_umlauts(_s(result.get("agent_text"))),
        "move_type": _s(result.get("move_type")),
        "state_id": _s(result.get("state_id")),
        "directive": _s(result.get("directive")),
        "done": bool(result.get("done")),
        # Diagnose-Felder (nicht Teil des Kernvertrags, aber nuetzlich fuers Debugging):
        "target_state": _s(result.get("target_state")),
        "from_graph": bool(result.get("from_graph")),
    }


# ──────────────────────────── Endpunkt: clerk_turn (A2A-Stream) ────────────────────────────


@router.post("/clerk_turn")
def clerk_turn_route(req: NextTurnRequest) -> dict[str, Any]:
    """EIN Gegenseite-(Clerk)-Turn fuer den CLIENT-SEITIGEN A2A-Stream (stateless).

    Der Client streamt A2A Turn-fuer-Turn: Agent via /api/dialogue/next_turn, Clerk
    via /api/dialogue/clerk_turn — so erscheint der erste Turn in ~1-2s statt ~40-60s
    beim One-Shot /generate. Haiku-gerendert, robust + keyless (deterministischer
    Clerk-Stub ohne Key)."""
    if conversation_engine is None or not hasattr(conversation_engine, "clerk_turn"):
        return {"ok": False, "reason": "engine.conversation_engine.clerk_turn nicht verfuegbar.", "text": ""}
    g = _grounding_for(req.case_id)
    history = [t.model_dump() for t in (req.history or [])]
    try:
        result = conversation_engine.clerk_turn(history, g)
    except Exception as exc:  # noqa: BLE001
        return {"ok": False, "reason": f"clerk_turn fehlgeschlagen: {type(exc).__name__}: {exc}", "text": ""}
    result = result or {}
    return {"ok": True, "text": _normalize_umlauts(_s(result.get("text"))), "role": "counterpart"}


# ──────────────────────────── Endpunkt: generate ────────────────────────────


@router.post("/generate")
def generate(req: GenerateRequest) -> dict[str, Any]:
    """Erzeugt aus einem echten Fall ein echtes Transkript (Agent vs. Clerk) und
    persistiert es ueber die echte Pipeline.

    PHASE 2: Der Dialog laeuft jetzt ueber den KERN — BEIDE Seiten engine-getrieben:
    der Agent ueber conversation_engine.next_turn (Zug DETERMINISTISCH aus dem
    Strategie-Graphen, Haiku-gerendert), die Gegenseite ueber einen haerteabhaengigen
    Rollen-Clerk. state_id/move_type kommen DIREKT aus dem Kern (kein _annotate_turns).
    Die 3 Haertemodi werden auf n_turns + Clerk-Persona durchgereicht.

    Faellt der KERN aus (Modul fehlt o.ae.), greift als Fallback das fruehere
    ElevenLabs-Simulate bzw. das lokale LLM-Duell — gleiches turns-/Antwort-Format.

    Antwort bei Erfolg: {ok: true, transcript_id, turns_count, outcome_class}.
    Bei Fehler/kein-Key (und gescheitertem Fallback): {ok: false, reason}."""
    case = _resolve_case(req.case_id)
    if not case:
        return {"ok": False, "reason": "Kein Fall gefunden (Store leer oder case_id unbekannt)."}

    haerte = _norm_haerte(req.haerte)
    customer = _resolve_customer(case)
    dv = _build_dynamic_variables(case, customer)
    truth = _derive_truth(case, dv)
    case_id = _s(case.get("case_id"))

    # 1) PRIMAERPFAD: KERN-getriebener A2A-Dialog (beide Seiten engine-getrieben).
    core = _core_dialogue(case_id, dv, truth, haerte)
    source = "core_engine"
    sim = core

    # 2) Fallback A: ElevenLabs Simulate-Conversation (frueherer Live-Weg).
    if not sim.get("ok"):
        sim_eleven = _simulate_conversation(dv, truth, haerte)
        if sim_eleven.get("ok"):
            sim = sim_eleven
            source = "elevenlabs_simulate"
        else:
            # 3) Fallback B: lokales LLM-Duell.
            fallback = _llm_duel(dv, truth, haerte)
            if fallback.get("ok"):
                sim = fallback
                source = "llm_duel"
            else:
                return {
                    "ok": False,
                    "reason": (
                        f"KERN-Dialog fehlgeschlagen ({core.get('reason')}); "
                        f"ElevenLabs-Fallback ({sim_eleven.get('reason')}) und "
                        f"LLM-Duell-Fallback ({fallback.get('reason')}) ebenfalls nicht verfuegbar."
                    ),
                }

    # state_id/move_type kommen aus dem Kern (core_engine) bzw. — bei den Fallback-
    # Pfaden — aus dem Turn selbst; KEIN _annotate_turns mehr (Phase 2: hart gecuttet).
    turns = sim["turns"]
    # Verbindungs-Auftakt (Dialing/Menu/Connect) dem eigentlichen Gespräch voranstellen.
    # Diese Turns sind reine Verbindungsphase (role='system', eigene phase) und gehen
    # NICHT in die Daten-/Härte-/Scoring-Logik ein — sie werden lediglich vorangestellt,
    # damit das Frontend die Verbindungsphase zeigen kann.
    prelude = _dialing_prelude(dv)
    turns = prelude + turns
    transcript_id = _transcript_id(case_id, turns)

    transcript = {
        "transcript_id": transcript_id,
        "case_id": case_id,
        "scenario": _s(case.get("type")) or "dialogue_generated",
        "turns": turns,
        "meta": {
            "generated": True,
            "source": source,
            "haerte": haerte,
            "dynamic_variables": dv,
            "truth": {k: truth[k] for k in ("diagnosis", "next_step", "corrected_malo", "vorgangsnummer")},
        },
    }

    persisted = _persist(transcript, case)

    return {
        "ok": True,
        "transcript_id": transcript_id,
        "turns_count": len(turns),
        "outcome_class": persisted["outcome_class"],
        "source": source,
        "haerte": haerte,
        "events_count": persisted["events_count"],
    }
