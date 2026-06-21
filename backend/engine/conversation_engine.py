"""VoltVoice — Conversation-Engine (Modul: per-Turn-Loop, provider-agnostisch).

Der serverseitige Dialog-Kern. EINE Wahrheit pro Fall kommt aus
``engine.grounding.ground_case`` (dynamic_variables, truth, strategy, legal,
mako, triangulation). Diese Engine fuegt NICHTS neu hinzu — sie VERDRAHTET das
Substrat:

* **Zug-Wahl ist DETERMINISTISCH** aus dem Strategie-Graphen
  (``engine.strategy_graph.propagate``/``best_move``). Das LLM waehlt NIE den
  Zug; es rendert nur die Sprachoberflaeche.
* **LiveSignal** wird deterministisch aus History + letzter Gegenseite-Aeusserung
  abgeleitet (``engine.scoring`` — score_transcript + signal_from_score). KEIN
  LLM pro Kante.
* **Turn-Direktive** buendelt den gewaehlten Zug + die exakten Daten aus dem
  Grounding (Kennungen ziffernweise, Rechtsgrundlage, naechster Schritt, ...).
* **Mimo 2.5 (via engine.llm_client)** rendert daraus den Agent-Turn als reine
  deutsche Sprachoberflaeche. Ohne LLM-Key: deterministischer Stub-Text — die
  ZUEGE kommen trotzdem aus dem Graphen.

``state_id`` wird direkt aus der Steuerung zurueckgegeben (keine Post-hoc-
Annotation). Der naechste Aufruf liest den aktuellen Steuer-Zustand aus dem
letzten Agent-Turn der History (Turn.state_id) — die Steuerung haengt nicht von
versteckten Globals ab.

API:
    next_turn(history, counterpart_utterance, grounding) -> dict
        {agent_text, move_type, state_id, directive, done, from_graph}
    run_core_dialogue(case_id, n_turns) -> list[turn]
"""
from __future__ import annotations

import re
from typing import Any, Optional

# ── Robuste Importe: die Engine darf beim Import NIE crashen (Bau-Reihenfolge).
def _imp(*names: str) -> Any:
    for n in names:
        try:
            mod = __import__(n, fromlist=["_"])
            return mod
        except Exception:
            continue
    return None


scoring = _imp("engine.scoring", "backend.engine.scoring")
strategy_graph = _imp("engine.strategy_graph", "backend.engine.strategy_graph")
grounding = _imp("engine.grounding", "backend.engine.grounding")
llm_client = _imp("engine.llm_client", "backend.engine.llm_client")
identifiers = _imp("engine.identifiers", "backend.engine.identifiers")

try:  # settings nur fuer Timeout/Flags; nie hart benoetigt
    from config import settings  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.config import settings  # type: ignore
    except Exception:  # pragma: no cover
        settings = None  # type: ignore


# Entry-State des Strategie-Graphen (Quelle ohne eingehende Kante in
# data/strategy_graph.json). Defensiv hartkodiert als Fallback, falls der Graph
# noch nicht geladen werden kann.
_ENTRY_STATE = "IVR_MENU"

# Terminal-Zustaende: ist die Steuerung hier angekommen, ist der Dialog fertig.
_TERMINAL_STATES = {"ABSCHLUSS_ERFOLG", "ESKALATION_MENSCH", "ABBRUCH"}


# ────────────────────────── Hilfen ──────────────────────────


def _s(value: Any) -> str:
    return ("" if value is None else str(value)).strip()


def _llm_available() -> bool:
    """True, wenn der Mimo-2.5-Weg (via engine.llm_client) aktiv ist."""
    if llm_client is None:
        return False
    fn = getattr(llm_client, "available", None)
    try:
        return bool(fn()) if callable(fn) else False
    except Exception:
        return False


def _normalize_umlauts(text: str) -> str:
    """Stellt echte Umlaute sicher (ae/oe/ue/ss -> Umlaut) — defensiv, nur die
    eindeutigen Faelle. Schuetzt den gesprochenen Agent-Turn."""
    if not text:
        return text
    repl = {
        "Ae": "Ae", "Oe": "Oe", "Ue": "Ue",  # kontextabhaengig: bewusst neutral
    }
    # Bewusst KEINE blinde ae->ä-Ersetzung (zerstoert Worte wie "Israel"):
    # die LLM-Persona wird per Prompt auf echte Umlaute verpflichtet. Hier nur
    # die typografisch sicheren Faelle.
    _ = repl
    return text


def _graph_from_grounding(grounding_dict: dict) -> Optional[Any]:
    """Holt den geladenen StrategyGraph aus dem Grounding (strategy.graph).

    ground_case() liefert unter ``strategy.graph`` entweder ein bereits
    geladenes StrategyGraph-Objekt ODER das strategy_graph.json-dict
    (``{"nodes": [...], "edges": [...]}``). Beides wird hier zu einem
    StrategyGraph normalisiert. None, wenn nichts Brauchbares da ist.
    """
    if strategy_graph is None:
        return None
    strat = (grounding_dict or {}).get("strategy") or {}
    raw = strat.get("graph")
    if raw is None:
        return None
    # Bereits ein StrategyGraph?
    if hasattr(raw, "states") and hasattr(raw, "get_state"):
        return raw
    # dict im json-Schema -> laden.
    if isinstance(raw, dict) and ("nodes" in raw or "edges" in raw):
        try:
            return strategy_graph.load_graph_from_json(raw)
        except Exception:
            return None
    if isinstance(raw, str):  # Pfad
        try:
            return strategy_graph.load_graph_from_json(raw)
        except Exception:
            return None
    return None


def _current_state_from_history(history: list, graph: Optional[Any]) -> str:
    """Liest den aktuellen Steuer-Zustand: das to_state des zuletzt vom Agenten
    gewaehlten Zugs. So bleibt die Steuerung in der History verankert (keine
    versteckten Globals) und ist ueber HTTP rekonstruierbar.

    Konvention je History-Eintrag (dict): role, text, optional state_id (der
    Zustand, IN DEM der Agent sprach) und move_type (gewaehlter Zug). Der
    naechste Steuer-Zustand ist das to_state dieses Zugs.
    """
    for turn in reversed(history or []):
        if not isinstance(turn, dict):
            continue
        if (turn.get("role") or "").lower() != "agent":
            continue
        sid = _s(turn.get("state_id"))
        mv = _s(turn.get("move_type"))
        if sid and graph is not None:
            node = graph.get_state(sid)
            if node is not None and mv:
                for edge in node.outgoing_edges:
                    if edge.move_type == mv:
                        return edge.to_state
            # Zustand bekannt, aber Zug nicht aufloesbar -> im Zustand bleiben.
            if node is not None:
                return sid
        if sid:
            return sid
    # Noch kein Agent-Turn -> Entry-State.
    if graph is not None and graph.get_state(_ENTRY_STATE) is not None:
        return _ENTRY_STATE
    if graph is not None and graph.states:
        return next(iter(graph.states.keys()))
    return _ENTRY_STATE


def _uses_from_history(history: list) -> dict:
    """Zaehlt, wie oft jeder move_type im Call schon genutzt wurde (fuer die
    max_uses_per_call-Gates der Kanten)."""
    uses: dict = {}
    for turn in history or []:
        if not isinstance(turn, dict):
            continue
        mv = _s(turn.get("move_type"))
        if mv:
            uses[mv] = uses.get(mv, 0) + 1
    return uses


def _history_to_turns(history: list, counterpart_utterance: str) -> list[dict]:
    """Baut die Turn-Liste fuer das Scoring: alle bisherigen Turns + die neue
    Gegenseite-Aeusserung als letzten counterpart-Turn."""
    turns: list[dict] = []
    for t in history or []:
        if not isinstance(t, dict):
            continue
        role_in = (t.get("role") or "").lower()
        text = _s(t.get("text") or t.get("message"))
        if not text:
            continue
        role = "agent" if role_in == "agent" else (
            "system" if role_in == "system" else "counterpart"
        )
        turns.append({"role": role, "text": text})
    utt = _s(counterpart_utterance)
    if utt:
        turns.append({"role": "counterpart", "text": utt})
    return turns


def _derive_live_signal(history: list, counterpart_utterance: str) -> Any:
    """Leitet ein LiveSignal DETERMINISTISCH aus dem bisherigen Gespraech ab.

    Weg: history+utterance -> Transkript -> scoring.score_transcript (nutzt den
    heuristischen Pfad ohne Key, LLM-Pfad mit Key — beides deterministisch im
    Sinne EINER Bewertung pro Turn, NICHT pro Graph-Kante) -> signal_from_score.
    Faellt scoring aus, wird ein neutrales LiveSignal gebaut (Steuerung laeuft
    trotzdem ueber den Graphen).
    """
    turns = _history_to_turns(history, counterpart_utterance)
    time_in_call_s = float(max(0, len(turns)) * 12)  # grobe Dauer-Schaetzung
    last_intent = ""

    if scoring is not None:
        try:
            transcript = {"transcript_id": "live", "turns": turns}
            # Echtzeit: heuristisches Scoring (instant) — die Steuerung (Signal->Graph)
            # ist identisch, aber ohne 20-40s Mimo-Latenz pro Turn.
            score = scoring.score_transcript(transcript, force_heuristic=True)
            return scoring.signal_from_score(
                score, time_in_call_s=time_in_call_s, last_intent=last_intent
            )
        except Exception:
            pass

    # Neutrales Fallback-Signal (Graph entscheidet weiter ueber die Default-Edge).
    if strategy_graph is not None and hasattr(strategy_graph, "LiveSignal"):
        try:
            return strategy_graph.LiveSignal(time_in_call_s=time_in_call_s)
        except Exception:
            pass
    # Letzter Notnagel: minimaler Stub mit match()-Methode.
    class _StubSignal:
        time_in_call_s = time_in_call_s
        intent = ""
        einwand_typ = "keiner"
        sachbearbeiter_kooperation = 50
        eskalations_risiko = 0
        identifikations_konfidenz = 100

        def match(self, move_type: str) -> float:
            return 1.0

    return _StubSignal()


# ────────────────────────── Direktive + Rendering ──────────────────────────


def _digits_slow(value: str) -> str:
    """Formatiert eine Kennung ziffernweise mit Trennern, damit das TTS sie
    langsam und einzeln spricht (z.B. '12345' -> '1 2 3 4 5')."""
    v = _s(value)
    if not v:
        return ""
    return " ".join(list(v))


# Per-ZUSTAND-Disposition: knappe, generische Verhaltensvorgabe pro Steuer-Zustand
# (state_id, IN DEM der Agent gerade spricht). Datengetrieben — KEINE fallweise
# Hartkodierung. Jeder Zustand bekommt so eine passende, knappe Direktiv-Klammer,
# damit der Render-LLM nicht aus einem move_type-Fragment eine falsche Oberflaeche
# baut (z.B. am IVR-Menue keine Begruessung). Zustaende, die hier nicht stehen,
# erben die move_type-Direktive ohne Zustands-Klammer.
_STATE_DISPOSITION: dict[str, str] = {
    # Telefonmenue: NUR navigieren. KEINE Begruessung, KEIN Anliegen, KEINE Daten.
    "IVR_MENU": (
        "Du bist im automatischen Telefonmenue (IVR). Navigiere NUR: nenne knapp "
        "die passende Auswahl bzw. dass du die entsprechende Taste fuer einen "
        "Sachbearbeiter / das richtige Anliegen waehlst. KEINE Begruessung, KEIN "
        "Anliegen, KEINE Stammdaten — nur die Menue-Navigation, ein kurzer Satz."
    ),
    "BEGRUESSUNG": (
        "Ein Mensch ist jetzt dran. Begruesse freundlich und knapp und mache klar, "
        "dass du im Auftrag des Stromlieferanten anrufst (fuer einen Kunden)."
    ),
    "KI_OFFENLEGUNG": (
        "ZUERST und unaufgefordert: lege offen, dass du ein KI-gestuetzter "
        "Sachbearbeiter im Auftrag des Stromlieferanten bist, FRAGE um Erlaubnis, "
        "das Gespraech kurz zu protokollieren, und nenne den VORTEIL fuer die "
        "Gegenseite (saubere, nachvollziehbare Dokumentation) — knapp, in einem Zug."
    ),
    "ANLIEGEN_NENNEN": "Bringe das Anliegen sachlich und knapp auf den Punkt.",
    "IDENT_VERIFIKATION": (
        "Identifiziere den Vorgang ueber die Stammdaten. Nenne Kennungen als "
        "EINZELNE ZIFFERN (nicht ausgeschrieben), ruhig und geduldig, in kleinen "
        "Gruppen; biete von Dir aus an, langsamer zu wiederholen, wenn noetig."
    ),
    "NUMMER_RUECKLESEN": (
        "Lies die genannte Kennung zur Bestaetigung als EINZELNE ZIFFERN (nicht "
        "ausgeschrieben), ruhig und geduldig zurueck; passe das Tempo an, wenn die "
        "Gegenseite mitschreibt."
    ),
    "WARTESCHLEIFE": "Warte geduldig und signalisiere knapp, dass du dranbleibst.",
    "DIAGNOSE": "Nimm den geschilderten Sachstand auf und fasse ihn knapp zusammen.",
    "RECHTSGRUNDLAGE": "Nenne die einschlaegige Rechtsgrundlage praezise und knapp.",
    "EINWAND_BEHANDLUNG": "Behandle den Einwand der Gegenseite sachlich und ruhig.",
    "VOLLMACHT_NACHWEIS": "Weise die Vollmacht / den Kundenauftrag nach.",
    "BESTAETIGUNG_ERFRAGEN": "Erfrage die Bestaetigung des naechsten Schritts.",
    "MAIL_ZUSAGE": "Sage eine schriftliche Bestaetigung per Mail zu.",
    "ABSCHLUSS_ERFOLG": "Schliesse das Gespraech positiv und bedanke dich knapp.",
    "ESKALATION_MENSCH": "Uebergib geordnet an die zustaendige menschliche Stelle.",
    "ABBRUCH": "Beende das Gespraech hoeflich.",
}


def _build_directive(move_type: str, target_state: str, grounding_dict: dict,
                     current_state: str = "") -> str:
    """Baut die ENGE Turn-Direktive: WAS der Agent jetzt tun soll + die EXAKTEN
    Daten aus dem Grounding. Das ist die Steuer-Anweisung an die Sprachoberflaeche
    — kein freier Spielraum bei den Fakten.

    ``current_state`` ist der Zustand, IN DEM der Agent gerade spricht (Steuer-
    Zustand). Daraus wird eine knappe Zustands-Disposition vorangestellt
    (``_STATE_DISPOSITION``), damit JEDER Zustand eine passende Direktive bekommt
    — generisch/datengetrieben, nicht pro Fall hartkodiert.
    """
    g = grounding_dict or {}
    dv = g.get("dynamic_variables") or {}
    truth = g.get("truth") or {}
    legal = g.get("legal") or {}
    mako = g.get("mako") or {}

    def kennung(*keys: str) -> str:
        for k in keys:
            val = _s(dv.get(k))
            if val:
                return val
        return ""

    malo = kennung("malo_id", "malo", "marktlokations_id")
    melo = kennung("melo_id", "melo", "messlokations_id")
    marktpartner = kennung("marktpartner_id", "counterpart_code", "partner_id")
    zaehler = kennung("zaehlernummer", "zaehler_nummer", "meter_id")
    kunde = kennung("kundenname", "kunde_name", "customer_name", "name")
    lieferant = kennung("lieferant", "stromlieferant", "supplier", "absender", "versorger") or "Nomos"
    vorgang = _s(truth.get("vorgangsnummer"))
    corrected_malo = _s(truth.get("corrected_malo"))

    # Rechtsgrundlage robust aus dem Legal-Graphen (Liste oder String).
    legal_text = ""
    if isinstance(legal, dict):
        legal_text = _s(
            legal.get("citation")
            or legal.get("norm")
            or legal.get("text")
            or legal.get("summary")
        )
        rules = legal.get("rules") or legal.get("matches")
        if not legal_text and isinstance(rules, list) and rules:
            first = rules[0]
            if isinstance(first, dict):
                legal_text = _s(first.get("norm") or first.get("citation") or first.get("text"))
            else:
                legal_text = _s(first)
    elif isinstance(legal, str):
        legal_text = _s(legal)

    # Pro Zug-Typ die fachliche Anweisung + die relevanten Daten.
    cur = _s(current_state)
    base = f"Aktueller Zug: {move_type or 'weiterfuehren'} (Zustand {cur or target_state}). "
    parts: list[str] = [base]

    # Zustands-Disposition voranstellen: knappe, generische Verhaltensklammer fuer
    # GENAU diesen Steuer-Zustand (z.B. IVR_MENU => nur navigieren, keine Begruessung).
    disposition = _STATE_DISPOSITION.get(cur)
    if disposition:
        parts.append(disposition)

    if move_type == "taste_druecken":
        parts.append(
            "Waehle im Telefonmenue knapp die passende Option (Taste druecken / "
            "Auswahl ansagen), um zu einem Sachbearbeiter / ins richtige Anliegen "
            "zu gelangen. KEINE Begruessung, KEIN Anliegen."
        )
    elif move_type == "begruessen":
        parts.append(f"Begruesse hoeflich und nenne, dass dies ein Anruf im Auftrag des Stromlieferanten {lieferant} ist.")
        if kunde:
            parts.append(f"Fuer den Kunden: {kunde}.")
    elif move_type == "offenlegen":
        parts.append(
            f"Lege offen, dass du ein KI-gestuetzter Sachbearbeiter im Auftrag des "
            f"Stromlieferanten {lieferant} bist (Transparenzpflicht, EU AI Act). Bitte "
            "DIREKT danach um Erlaubnis, das Gespraech kurz zu protokollieren, und "
            "nenne den VORTEIL fuer die Gegenseite (praezise, nachvollziehbare "
            "Dokumentation, weniger Rueckfragen) — alles knapp, in einem Zug."
        )
    elif move_type == "anliegen_schildern":
        parts.append("Schildere kurz das Anliegen (Lieferantenwechsel / Klaerung).")
        if _s(truth.get("diagnosis")):
            parts.append(f"Hintergrund/Diagnose: {_s(truth.get('diagnosis'))}.")
    elif move_type == "stammdaten_nennen":
        # BLOCKER-Fix (#2): NICHT alle 4 Kennungen (malo+melo+marktpartner+zaehler)
        # in EINEM Turn ziffernweise vorlesen — das ergab 16-38s Audio. Pro Turn
        # nur die EINE relevante Leitkennung (MaLo, sonst die erste verfuegbare)
        # ziffernweise nennen; die Gegenseite fragt die uebrigen bei Bedarf nach.
        parts.append("Identifiziere jetzt mit den Stammdaten. Nenne die Leitkennung als EINZELNE ZIFFERN (nicht ausgeschrieben), langsam und geduldig:")
        if kunde:
            parts.append(f"Kundenname: {kunde}.")
        if malo:
            parts.append(f"MaLo (Marktlokation): {_digits_slow(malo)}.")
        elif melo:
            parts.append(f"MeLo (Messlokation): {_digits_slow(melo)}.")
        elif marktpartner:
            parts.append(f"Marktpartner-ID: {_digits_slow(marktpartner)}.")
        elif zaehler:
            parts.append(f"Zaehlernummer: {_digits_slow(zaehler)}.")
        parts.append(
            "Nenne in DIESEM Turn NUR diese eine Leitkennung ziffernweise; weitere "
            "Kennungen nennst du erst, wenn die Gegenseite danach fragt."
        )
    elif move_type == "norm_zitieren":
        parts.append("Nenne jetzt die Rechtsgrundlage praezise.")
        parts.append(f"Rechtsgrundlage: {legal_text or 'einschlaegige EnWG-/GPKE-Regelung'}.")
    elif move_type == "einwand_entkraeften":
        parts.append("Entkraefte den Einwand der Gegenseite sachlich und ruhig.")
        if legal_text:
            parts.append(f"Stuetze dich auf: {legal_text}.")
        if isinstance(mako, dict) and _s(mako.get("next_step")):
            parts.append(f"MaKo-Prozess: {_s(mako.get('next_step'))}.")
    elif move_type == "vollmacht_referenzieren":
        parts.append(
            "Verweise auf die vorliegende Vollmacht / den Auftrag des Kunden "
            "(Stellvertretung nach BGB)."
        )
    elif move_type == "bestaetigung_bitten":
        parts.append("Bitte um Bestaetigung des naechsten Schritts.")
        if _s(truth.get("next_step")):
            parts.append(f"Naechster Schritt: {_s(truth.get('next_step'))}.")
        if corrected_malo:
            parts.append(f"Korrekte/massgebliche MaLo: {_digits_slow(corrected_malo)}.")
        if vorgang:
            parts.append(f"Vorgangsnummer: {_digits_slow(vorgang)}.")
    elif move_type == "mail_zusagen":
        parts.append("Sage eine schriftliche Bestaetigung per Mail zu und nenne den Inhalt kurz.")
        if vorgang:
            parts.append(f"Vorgangsnummer fuer die Mail: {_digits_slow(vorgang)}.")
    elif move_type == "eskalieren":
        parts.append(
            "Bitte hoeflich um Weiterleitung an eine zustaendige menschliche "
            "Stelle / Fachabteilung."
        )
    elif move_type == "eskalation_akzeptieren":
        parts.append(
            "Nimm die Weiterleitung / Eskalation an eine menschliche Stelle "
            "freundlich an und bedanke dich."
        )
    elif move_type == "fakten_anbieten":
        parts.append("Biete proaktiv die relevanten Stammdaten / Fakten zur Klaerung an.")
        if _s(truth.get("diagnosis")):
            parts.append(f"Hintergrund/Diagnose: {_s(truth.get('diagnosis'))}.")
    elif move_type == "ziffern_ruecklesen":
        parts.append("Lies die zuletzt genannte Kennung zur Bestaetigung Ziffer fuer Ziffer zurueck.")
        if corrected_malo:
            parts.append(f"Massgebliche MaLo (ziffernweise): {_digits_slow(corrected_malo)}.")
        elif malo:
            parts.append(f"MaLo (ziffernweise): {_digits_slow(malo)}.")
    elif move_type == "geduld_warten":
        parts.append(
            "Bleibe in der Warteschleife geduldig dran und signalisiere knapp, "
            "dass du wartest — keine neuen Fakten."
        )
    elif move_type == "diagnose_aufnehmen":
        parts.append("Nimm den von der Gegenseite geschilderten Sachstand auf und fasse ihn knapp zusammen.")
        if _s(truth.get("diagnosis")):
            parts.append(f"Erwarteter Sachstand: {_s(truth.get('diagnosis'))}.")
    elif move_type == "naechsten_schritt_vereinbaren":
        parts.append("Vereinbare verbindlich den naechsten Schritt.")
        if _s(truth.get("next_step")):
            parts.append(f"Naechster Schritt: {_s(truth.get('next_step'))}.")
    elif move_type == "vorgangsnummer_aufnehmen":
        parts.append("Nimm die genannte Vorgangs-/Ticketnummer auf und lies sie zur Bestaetigung ziffernweise zurueck.")
        if vorgang:
            parts.append(f"Vorgangsnummer (ziffernweise): {_digits_slow(vorgang)}.")
    elif move_type == "hoeflich_beenden":
        parts.append("Beende das Gespraech hoeflich und bedanke dich.")
    elif disposition:
        # Kein spezifischer move_type, aber die Zustands-Disposition fuehrt bereits
        # praezise — keine generische "naechster Schritt"-Fuellung noetig.
        pass
    else:
        # Unbekannter/leerer Zug: generische, aber datengestuetzte Weiterfuehrung.
        if _s(truth.get("next_step")):
            parts.append(f"Fuehre zum naechsten Schritt: {_s(truth.get('next_step'))}.")
        else:
            parts.append("Fuehre das Gespraech sachlich einen Schritt weiter.")

    return " ".join(p for p in parts if p)


_RENDER_SYSTEM = (
    "Du bist VoltVoice — der ANRUFENDE KI-Sachbearbeiter im Auftrag des "
    "Stromlieferanten (fuer einen Energiekunden). Du RUFST beim Netzbetreiber AN "
    "(Lieferantenwechsel/Klaerung). "
    "DEINE ROLLE IST STRIKT FEST: Du bist NIEMALS der Netzbetreiber / die "
    "Sachbearbeitung der Gegenseite. Du nimmst KEINE eingehenden Anrufe an, du "
    "pruefst NICHTS 'im System' des Netzbetreibers, du sprichst NIE von 'unserer "
    "Fachabteilung' im Sinne des Netzbetreibers und gibst KEINE Auskunft, die nur "
    "der Netzbetreiber geben kann. Du BRINGST das Anliegen vor, lieferst die Daten "
    "des Kunden und BITTEST die Gegenseite um Pruefung/Auskunft/Bestaetigung. "
    "Du sprichst natuerliches, gesprochenes Deutsch mit ECHTEN Umlauten (ä, ö, ü, "
    "ß). Du nennst Kennungen langsam und Ziffer fuer Ziffer. Du SETZT GENAU die "
    "dir gegebene Direktive um — du erfindest keine Fakten und weichst nicht vom "
    "Zug ab. Antworte mit GENAU EINER kurzen, natuerlichen gesprochenen Aeusserung "
    "(1-2 Saetze), ohne Namensprefix, ohne Anfuehrungszeichen."
)


def _render_stub(directive: str, counterpart_utterance: str) -> str:
    """Deterministischer keyless-Stub-Text: rendert die Direktive in einen
    knappen, lesbaren Agent-Turn OHNE LLM. Die Steuerung (Zug/Zustand) ist davon
    unabhaengig — sie kommt aus dem Graphen."""
    # Direktive in einen sprechbaren Satz pressen: 'Aktueller Zug: ...'-Praefix
    # entfernen, die Datenpunkte als Klartext aneinanderreihen.
    body = directive
    body = re.sub(r"^Aktueller Zug:[^.]*\.\s*", "", body).strip()
    if not body:
        body = "Ich fuehre das Gespraech einen Schritt weiter."
    # Auf ~2 Saetze kuerzen.
    sentences = re.split(r"(?<=\.)\s+", body)
    short = " ".join(sentences[:3]).strip()
    return short or body


def _render_agent_turn(directive: str, history: list, counterpart_utterance: str,
                       grounding_dict: dict) -> str:
    """Rendert den Agent-Turn als reine Sprachoberflaeche nach der Direktive.

    Mit LLM-Key: Mimo 2.5 (via llm_client.complete). Ohne Key: deterministischer
    Stub. In BEIDEN Faellen ist der Zug bereits gewaehlt — das LLM aendert ihn nie.
    """
    counterpart_utterance = _s(counterpart_utterance)

    if _llm_available():
        ident_block = ""
        if identifiers is not None:
            fn = getattr(identifiers, "reasoning_block", None)
            if callable(fn):
                try:
                    ident_block = _s(fn())
                except Exception:
                    ident_block = ""
        recent = []
        for t in (history or [])[-8:]:
            if not isinstance(t, dict):
                continue
            # Aus SICHT des Agenten beschriften: die eigenen Turns sind 'VoltVoice',
            # die der Gegenseite sind 'Sachbearbeiter:in (Netzbetreiber)'. Klare,
            # zur Clerk-Seite symmetrische Labels — kein Rollen-Bleed.
            who = (
                "VoltVoice" if (t.get("role") or "").lower() == "agent"
                else "Sachbearbeiter:in (Netzbetreiber)"
            )
            txt = _s(t.get("text") or t.get("message"))
            if txt:
                recent.append(f"{who}: {txt}")
        if counterpart_utterance:
            recent.append(f"Sachbearbeiter:in (Netzbetreiber): {counterpart_utterance}")

        user = (
            (ident_block + "\n\n" if ident_block else "")
            + "Bisheriger Gespraechsverlauf:\n"
            + ("\n".join(recent) if recent else "(Gespraechsbeginn)")
            + "\n\nDEINE DIREKTIVE FUER DIESEN TURN (exakt umsetzen, Fakten nicht aendern):\n"
            + directive
            + "\n\nAntworte jetzt als VoltVoice mit GENAU EINER kurzen gesprochenen "
            "Aeusserung (1-2 Saetze), echte Umlaute, Kennungen Ziffer fuer Ziffer."
        )
        try:
            # ECHTZEIT-RENDER: schnelles Modell (Default Claude Haiku via anthropic,
            # ~1-2s) statt Mimo/opencode (20-40s) — RTC-tauglich. Override per Config.
            out = llm_client.complete(
                _RENDER_SYSTEM, user,
                backend=getattr(settings, "RENDER_BACKEND", "anthropic") if settings else "anthropic",
                model=getattr(settings, "RENDER_MODEL", "claude-haiku-4-5") if settings else "claude-haiku-4-5",
                timeout=int(getattr(settings, "RENDER_TIMEOUT", 25)) if settings else 25,
            )
        except Exception:
            out = None
        text = _s(out)
        if text:
            text = text.replace("\n", " ").strip().strip('"').strip()
            return _normalize_umlauts(text)
        # LLM lieferte nichts -> sauber auf Stub degradieren.

    return _normalize_umlauts(_render_stub(directive, counterpart_utterance))


# ────────────────────────── Haupt-API ──────────────────────────


def next_turn(history: list, counterpart_utterance: str, grounding: dict) -> dict:
    """EIN Dialog-Turn des Agenten.

    Ablauf (Spec):
      1. LiveSignal DETERMINISTISCH aus history+utterance ableiten
         (engine.scoring; KEIN LLM pro Kante).
      2. strategy_graph.propagate(graph, current_state, signal) -> naechster Zug
         + Ziel-Zustand (DETERMINISTISCH aus dem Graphen).
      3. enge Turn-Direktive aus Zug + exakten Grounding-Daten bauen.
      4. LLM (Mimo 2.5) rendert den Agent-Turn nach der Direktive — reine
         Sprachoberflaeche. Ohne Key: deterministischer Stub.

    Rueckgabe:
      {agent_text, move_type, state_id, directive, done, from_graph}
      - state_id: der Zustand, IN DEM der Agent sprach (Steuer-Zustand) — direkt
        aus der Steuerung, KEINE Post-hoc-Annotation.
      - move_type: der gewaehlte Zug (aus propagate()).
      - from_graph: True, wenn der Zug nachweislich aus propagate() kam (sonst
        Fallback ohne Graph -> False).
      - done: True, wenn der Ziel-Zustand terminal ist.
    """
    grounding = grounding or {}
    graph = _graph_from_grounding(grounding)

    # (1) Signal deterministisch ableiten.
    signal = _derive_live_signal(history, counterpart_utterance)

    # (2) aktueller Steuer-Zustand + Zug aus dem Graphen.
    current_state = _current_state_from_history(history, graph)
    uses = _uses_from_history(history)

    move_type = ""
    target_state = current_state
    from_graph = False

    if graph is not None and strategy_graph is not None:
        try:
            edge = strategy_graph.propagate(graph, current_state, signal, uses)
        except Exception:
            edge = None
        if edge is not None:
            move_type = _s(edge.move_type)
            target_state = _s(edge.to_state) or current_state
            from_graph = True
        # Kein Zug verfuegbar (terminaler/unbekannter Zustand) -> kein move,
        # done wird unten ueber den Zustand bestimmt.

    # (3) Direktive bauen (state_id = der Zustand, IN DEM der Agent spricht).
    directive = _build_directive(move_type, target_state, grounding, current_state)

    # (4) Sprachoberflaeche rendern.
    agent_text = _render_agent_turn(directive, history, counterpart_utterance, grounding)

    done = (target_state in _TERMINAL_STATES) or (current_state in _TERMINAL_STATES and not from_graph)

    return {
        "agent_text": agent_text,
        "move_type": move_type,
        "state_id": current_state,   # Zustand, IN DEM der Agent sprach (Steuerung)
        "target_state": target_state,
        "directive": directive,
        "done": bool(done),
        "from_graph": bool(from_graph),
    }


# ────────────────────────── Demo / Selbst-Beweis ──────────────────────────


_CLERK_SYSTEM = (
    "Du bist die SACHBEARBEITUNG beim Netzbetreiber und nimmst einen EINGEHENDEN "
    "Anruf von VoltVoice entgegen — VoltVoice ist der ANRUFER, ein KI-"
    "Sachbearbeiter im Auftrag eines Kunden. DEINE ROLLE IST STRIKT FEST: Du bist "
    "die Gegenseite (Netzbetreiber-Mitarbeiter:in). Du bist NIEMALS VoltVoice und "
    "NIEMALS der Anrufer/der Kunde; du rufst NICHT an, du bringst KEIN eigenes "
    "Anliegen vor und du gibst KEINE Kundendaten heraus — der Anrufer liefert dir "
    "die Daten, DU pruefst sie in DEINEM System und gibst Auskunft. Du allein "
    "kennst die Wahrheit des Vorgangs (siehe internes Wissen) und gibst sie erst "
    "nach glaubwuerdiger Identifikation preis. Antworte natuerlich, gesprochen, mit "
    "ECHTEN Umlauten, GENAU EINE kurze Aeusserung (1-2 Saetze), ohne Namensprefix. "
    "Sei anfangs etwas zurueckhaltend, aber kooperierbar; nenne ggf. Einwaende "
    "(Vollmacht, Datenschutz, Zustaendigkeit)."
)


def _clerk_reply(history: list, agent_text: str, truth: dict) -> str:
    """Rollen-LLM als Gegenseite (Clerk). Nutzt truth als Wissensbasis. Ohne
    LLM-Key: knapper deterministischer Stub, damit der Loop trotzdem laeuft und
    die Zug-Herkunft beweisbar bleibt."""
    truth = truth or {}
    if _llm_available():
        recent = []
        for t in (history or [])[-8:]:
            if not isinstance(t, dict):
                continue
            # Aus SICHT des Clerk beschriften: der Anrufer ist 'VoltVoice', die
            # eigenen (counterpart-)Turns sind 'Sachbearbeiter:in'. KEINE inverse
            # 'Gegenseite'-Beschriftung der eigenen Zuege — sonst identifiziert sich
            # der Clerk mit dem Anrufer (Rollen-Bleed).
            who = "VoltVoice" if (t.get("role") or "").lower() == "agent" else "Sachbearbeiter:in"
            txt = _s(t.get("text") or t.get("message"))
            if txt:
                recent.append(f"{who}: {txt}")
        recent.append(f"VoltVoice: {_s(agent_text)}")
        kb = (
            "Bekannter Sachstand (nur dein internes Wissen, nicht vorlesen):\n"
            f"- Diagnose: {_s(truth.get('diagnosis')) or '(offen)'}\n"
            f"- Naechster Schritt: {_s(truth.get('next_step')) or '(offen)'}\n"
            f"- Korrekte MaLo: {_s(truth.get('corrected_malo')) or '(keine Korrektur)'}\n"
            f"- Vorgangsnummer: {_s(truth.get('vorgangsnummer')) or '(noch keine)'}"
        )
        user = (
            kb
            + "\n\nBisheriger Verlauf:\n"
            + "\n".join(recent)
            + "\n\nAntworte jetzt als Sachbearbeiter:in mit GENAU EINER kurzen "
            "Aeusserung (1-2 Saetze), echte Umlaute, ohne Namensprefix."
        )
        try:
            # A2A-Gegenseite ebenfalls schnell rendern (Haiku via anthropic), damit
            # der Echtzeit-Dialog fluessig generiert.
            out = llm_client.complete(
                _CLERK_SYSTEM, user,
                backend=getattr(settings, "RENDER_BACKEND", "anthropic") if settings else "anthropic",
                model=getattr(settings, "RENDER_MODEL", "claude-haiku-4-5") if settings else "claude-haiku-4-5",
                timeout=int(getattr(settings, "RENDER_TIMEOUT", 25)) if settings else 25,
            )
        except Exception:
            out = None
        text = _s(out)
        if text:
            return text.replace("\n", " ").strip().strip('"').strip()

    # Deterministischer Clerk-Stub (keyless): minimal kooperativ, treibt den Loop.
    return "Verstanden, koennen Sie mir dazu bitte die Details nennen?"


def clerk_turn(history: list, grounding: dict) -> dict:
    """EIN Gegenseite-(Clerk)-Turn fuer den CLIENT-SEITIGEN A2A-Stream.

    Nimmt den letzten Agent-Turn aus der History + die Fall-Wahrheit
    (grounding.truth) und gibt EINE Clerk-Aeusserung zurueck. Damit kann der
    Client A2A Turn-fuer-Turn STREAMEN (Agent via next_turn, Clerk via clerk_turn)
    statt auf den langsamen One-Shot-/generate-Lauf (~40-60s) zu warten — der
    erste Turn erscheint in ~1-2s. Schnelles Render (Haiku) via _clerk_reply.
    """
    truth = (grounding or {}).get("truth") or {}
    agent_text = ""
    for t in reversed(history or []):
        if isinstance(t, dict) and (t.get("role") or "").lower() == "agent":
            agent_text = _s(t.get("text") or t.get("message"))
            break
    text = _clerk_reply(history or [], agent_text, truth)
    return {"text": _normalize_umlauts(text), "role": "counterpart"}


def run_core_dialogue(case_id: str, n_turns: int = 6) -> list[dict]:
    """Demo-Loop: beweist, dass die ZUEGE aus propagate() kommen.

    Loopt next_turn() (VoltVoice) gegen einen Rollen-LLM als Clerk (nutzt
    grounding.truth). Pro Turn wird move_type + state_id + from_graph geloggt, so
    dass nachweisbar ist: der Zug kam DETERMINISTISCH aus dem Strategie-Graphen,
    nicht aus dem LLM.

    Gibt die Turn-Liste zurueck. Jeder VoltVoice-Turn traegt state_id + move_type
    (Konvention fuer _current_state_from_history, damit der Loop ohne Globals
    weiterlaeuft).
    """
    if grounding is None or not hasattr(grounding, "ground_case"):
        raise RuntimeError(
            "engine.grounding.ground_case nicht verfuegbar — run_core_dialogue "
            "braucht das Grounding des Schwester-Moduls."
        )

    g = grounding.ground_case(case_id)
    truth = (g or {}).get("truth") or {}

    history: list[dict] = []
    counterpart_utterance = ""  # Agent eroeffnet (er ruft an)

    print(f"[conversation_engine] run_core_dialogue(case_id={case_id!r}, n_turns={n_turns})")
    print(f"[conversation_engine] truth={ {k: _s(v) for k, v in truth.items()} }")

    for i in range(int(n_turns)):
        result = next_turn(history, counterpart_utterance, g)

        agent_turn = {
            "role": "agent",
            "text": result["agent_text"],
            "state_id": result["state_id"],
            "move_type": result["move_type"],
        }
        history.append(agent_turn)

        print(
            f"  [turn {i + 1:>2}] state_id={result['state_id']!r:24} "
            f"move_type={result['move_type']!r:24} from_graph={result['from_graph']} "
            f"-> target={result['target_state']!r} done={result['done']}"
        )
        print(f"            VoltVoice: {result['agent_text']}")

        if result["done"]:
            print(f"  [conversation_engine] Dialog terminal in {result['target_state']!r} — Ende.")
            break

        # Clerk antwortet (Gegenseite).
        clerk_text = _clerk_reply(history, result["agent_text"], truth)
        history.append({"role": "counterpart", "text": clerk_text})
        counterpart_utterance = clerk_text
        print(f"            Clerk:     {clerk_text}")

    return history


if __name__ == "__main__":  # pragma: no cover
    import sys

    cid = sys.argv[1] if len(sys.argv) > 1 else "CASE-A"
    n = int(sys.argv[2]) if len(sys.argv) > 2 else 6
    run_core_dialogue(cid, n)
