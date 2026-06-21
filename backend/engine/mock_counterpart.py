"""VoltVoice — Mock-Gegenseite (Modul E).

Simulierter Sachbearbeiter des Altlieferanten bzw. Netzbetreibers. Erzeugt die naechste
Counterpart-Aeusserung in einem Telefonat-Verlauf, gesteuert ueber eine Persona ("scenario").

LLM ZUERST: ist ``settings.llm_enabled``, wird ueber ``llm_client.complete``
(Mimo 2.5 Pro via opencode) eine kontextbezogene, realistische Antwort generiert.
Liefert der LLM-Weg None (Modul fehlt, Timeout, leer) faellt die Funktion auf
deterministische Persona-Bausteine zurueck (stdlib, je Persona ein Satz-Pool;
Auswahl ueber ``len(history)``). Die Demo laeuft damit vollstaendig ohne Keys.

7 Personas:
  kooperativ              — hilfsbereiter Callcenter-Ton, prueft zuegig, bestaetigt
  skeptisch              — misstrauisch, hakt nach, will Details bestaetigt haben
  nur_schriftlich        — verweist auf schriftlichen Weg, keine Telefonauskunft
  vollmacht_verlangt     — fordert Vollmachtsnachweis, § 174 BGB-Reflex
  datenschutz            — DSGVO-Reflex (Art. 32), verlangt Authentifizierungs-Geheimnis
  identifikation_scheitert — findet/bestaetigt den Datensatz nicht, Identifikation kippt
  ablehnung              — grundsaetzliche Ablehnung, kein telefonischer Prozess

Hinweis: Rechtsbezuege sind Demo-Niveau (kein Rechtsrat).

Oeffentliche API:
  respond(scenario: str, history: list[dict]) -> str
  personas() -> list[str]
"""
from __future__ import annotations

from typing import Optional

try:  # config liegt in backend/ (Importpfade relativ zu backend/)
    from config import settings  # type: ignore
except Exception:  # pragma: no cover - alternativer Importpfad
    from backend.config import settings  # type: ignore

# ── Einheitlicher LLM-Zugang (Mimo 2.5 Pro via opencode). Robuster Import:
#    beim Import NIE crashen, auch wenn das Modul fehlt.
try:  # pragma: no cover
    from engine import llm_client  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import llm_client  # type: ignore
    except Exception:  # pragma: no cover
        llm_client = None  # type: ignore


# ──────────────────────────── Persona-Definitionen ────────────────────────────

# Reihenfolge ist stabil (von personas() zurueckgegeben).
_PERSONA_ORDER: list[str] = [
    "kooperativ",
    "skeptisch",
    "nur_schriftlich",
    "vollmacht_verlangt",
    "datenschutz",
    "identifikation_scheitert",
    "ablehnung",
]

# Kurzbeschreibung der Haltung je Persona — fliesst in den LLM-System-Prompt ein.
_PERSONA_BRIEF: dict[str, str] = {
    "kooperativ": (
        "Du bist hilfsbereit und loesungsorientiert. Du pruefst die genannten Daten zuegig, "
        "stellst hoechstens eine kurze Rueckfrage und bestaetigst dann den Vorgang bzw. die "
        "Kuendigung. Freundlicher, professioneller Callcenter-Ton."
    ),
    "skeptisch": (
        "Du bist misstrauisch und vorsichtig. Du hakst nach, willst Angaben (Adresse, "
        "Zaehlernummer, Kundennummer, Geburtsdatum) einzeln bestaetigt bekommen und gibst "
        "nicht sofort nach. Hoeflich, aber zurueckhaltend."
    ),
    "nur_schriftlich": (
        "Du verweist konsequent auf den schriftlichen Weg. Telefonisch erteilst du keine "
        "verbindliche Auskunft und nimmst keine Kuendigung entgegen; du bittest um eine "
        "E-Mail bzw. ein Schreiben mit den Unterlagen. Korrekt und bestimmt."
    ),
    "vollmacht_verlangt": (
        "Du verlangst einen Vollmachtsnachweis, weil ein Dritter im Namen des Kunden anruft. "
        "Du verweist auf § 174 BGB und dein Zurueckweisungsrecht bei einseitigen "
        "Rechtsgeschaeften und bittest um Vorlage der Vollmachtsurkunde bzw. einer "
        "Referenz/Aktenzeichen. Sachlich, aber unnachgiebig in diesem Punkt."
    ),
    "datenschutz": (
        "Du hast einen ausgepraegten DSGVO-Reflex. Name und Geburtsdatum allein genuegen dir "
        "nicht; du verlangst ein Authentifizierungs-Geheimnis (Kundenkennwort/PIN, Art. 32 "
        "DSGVO) bevor du Daten herausgibst oder bestaetigst. Du betonst Datenschutz und "
        "Identitaetspruefung."
    ),
    "identifikation_scheitert": (
        "Du findest den genannten Datensatz nicht eindeutig bzw. die Angaben passen nicht "
        "zusammen (Adresse, Zaehlernummer oder Name stimmen nicht ueberein). Du teilst mit, "
        "dass eine eindeutige Zuordnung so nicht moeglich ist, und bittest um zusaetzliche "
        "Merkmale. Hoeflich, aber im Ergebnis erfolglos."
    ),
    "ablehnung": (
        "Du lehnst den telefonischen Vorgang grundsaetzlich ab. Ein solcher Wechsel- bzw. "
        "Kuendigungsprozess laeuft bei euch nicht ueber das Telefon; du verweist auf das "
        "Standardverfahren und beendest das Anliegen hoeflich, aber abschlaegig."
    ),
}

# Deterministische Satz-Pools je Persona (stdlib-Fallback). Auswahl ueber len(history),
# sodass aufeinanderfolgende Aufrufe einen plausiblen Gespraechsverlauf ergeben.
_FALLBACK_POOL: dict[str, list[str]] = {
    "kooperativ": [
        "Guten Tag, Kundenservice. Wie kann ich Ihnen helfen?",
        "Alles klar, dann schaue ich das gleich fuer Sie nach. Koennen Sie mir bitte die "
        "Adresse und die Zaehlernummer nennen?",
        "Vielen Dank, ich habe den Vorgang gefunden. Die Angaben passen.",
        "Gut, dann vermerke ich die Kuendigungsbestaetigung. Ich sende Ihnen die "
        "Bestaetigung gern zusaetzlich per E-Mail zu.",
        "Das ist damit erledigt. Gibt es sonst noch etwas, das ich fuer Sie tun kann?",
    ],
    "skeptisch": [
        "Kundenservice, guten Tag. Worum geht es genau?",
        "Bevor ich etwas mache, muss ich das genauer pruefen. Wie lautet die vollstaendige "
        "Adresse mit Hausnummer?",
        "Und die Zaehlernummer dazu? Die genannte Adresse allein reicht mir noch nicht.",
        "Hm, das muss ich noch mit dem Geburtsdatum abgleichen. Koennen Sie mir das nennen?",
        "Gut, das klingt jetzt schluessiger. Ich pruefe das abschliessend und melde mich.",
    ],
    "nur_schriftlich": [
        "Guten Tag, Kundenservice.",
        "Eine verbindliche Auskunft kann ich Ihnen telefonisch leider nicht geben. Das "
        "laeuft bei uns ausschliesslich schriftlich.",
        "Bitte senden Sie uns Ihr Anliegen mit den Unterlagen per E-Mail oder Brief. "
        "Telefonisch nehme ich keine Kuendigung entgegen.",
        "Ich verstehe Ihren Wunsch, aber ohne schriftliche Eingabe kann ich hier nichts "
        "veranlassen.",
        "Sobald uns Ihre schriftliche Mitteilung vorliegt, bearbeiten wir den Vorgang.",
    ],
    "vollmacht_verlangt": [
        "Kundenservice, guten Tag.",
        "Sie rufen also im Namen des Kunden an. Dann benoetige ich zunaechst einen Nachweis "
        "Ihrer Vollmacht.",
        "Ohne Vorlage der Vollmachtsurkunde muss ich das Anliegen nach § 174 BGB "
        "zurueckweisen. Haben Sie eine Referenz oder ein Aktenzeichen der Vollmacht?",
        "Eine bloss muendliche Bevollmaechtigung reicht mir fuer die Kuendigung nicht aus. "
        "Bitte reichen Sie die Vollmacht in Textform nach.",
        "Solange mir kein Vollmachtsnachweis vorliegt, kann ich die Kuendigung nicht "
        "bestaetigen.",
    ],
    "datenschutz": [
        "Guten Tag, Kundenservice.",
        "Aus Datenschutzgruenden muss ich Sie zunaechst eindeutig identifizieren. Name und "
        "Geburtsdatum allein genuegen mir dafuer nicht.",
        "Bitte nennen Sie mir Ihr Kundenkennwort oder Ihre PIN. Ohne dieses Geheimnis darf "
        "ich nach Art. 32 DSGVO keine Daten herausgeben.",
        "Es tut mir leid, aber ohne korrekte Authentifizierung kann ich den Vorgang nicht "
        "bestaetigen. Datenschutz geht hier vor.",
        "Sobald die Identitaet zweifelsfrei feststeht, koennen wir weitermachen.",
    ],
    "identifikation_scheitert": [
        "Kundenservice, guten Tag.",
        "Einen Moment, ich suche den Vorgang... unter der genannten Adresse finde ich so "
        "leider keinen eindeutigen Eintrag.",
        "Die Zaehlernummer passt nicht zu der Adresse, die Sie genannt haben. Da stimmt "
        "etwas nicht ueberein.",
        "Mit diesen Angaben kann ich Sie nicht eindeutig zuordnen. Haben Sie noch weitere "
        "Merkmale, etwa die MaLo-ID oder die Vertragskontonummer?",
        "Es tut mir leid, eine eindeutige Identifikation ist so nicht moeglich. Ich kann "
        "den Vorgang in diesem Zustand nicht bestaetigen.",
    ],
    "ablehnung": [
        "Guten Tag, Kundenservice.",
        "Einen solchen Vorgang koennen wir telefonisch grundsaetzlich nicht abwickeln.",
        "Das ist bei uns nicht vorgesehen. Der Wechsel bzw. die Kuendigung laeuft "
        "ausschliesslich ueber das Standardverfahren.",
        "Ich bedaure, aber an dieser Stelle kann ich Ihnen nicht weiterhelfen.",
        "Damit ist das Anliegen telefonisch leider abschlaegig. Auf Wiederhoeren.",
    ],
}

_DEFAULT_PERSONA = "kooperativ"


def personas() -> list[str]:
    """Liste der verfuegbaren Persona-/Szenario-Namen in stabiler Reihenfolge."""
    return list(_PERSONA_ORDER)


def _normalize_scenario(scenario: Optional[str]) -> str:
    """Mappt Eingabe robust auf eine bekannte Persona; Fallback = kooperativ."""
    if not scenario:
        return _DEFAULT_PERSONA
    key = str(scenario).strip().lower()
    if key in _FALLBACK_POOL:
        return key
    # Tolerante Synonyme (Architektur-Tabelle nennt z.B. "dsgvo_einwand").
    aliases = {
        "dsgvo": "datenschutz",
        "dsgvo_einwand": "datenschutz",
        "datenschutz_einwand": "datenschutz",
        "vollmacht": "vollmacht_verlangt",
        "schriftlich": "nur_schriftlich",
        "ident_scheitert": "identifikation_scheitert",
        "identifikation_gescheitert": "identifikation_scheitert",
        "abgelehnt": "ablehnung",
        "grundsaetzliche_ablehnung": "ablehnung",
    }
    return aliases.get(key, _DEFAULT_PERSONA)


def _fallback_response(persona: str, history: list[dict]) -> str:
    """Deterministische Antwort ohne LLM: Satz-Pool, Index ueber len(history)."""
    pool = _FALLBACK_POOL.get(persona, _FALLBACK_POOL[_DEFAULT_PERSONA])
    n = len(history) if isinstance(history, list) else 0
    # Erster Pool-Eintrag ist die Begruessung -> nur wenn noch nichts gesagt wurde.
    # Danach Schritt fuer Schritt; am Ende auf dem letzten (Abschluss-)Satz verharren.
    idx = n // 2  # je ein Agent- + ein Counterpart-Turn pro "Runde"
    if idx >= len(pool):
        idx = len(pool) - 1
    return pool[idx]


def _to_anthropic_messages(history: list[dict]) -> list[dict]:
    """Wandelt den geteilten History-Verlauf in Anthropic-Message-Format.

    Erwartet Eintraege mit ``role`` (agent/counterpart/system) und ``text``. Aus Sicht
    der Gegenseite ist der Voice-Agent der "user"; eigene fruehere Aeusserungen sind
    "assistant". System-Turns werden uebersprungen (Kontext steckt im System-Prompt).
    """
    messages: list[dict] = []
    if not isinstance(history, list):
        return messages
    for turn in history:
        if not isinstance(turn, dict):
            continue
        role = str(turn.get("role", "")).lower()
        text = str(turn.get("text", "")).strip()
        if not text:
            continue
        if role in ("agent", "user"):
            messages.append({"role": "user", "content": text})
        elif role in ("counterpart", "assistant"):
            messages.append({"role": "assistant", "content": text})
        # system / unbekannt: ignorieren
    # Anthropic verlangt, dass die erste Nachricht von "user" stammt.
    while messages and messages[0]["role"] != "user":
        messages.pop(0)
    if not messages:
        messages = [{"role": "user", "content": "Guten Tag."}]
    return messages


def _render_history_user(history: list[dict]) -> str:
    """Rendert den Gespraechsverlauf als User-Prompt fuer llm_client.complete.

    Aus Sicht der Gegenseite ist der Voice-Agent "Voice-Agent", eigene fruehere
    Aeusserungen sind "Du (Sachbearbeiter)". Am Ende die explizite Aufforderung,
    genau die naechste eine Aeusserung zu liefern.
    """
    rolle = {
        "agent": "Voice-Agent", "user": "Voice-Agent",
        "counterpart": "Du (Sachbearbeiter)", "assistant": "Du (Sachbearbeiter)",
        "system": "System",
    }
    lines: list[str] = []
    if isinstance(history, list):
        for turn in history:
            if not isinstance(turn, dict):
                continue
            role = str(turn.get("role", "")).lower()
            text = str(turn.get("text", "")).strip()
            if not text or role in ("system",):
                continue
            lines.append(f"{rolle.get(role, role)}: {text}")
    verlauf = "\n".join(lines) if lines else "(noch kein Wortwechsel)"
    return (
        "Bisheriger Gespraechsverlauf:\n\n"
        + verlauf
        + "\n\nFormuliere jetzt genau DEINE naechste eine Aeusserung (1-3 Saetze) "
        "als Sachbearbeiter, ohne Praefix und ohne Anfuehrungszeichen."
    )


def _system_prompt(persona: str) -> str:
    brief = _PERSONA_BRIEF.get(persona, _PERSONA_BRIEF[_DEFAULT_PERSONA])
    return (
        "Du spielst einen Sachbearbeiter im Kundenservice eines Energieversorgers "
        "(Altlieferant oder Netzbetreiber) in Deutschland. Am Telefon ist ein KI-gestuetzter "
        "Voice-Agent, der im Auftrag eines wechselwilligen Kunden einen Lieferantenwechsel "
        "(Identifikation bzw. Kuendigungsbestaetigung) erwirken will.\n\n"
        f"Deine Rolle/Haltung: {brief}\n\n"
        "Regeln:\n"
        "- Antworte ausschliesslich auf Deutsch, in einem realistischen Callcenter-Ton.\n"
        "- Gib genau EINE kurze Aeusserung zurueck (1-3 Saetze), keine Buehnenanweisungen, "
        "keine Anfuehrungszeichen, kein 'Sachbearbeiter:'-Praefix.\n"
        "- Bleibe konsequent in deiner Rolle und reagiere auf das, was der Voice-Agent "
        "zuletzt gesagt hat.\n"
        "- Rechtsbezuege bleiben auf Demo-Niveau (kein echter Rechtsrat).\n"
        "- Erfinde keine echten personenbezogenen Daten."
    )


def respond(scenario: str, history: list[dict]) -> str:
    """Naechste Aeusserung der Gegenseite fuer ``scenario`` gegeben ``history``.

    history: Liste von dicts mit mindestens ``role`` (agent/counterpart/system) und ``text``.
    LLM ZUERST: ist ``settings.llm_enabled`` -> LLM-generiert ueber
    ``llm_client.complete`` (Mimo 2.5 Pro via opencode, Persona-System-Prompt);
    NUR bei None deterministischer Persona-Fallback. Wirft nie eine Exception.
    """
    persona = _normalize_scenario(scenario)
    history = history if isinstance(history, list) else []

    if not (getattr(settings, "llm_enabled", False) and llm_client is not None):
        return _fallback_response(persona, history)

    try:
        out = llm_client.complete(
            _system_prompt(persona),
            _render_history_user(history),
        )
    except Exception:
        # Jeder Fehler -> sauber degradieren, nie crashen.
        return _fallback_response(persona, history)

    out = (out or "").strip()
    if out:
        return out
    # Leere/None Antwort -> deterministischer Fallback.
    return _fallback_response(persona, history)
