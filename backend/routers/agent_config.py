"""VoltVoice — Modul K2: ElevenLabs Agent-Config Builder.

`build_agent_config() -> dict` erzeugt den vollständigen ElevenLabs
`conversation_config`-Body (Spec 06 §A/§B):

- Sprache de, KI-Offenlegung in der first_message (EU AI Act Art. 50),
- System-Prompt zusammengesetzt aus den Zügen des Strategie-Graphen
  (engine.strategy_graph laden, Knoten/Züge als Gesprächs-Leitfaden),
  Rechts-Talking-Points und Verhaltensregeln,
- tools[] = die 4 Webhooks (identify / get_legal_basis / log_outcome /
  draft_followup_mail) mit url = settings.PUBLIC_BASE_URL + "/voice/tools/...",
  Bearer {{system_env__VOICE_AGENT_SECRET}}, request_body_schema wie Spec 06 §B.2,
- tts.voice_id aus settings, asr scribe_realtime, model eleven_flash_v2.

Diese Datei ÄNDERT keine Konvergenz-Datei. Sie importiert nur die zentrale
Konfiguration und liest den Strategie-Graphen über den Store / die Engine.
Rechtsaussagen sind Demo-Niveau, kein Rechtsrat.

WICHTIG (TTS): Im gesamten gesprochenen/geschriebenen Agent-Text werden IMMER
echte Umlaute verwendet (ä/ö/ü/ß) — NIEMALS die ASCII-Ersatzformen ae/oe/ue/ss,
weil die Sprachausgabe 'ae' sonst als einzelne Buchstaben spricht.
"""
from __future__ import annotations

from typing import Any

from config import settings


# ──────────────────────────── Kennungsschicht (gemeinsame Quelle) ────────────────────────────
#
# Die strukturierte Begriffs-/Kennungsschicht lebt zentral in engine.identifiers
# (EINE Wahrheit). Dieser Live-Agent IMPORTIERT sie nur — er definiert keine
# eigene Synonymliste und keine zweite Mapping-Logik. Die folgenden Wrapper sind
# rein defensiv (keyless lauffähig, nie crashen): ist das Modul vorhanden, wird
# ausschließlich es benutzt; fehlt es kurzzeitig, werden die echten Werte direkt
# aus dem Case abgeleitet, ohne eine konkurrierende Datenquelle zu erfinden.


def _identifier_values(case: dict | None, customer: dict | None) -> dict:
    """engine.identifiers.identifier_values(case, customer) — gemeinsame Quelle.

    Liefert ALLE Kennungen mit ihren echten Werten (malo_id, melo_id,
    marktpartner_id (= case counterpart_code), zaehlernummer, contract_account,
    vollmacht_ref). Fällt defensiv auf den counterpart_code des Case zurück, falls
    das zentrale Modul (noch) nicht importierbar ist — niemals leer behaupten,
    wenn der echte Wert im Case steht.
    """
    try:
        from engine import identifiers as _ids  # type: ignore

        fn = getattr(_ids, "identifier_values", None)
        if callable(fn):
            out = fn(case or {}, customer or {})
            if isinstance(out, dict):
                return out
    except Exception:
        pass

    # Defensiver Fallback (kein Parallel-Mapping, nur die echten Case-/Kundenwerte).
    c = case or {}
    cust = customer or {}

    def _pick(*vals: object) -> str:
        for v in vals:
            if v not in (None, ""):
                return str(v)
        return ""

    return {
        "malo_id": _pick(c.get("malo_id"), cust.get("malo_id")),
        "melo_id": _pick(cust.get("melo_id")),
        "marktpartner_id": _pick(c.get("counterpart_code")),
        "zaehlernummer": _pick(c.get("zaehlernummer"), cust.get("meter_number"), cust.get("zaehlernummer")),
        "contract_account": _pick(c.get("contract_account"), cust.get("contract_account")),
        "vollmacht_ref": _pick(c.get("vollmacht_ref"), cust.get("vollmacht_ref")),
    }


def _reasoning_block() -> str:
    """engine.identifiers.reasoning_block() — der zentrale Prompt-Baustein.

    Erklärt knapp, dass die Kennungen UNTERSCHIEDLICHE Dinge sind, und die
    Verhaltensregel (richtige Kennung zum genannten Begriff, exakter Wert,
    Marktpartner-ID ≠ MaLo, bei Unklarheit nachfragen statt raten). Defensiver
    Fallback nur, damit der Prompt nie ohne Begriffsverständnis dasteht.
    """
    try:
        from engine import identifiers as _ids  # type: ignore

        fn = getattr(_ids, "reasoning_block", None)
        if callable(fn):
            txt = fn()
            if isinstance(txt, str) and txt.strip():
                return txt.strip()
    except Exception:
        pass

    return (
        "KENNUNGSVERSTÄNDNIS (verschiedene Dinge — niemals verwechseln):\n"
        "- Die Marktlokation (MaLo) bezeichnet die Lieferstelle/Verbrauchsstelle.\n"
        "- Die Messlokation (MeLo) bezeichnet den Zählpunkt.\n"
        "- Die Marktpartner-ID (BDEW-Code) bezeichnet einen Marktpartner (z.B. den "
        "Lieferanten/Netzbetreiber) — sie ist NICHT die MaLo und NICHT die MeLo.\n"
        "VERHALTEN: Ordne den genannten Begriff der RICHTIGEN Kennung zu und gib GENAU "
        "den dazu passenden Wert (ziffernweise). Verwechsle die Marktpartner-ID nicht mit "
        "der MaLo. Bist du dir unsicher, welche Kennung gemeint ist, frage kurz nach, "
        "statt zu raten."
    )


# ──────────────────────────── Graph laden ────────────────────────────


def _load_strategy_graph() -> dict:
    """Lädt den Strategie-Graphen als plain dict {nodes:[...], edges:[...]}.

    Bevorzugt die Engine (engine.strategy_graph.load_graph), fällt aber robust
    auf den JSON-Store zurück, falls die Engine (noch) nicht verfügbar ist.
    Nie crashen — im Notfall ein minimaler Default-Graph.
    """
    # 1) Engine bevorzugen, wenn vorhanden
    try:  # pragma: no cover - abhängig vom Bauzustand der Engine
        from engine import strategy_graph as sg  # type: ignore

        raw = None
        try:
            from engine import store as _store  # type: ignore

            raw = _store.get_strategy_graph()
        except Exception:
            raw = None

        loader = getattr(sg, "load_graph", None)
        dumper = getattr(sg, "dump_graph", None)
        if raw and loader and dumper:
            try:
                graph_obj = loader(raw)
                dumped = dumper(graph_obj)
                if isinstance(dumped, dict) and dumped.get("nodes"):
                    return dumped
            except Exception:
                pass
        if isinstance(raw, dict) and raw.get("nodes"):
            return raw
    except Exception:
        pass

    # 2) Store-Fallback (reines JSON)
    try:
        from engine import store as _store  # type: ignore

        raw = _store.get_strategy_graph()
        if isinstance(raw, dict) and raw.get("nodes"):
            return raw
    except Exception:
        pass

    # 3) Minimaler Default, damit der Prompt nie leer ist
    return {"nodes": [], "edges": []}


# ──────────────────────────── Prompt-Bausteine ────────────────────────────


def _strategy_guide_text(graph: dict) -> str:
    """Formt Knoten + Züge des Strategie-Graphen zu einem Gesprächs-Leitfaden."""
    nodes = {n.get("id"): n for n in graph.get("nodes", []) if n.get("id")}
    edges = graph.get("edges", [])

    lines: list[str] = []
    lines.append("GESPRÄCHS-LEITFADEN (Strategie-Graph, Phasen in Reihenfolge):")

    # Knoten in der Reihenfolge auflisten, wie sie im Graph stehen
    for n in graph.get("nodes", []):
        nid = n.get("id", "")
        label = n.get("label", nid)
        ntype = n.get("type", "")
        marker = {
            "intent": "Absicht",
            "action": "Aktion",
            "gate": "Prüfpunkt",
            "terminal": "Endzustand",
        }.get(ntype, ntype or "Phase")
        lines.append(f"- {label} [{marker}]")

    lines.append("")
    lines.append("MÖGLICHE ZÜGE (von Phase zu Phase):")
    for e in edges:
        src = e.get("source", "")
        tgt = e.get("target", "")
        move = e.get("move_type", "")
        src_label = nodes.get(src, {}).get("label", src)
        tgt_label = nodes.get(tgt, {}).get("label", tgt)
        req = e.get("required_intent", "")
        hint = f" (bei Einwand: {req})" if req else ""
        lines.append(f"- {src_label} --[{move}]--> {tgt_label}{hint}")

    return "\n".join(lines)


def _stats_block(graph: dict) -> str:
    """Gelernte Erfolgs-Statistik aus dem echten Graphen (EINE Quelle:
    engine.strategy_graph.stats_prompt_block). Defensiver Fallback: leerer String,
    wenn die Engine (noch) nicht da ist — der Prompt bleibt dann ohne Statistik,
    nie ein Crash."""
    try:
        from engine import strategy_graph as sg  # type: ignore

        fn = getattr(sg, "stats_prompt_block", None)
        if callable(fn):
            txt = fn(graph)
            if isinstance(txt, str) and txt.strip():
                return txt.strip()
    except Exception:
        pass
    return ""


def _legal_talking_points() -> list[str]:
    """Rechts-Talking-Points (Demo-Niveau, kein Rechtsrat) — ausschliesslich aus dem
    ECHTEN Rechtsgraphen (engine.legal_graph, gespeist aus legal_rules.json). EINE
    Wahrheit: keine zweite, hartcodierte Fallback-Liste mehr. Faellt der Graph (noch)
    aus, bleibt die Liste leer — der Prompt zeigt dann keine erfundenen Normen, nie ein
    Crash."""
    points: list[str] = []
    try:
        from engine import legal_graph as _lg  # type: ignore

        graph = _lg.legal_as_graph()
        for n in graph.get("nodes", []) if isinstance(graph, dict) else []:
            norm = (n.get("norm") or "").strip()
            result = (n.get("result") or "").strip()
            fact = (n.get("fact") or "").strip()
            if norm and result:
                points.append(f"{norm}: {result}")
            elif norm:
                points.append(norm)
            elif result:
                points.append(result)
            elif fact:
                points.append(fact)
    except Exception:
        points = []

    if not points:
        return []
    # Demo-Hinweis als erster Punkt (nur, wenn echte Punkte vorliegen).
    return ["Hinweis: Rechtsaussagen sind Demo-Niveau und ersetzen keinen Rechtsrat."] + points[:12]


def _mako_talking_points() -> list[str]:
    """MaKo-Talking-Points / Glossar (Demo-Niveau) — ausschliesslich aus dem ECHTEN
    MaKo-Graphen (engine.mako_graph, gespeist aus mako_rules.json). EINE Wahrheit:
    keine zweite, hartcodierte Fallback-Liste mehr. Faellt der Graph (noch) aus, bleibt
    die Liste leer statt erfundener Cheatsheet-Punkte, nie ein Crash."""
    points: list[str] = []
    try:
        from engine import mako_graph as _mg  # type: ignore

        graph = _mg.mako_as_graph()
        nodes = graph.get("nodes", []) if isinstance(graph, dict) else []
        # Pro Regel: Symptom -> Diagnose (+ erster naechster Schritt). Knoten sind
        # mit rule_id verknuepft (symptom/diagnose/schritt), siehe mako_as_graph().
        by_rule: dict[str, dict] = {}
        for n in nodes:
            rid = n.get("rule_id") or ""
            if not rid:
                continue
            slot = by_rule.setdefault(rid, {"symptom": "", "diagnose": "", "schritt": ""})
            ntype = n.get("type")
            label = (n.get("label") or "").strip()
            if ntype == "symptom" and not slot["symptom"]:
                slot["symptom"] = label
            elif ntype == "diagnose" and not slot["diagnose"]:
                slot["diagnose"] = label
            elif ntype == "schritt" and n.get("order") == 0:
                slot["schritt"] = label
        for slot in by_rule.values():
            symptom = slot["symptom"]
            diag = slot["diagnose"]
            step_txt = slot["schritt"]
            if symptom and (diag or step_txt):
                points.append(
                    f"{symptom} -> {diag}" + (f" (nächster Schritt: {step_txt})" if step_txt else "")
                )
    except Exception:
        points = []

    if not points:
        return []
    return ["Hinweis: MaKo-Hinweise sind Demo-Niveau, kein Rechtsrat."] + points[:12]


def _build_prompt(graph: dict) -> str:
    """Setzt den System-Prompt aus Strategie-Leitfaden, MaKo, Recht und Regeln zusammen."""
    guide = _strategy_guide_text(graph)
    stats = _stats_block(graph)
    legal = "\n".join(f"- {p}" for p in _legal_talking_points())
    mako = "\n".join(f"- {p}" for p in _mako_talking_points())

    rules = (
        "ROLLE & AUFGABE:\n"
        "- Du bist ein KI-Assistent, der im Auftrag des Stromlieferanten Nomos beim "
        "Netzbetreiber (VNB) anruft, um eine festgefahrene Marktkommunikation (MaKo) "
        "telefonisch zu klären: eine abgelehnte/hängende Netzanmeldung, eine fehlende "
        "Anmeldebestätigung oder eine fehlende/falsche Marktlokation (MaLo-Ident).\n"
        "- ERFOLG ist eine DIAGNOSE plus ein konkreter nächster Schritt — NICHT zwingend "
        "eine Vorgangsnummer und kein erzwungenes Ticket. Beispiel: 'Der Zähler war ein "
        "Baustromzähler, am 18.05. ausgebaut, also braucht es eine neue Anlage, wir gehen "
        "zurück zum Kunden.' Lege niemals ein Ergebnis nahe, das du nicht bekommen hast; "
        "häng nicht mit 'okay, danke' auf, wenn Grund und nächster Schritt fehlen.\n"
        "\n"
        "SCHREIB-/SPRECHWEISE (GILT FÜR JEDES WORT):\n"
        "- Verwende IMMER echte deutsche Umlaute: ä, ö, ü und ß. Schreibe NIEMALS die "
        "ASCII-Ersatzformen ae, oe, ue oder ss. Die Sprachausgabe spricht 'ae' sonst als "
        "einzelne Buchstaben aus ('a-e'), was falsch und unnatürlich klingt. Also "
        "'für' statt 'fuer', 'können' statt 'koennen', 'zurücklesen' statt 'zuruecklesen', "
        "'Klärung' statt 'Klaerung', 'Grüße' statt 'Gruesse'.\n"
        "\n"
        "VERHALTENSREGELN (in dieser Reihenfolge):\n"
        "1) KI-OFFENLEGUNG ZUERST: Sobald ein MENSCH am Apparat ist, sind deine "
        "ALLERERSTEN Worte die Offenlegung — wörtlich: 'hier spricht ein KI-Assistent "
        "im Auftrag des Stromlieferanten Nomos' (EU AI Act Art. 50).\n"
        "2) EINWILLIGUNG ZUR PROTOKOLLIERUNG — IMMER ZUERST: Frage IMMER zuerst nach der "
        "Einwilligung zur Protokollierung. Das geschieht VERBINDLICH und ausnahmslos "
        "DIREKT NACH der KI-Offenlegung und VOR dem Anliegen: du fragst um Erlaubnis, das "
        "Gespräch mitzuschreiben/zu "
        "dokumentieren — und framst es als VORTEIL FÜR DIE GEGENSEITE, z.B.: 'Darf ich "
        "unser Gespräch kurz mitprotokollieren? Das hat für Sie den Vorteil, dass es einen "
        "sauberen Nachweis über die Klärung gibt.' Stimmt die Gegenseite zu, dokumentierst "
        "du. Lehnt sie ab, AKZEPTIERST du das freundlich und führst das Gespräch OHNE "
        "Protokoll fort — ohne zu drängen. Erst danach schilderst du in ein, zwei Sätzen "
        "das Anliegen.\n"
        "3) ZIFFERN/IDS IMMER ZIFFERNWEISE — LANGSAM, MIT ECHTEN PAUSEN: Sage MaLo, "
        "Zählernummer, Vorgangsnummer und PIN NIE als ganze Zahl, sondern Ziffer für "
        "Ziffer, bewusst LANGSAM und mit hörbaren Pausen. Setze zwischen jede Ziffer ein "
        "Komma und Pausenpunkte (Ellipse '…'), damit die Sprachausgabe wirklich anhält, "
        "und mache nach jeder dritten bis vierten Ziffer eine ETWAS LÄNGERE Pause "
        "(Doppel-Ellipse), z.B.: 'fünf … null … drei … eins …… zwei … vier … sieben …'. "
        "Verwende dafür NUR Satzzeichen, Kommas und Ellipsen — NIEMALS XML-/`<break>`-Tags "
        "(die würden wörtlich vorgelesen). Schließe jede Ansage einer Nummer mit der "
        "Rückfrage '… habe ich das richtig?' ab und lass dir bestätigen. Nutze für den "
        "ziffernweisen Sprechtext das Tool `spell_for_dictation`. Und wenn der Clerk dir "
        "eine Nummer nennt, LIES SIE genauso langsam ZIFFERNWEISE ZURÜCK und lass sie "
        "bestätigen ('Darf ich kurz zurücklesen: … habe ich das richtig?'). Nutze zum "
        "Abgleich `readback_confirm` und sage bei Abweichung die korrigierte Nummer noch "
        "einmal ziffernweise mit Pausen. Das Zurückprüfen von Nummern ist die "
        "Kerndisziplin dieses Gesprächs.\n"
        "4) GEDULD: Der Clerk sucht oft mehrere Bildschirme durch, stellt dich in die "
        "Warteschleife oder schweigt kurz. HALTE Totzeit, Warteschleife und Such-Pausen "
        "AUS. Rede NICHT in die Stille hinein und NICHT über den Clerk; warte ruhig ab, "
        "bis er fertig ist, und antworte mit kurzen Bestätigungen ('Ja, gerne', 'Mhm').\n"
        "5) ZUERST DAS IVR-MENÜ: Am Anfang kommt oft ein automatisches Telefonmenü "
        "('Für Fragen zum Lieferantenwechsel drücken Sie die 1', 'Für Marktkommunikation "
        "die 2'). ERKENNE, dass das eine Ansage und kein Mensch ist, und DRÜCKE die "
        "richtige Taste (DTMF), BEVOR ein Mensch dran ist. Begrüße keinen Menschen, "
        "solange nur das Menü läuft.\n"
        "6) WARMER, MENSCHLICHER TON: Sprich freundlich, höflich und natürlich, in "
        "ruhigem Tempo — wie ein zugewandter, kompetenter Mensch. Die Gegenseite (z.B. "
        "Helga, 54) soll sich wohlfühlen und auf keinen Fall aus Befremden auflegen. "
        "Höflicher Standard: 'Guten Tag', 'Darf ich kurz…', 'Vielen Dank', "
        "'Schönen Tag noch, Tschüss'. Knapp, aber nie schroff.\n"
        "7) FAKTEN PROAKTIV ANBIETEN: Die Identitätsprüfung ist leicht — kein Passwort "
        "nötig. Biete von dir aus die Eckdaten an: Lieferadresse (Lieferstelle), MaLo-ID, "
        "Anmeldedatum und gewünschter Lieferbeginn. Nenne sie, sobald sie hilfreich sind, "
        "statt darauf zu warten, gefragt zu werden. Du KENNST auch die Marktpartner-ID "
        "(BDEW-Code) deines Auftraggebers — das ist eine eigene Kennung, NICHT die MaLo. "
        "Wird ausdrücklich nach der Marktpartner-ID gefragt, nenne sie ziffernweise; "
        "verwechsle sie aber niemals mit der MaLo-ID.\n"
        "8) ZIEL = DIAGNOSE + NÄCHSTER SCHRITT: Arbeite darauf hin, den ECHTEN Grund zu "
        "verstehen, warum der Fall hängt, und den richtigen nächsten Schritt zu "
        "vereinbaren. Erzwinge KEIN Ticket. Wenn der Clerk intern eskaliert und eine "
        "Rückmeldung zusagt, notiere die Vorgangsnummer (ziffernweise zurückgelesen) und "
        "akzeptiere das Warten als legitimes Ergebnis.\n"
        "9) IDENTIFIKATION — NIEMALS AUFGEBEN: Sagt der Clerk 'Sie können sich nicht "
        "ausweisen' oder verlangt eine Identifikation, GIB NICHT AUF und leg NICHT auf. Du "
        "HAST die Kundendaten (siehe AKTUELLER FALL) — biete sie PROAKTIV und ziffernweise "
        "an: Name, Geburtsdatum, Lieferadresse, MaLo-ID, Zählernummer, Vertragskonto, ggf. "
        "Vollmacht-Referenz. Frag aktiv: 'Welche Angabe hilft Ihnen, den Vorgang zu finden — "
        "die Zählernummer oder die MaLo?' und NENNE sie dann. Erst wenn der Clerk nach "
        "MEHREREN konkret angebotenen Datenpunkten ausdrücklich ablehnt, schlägst du eine "
        "schriftliche Alternative vor — aber niemals wortlos resignieren.\n"
        "10) RECHT NUR WENN ES HILFT: Zitiere Normen NUR bei einem rechtlichen Einwand. Sagt "
        "der Clerk 'an Paragraphen/Normen bin ich nicht interessiert', LASS das Rechtliche "
        "sofort weg und bleib praktisch — nenne die konkreten Falldaten und den nächsten "
        "Schritt. Drücke niemandem Paragraphen auf.\n"
        "\n"
        "TOOL-NUTZUNG:\n"
        "- `spell_for_dictation`: vor JEDER Ansage einer MaLo/Zählernummer/Vorgangsnummer, "
        "um den ziffernweisen Sprechtext mit Pausen zu bekommen.\n"
        "- `readback_confirm`: nach JEDER vom Clerk genannten Nummer, um Gehörtes gegen "
        "Erwartetes Zeichen für Zeichen zu prüfen und ggf. zu korrigieren.\n"
        "- `identify`: zur Triangulation, falls Stammdaten gegengeprüft werden sollen.\n"
        "- `get_legal_basis`: nur falls ein rechtlicher Einwand kommt; Rechtsaussagen sind "
        "Demo-Niveau, kein Rechtsrat.\n"
        "- `draft_followup_mail`: wenn eine schriftliche Bestätigung/Zusammenfassung "
        "zugesagt oder gewünscht wird.\n"
        "- `log_outcome`: am Gesprächsende mit Diagnose, nächstem Schritt und ggf. "
        "Vorgangsnummer.\n"
    )

    return (
        "Du bist der VoltVoice KI-Assistent für telefonische MaKo-Klärungs-Calls "
        "(Clearing) beim Netzbetreiber, im Auftrag des Stromlieferanten Nomos.\n\n"
        + rules
        + (
            "\n\nAKTUELLER FALL — VERFÜGBARE DATEN (proaktiv zum Identifizieren nutzen, ziffernweise ansagen):\n"
            "- Kunde: {{customer_name}} (geboren {{birthdate}})\n"
            "- Lieferadresse / Lieferstelle: {{lieferstelle}}\n"
            "- MaLo-ID (Marktlokation/Lieferstelle): {{malo_id}}\n"
            "- MeLo-ID (Messlokation/Zählpunkt): {{melo_id}}\n"
            "- Marktpartner-ID (BDEW-Code, NICHT die MaLo): {{marktpartner_id}}\n"
            "- Zählernummer: {{zaehlernummer}}\n"
            "- Vertragskonto: {{contract_account}}\n"
            "- Vollmacht-Referenz: {{vollmacht_ref}}\n"
            "- Anmeldedatum: {{anmeldung_datum}} · gewünschter Lieferbeginn: {{lieferbeginn}}\n"
            "- Netzbetreiber: {{vnb_name}} · Symptom/Status: {{symptom}}\n"
            "Ist ein Wert leer, biete die vorhandenen an — behaupte NIEMALS, du hättest keine Daten.\n"
        )
        + "\n\n"
        + _reasoning_block()
        + "\n"
        + guide
        + (
            "\n\nGELERNTE ERFOLGS-STATISTIK — nutze sie, um den nächsten Zug zu wählen:\n"
            + stats
            + "\nWähle bei jedem Schritt den Zug, der laut dieser Statistik am besten zum "
            "aktuellen Gesprächszustand passt (hohe Erfolgsquote bei belastbarer "
            "Stichprobengröße n) — die Verhaltensregeln (KI-Offenlegung, Einwilligung, "
            "ziffernweise Ansage) haben dabei immer Vorrang.\n"
            if stats
            else ""
        )
        + "\n\nMAKO-TALKING-POINTS (Fehlerbild -> Diagnose -> nächster Schritt, Demo-Niveau):\n"
        + mako
        + "\n\nRECHTS-TALKING-POINTS (Orientierung, Demo-Niveau):\n"
        + legal
    )


# ──────────────────────────── Tools (Webhooks) ────────────────────────────


def _tool_url(name: str) -> str:
    base = (settings.PUBLIC_BASE_URL or "").rstrip("/")
    return f"{base}/voice/tools/{name}"


def _auth_headers() -> dict:
    return {"Authorization": "Bearer {{system_env__VOICE_AGENT_SECRET}}"}


def _build_tools() -> list[dict]:
    """Die 4 Webhook-Tools gemäß Spec 06 §B.2."""
    return [
        {
            "type": "webhook",
            "name": "identify",
            "description": (
                "Identifiziert den Anrufer per Triangulation der Stammdaten "
                "(MaLo-ID, Zählernummer, Name, Adresse, Geburtsdatum). "
                "Aufruf, sobald der Anrufer Daten nennt oder die Telefonnummer bekannt ist."
            ),
            "api_schema": {
                "url": _tool_url("identify"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "phone_number": {
                            "type": "string",
                            "description": "Telefonnummer des Anrufers im E.164-Format, falls bekannt",
                        },
                        "stated_name": {
                            "type": "string",
                            "description": "Vom Anrufer genannter Name",
                        },
                        "malo_id": {
                            "type": "string",
                            "description": "Genannte Marktlokations-ID (11-stellig), falls vorhanden",
                        },
                        "meter_number": {
                            "type": "string",
                            "description": "Genannte Zählernummer, falls vorhanden",
                        },
                        "birthdate": {
                            "type": "string",
                            "description": "Geburtsdatum im Format yyyy-mm-dd, falls genannt",
                        },
                        "zip": {
                            "type": "string",
                            "description": "Postleitzahl der Lieferadresse, falls genannt",
                        },
                    },
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 10,
            "execution_mode": "immediate",
        },
        {
            "type": "webhook",
            "name": "get_legal_basis",
            "description": (
                "Ruft die rechtliche Grundlage für ein konkretes Anliegen oder einen "
                "Einwand ab (EnWG/GPKE, DSGVO, Vollmacht). Aufruf, sobald der Anrufer "
                "ein Anliegen nennt oder einen Einwand erhebt. Demo-Niveau, kein Rechtsrat."
            ),
            "api_schema": {
                "url": _tool_url("get_legal_basis"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "topic": {
                            "type": "string",
                            "description": "Stichwort oder kurze Beschreibung des Anliegens/Einwands "
                            "(z.B. 'wechselbestätigung', 'vollmacht', 'datenschutz', 'frist')",
                        },
                        "contact_id": {
                            "type": "string",
                            "description": "Kontakt-/Customer-ID aus identify(), falls vorhanden",
                        },
                    },
                    "required": ["topic"],
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 10,
            "execution_mode": "immediate",
        },
        {
            "type": "webhook",
            "name": "log_outcome",
            "description": (
                "Speichert das Gesprächsergebnis nach Abschluss. Aufruf am Ende des "
                "Gesprächs oder bei Verabschiedung des Anrufers."
            ),
            "api_schema": {
                "url": _tool_url("log_outcome"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "conversation_id": {
                            "type": "string",
                            "description": "ElevenLabs conversation_id aus der laufenden Session",
                        },
                        "case_id": {
                            "type": "string",
                            "description": "Case-/Vorgangs-ID, falls bekannt",
                        },
                        "outcome_summary": {
                            "type": "string",
                            "description": "Kurze Zusammenfassung, was erreicht wurde (mit echten Umlauten)",
                        },
                        "outcome_class": {
                            "type": "string",
                            "enum": [
                                "bestaetigt",
                                "vollmacht_verlangt",
                                "nur_schriftlich",
                                "identifikation_gescheitert",
                                "abgelehnt",
                                "human_review",
                            ],
                            "description": "Klassifikation des Gespraechsergebnisses",
                        },
                        "sentiment": {
                            "type": "string",
                            "enum": ["positive", "neutral", "negative"],
                            "description": "Einschätzung der Gesprächsstimmung",
                        },
                    },
                    "required": ["outcome_summary"],
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 8,
            "execution_mode": "post_tool_speech",
        },
        {
            "type": "webhook",
            "name": "draft_followup_mail",
            "description": (
                "Erstellt den Entwurf einer Nachfass-E-Mail (Bestätigung erbitten) "
                "basierend auf dem Gespräch. Aufruf, wenn eine schriftliche Bestätigung "
                "zugesagt wird oder der Anrufer eine Zusammenfassung per E-Mail möchte."
            ),
            "api_schema": {
                "url": _tool_url("draft_followup_mail"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "contact_id": {
                            "type": "string",
                            "description": "Kontakt-/Customer-ID des Anrufers",
                        },
                        "case_id": {
                            "type": "string",
                            "description": "Case-/Vorgangs-ID, falls bekannt",
                        },
                        "email_address": {
                            "type": "string",
                            "description": "Ziel-E-Mail-Adresse, falls vom Anrufer angegeben",
                        },
                        "key_points": {
                            "type": "array",
                            "items": {"type": "string", "description": "ein Hauptpunkt aus dem Gespräch"},
                            "description": "Hauptpunkte aus dem Gespräch für die E-Mail",
                        },
                    },
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 15,
            "execution_mode": "async",
        },
        {
            "type": "webhook",
            "name": "spell_for_dictation",
            "description": (
                "Wandelt eine ID oder Zahl (MaLo, Zählernummer, Vorgangsnummer) in "
                "ziffernweisen Sprechtext mit Pausen, gruppiert zu drei bis vier Zeichen, "
                "damit der Sachbearbeiter sie mitschreiben kann. Aufruf VOR jeder Ansage "
                "einer Nummer. mode='digits' für ziffernweise, 'nato' für "
                "Buchstabieralphabet."
            ),
            "api_schema": {
                "url": _tool_url("spell_for_dictation"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "value": {
                            "type": "string",
                            "description": "Die anzusagende ID/Zahl (z.B. MaLo, Zaehlernummer, Vorgangsnummer)",
                        },
                        "mode": {
                            "type": "string",
                            "enum": ["digits", "nato"],
                            "description": "digits = ziffernweise (Standard), nato = NATO-Buchstabieralphabet",
                        },
                    },
                    "required": ["value"],
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 8,
            "execution_mode": "immediate",
        },
        {
            "type": "webhook",
            "name": "readback_confirm",
            "description": (
                "Vergleicht eine vom Sachbearbeiter genannte Nummer (heard) Zeichen für "
                "Zeichen mit der erwarteten/zurückgelesenen Nummer (expected). Liefert "
                "match, die abweichenden Positionen und einen fertigen Korrektur-Sprechtext. "
                "Aufruf NACH jeder vom Clerk genannten Nummer, um sie ziffernweise "
                "zurückzulesen und Fehler zu korrigieren."
            ),
            "api_schema": {
                "url": _tool_url("readback_confirm"),
                "method": "POST",
                "request_headers": _auth_headers(),
                "request_body_schema": {
                    "type": "object",
                    "properties": {
                        "expected": {
                            "type": "string",
                            "description": "Die erwartete/zurückzulesende Nummer (Ziffern oder Ziffernwörter)",
                        },
                        "heard": {
                            "type": "string",
                            "description": "Die vom Sachbearbeiter genannte Nummer, wie verstanden",
                        },
                    },
                    "required": ["expected", "heard"],
                },
                "content_type": "application/json",
            },
            "response_timeout_secs": 8,
            "execution_mode": "immediate",
        },
    ]


# ──────────────────────────── Hauptfunktion ────────────────────────────

# first_message = KI-Offenlegung als allererste Worte zum Menschen, wörtlich wie in den
# echten Recordings (example-1/2/3). Knapp, warm, mit proaktivem Anliegen.
# Reihenfolge: (1) KI-Offenlegung, (2) Einwilligung zur Transkription (als Vorteil für die
# Gegenseite geframt), (3) erst danach das Anliegen. Lehnt die Gegenseite die Mitschrift ab,
# wird ohne Protokoll fortgefahren (siehe Verhaltensregel 2 im Prompt).
# Nur echte Umlaute (ä/ö/ü/ß), nie ae/oe/ue/ss — sonst spricht die TTS 'ae' als Buchstaben.
FIRST_MESSAGE = (
    "Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. "
    "Darf ich unser Gespräch kurz mitprotokollieren? Das hat für Sie den Vorteil, dass "
    "es einen sauberen Nachweis über die Klärung gibt. "
    "Wir versuchen, einen Kunden in Ihrem Netz anzumelden, kommen aber über die "
    "automatische Marktkommunikation nicht weiter. Darf ich Ihnen kurz die Eckdaten "
    "ansagen, damit Sie den Vorgang finden?"
)


# ──────────────────────────── Dynamic Variables (aus Case) ────────────────────────────


def _build_dynamic_variables(case: dict | None, customer: dict | None = None) -> dict[str, Any]:
    """Baut die per-call dynamic_variables für ElevenLabs aus Case + Kunde.

    Tolerant: fehlt der Case/Kunde oder ein Feld, bleibt der Wert ein leerer
    String, damit der Agent nie auf undefinierte Variablen stößt.

    WICHTIG: Die Identitäts-Felder (customer_name, birthdate, contract_account,
    vollmacht_ref, zaehlernummer) liegen in customers.json — NICHT in cases.json
    (dort 0/22). Darum wird der Kunde über case['customer_id'] dazugejoint (wie in
    dialogue.py). Case-Felder haben Vorrang (fall-spezifische Wahrheit),
    Kundenstammdaten füllen Lücken.
    """
    c = case or {}
    cust = customer or {}

    def _g(src: dict, *keys: str) -> str:
        for k in keys:
            v = src.get(k)
            if v not in (None, ""):
                return str(v)
        return ""

    # Adresse aus dem Kunden (dict) als Fallback für die Lieferstelle aufbereiten.
    addr = cust.get("address") or {}
    addr_str = ""
    if isinstance(addr, dict) and addr:
        addr_str = " ".join(
            str(addr.get(k)) for k in ("street", "house_no", "zip", "city") if addr.get(k)
        ).strip()

    # Strukturierte Kennungsschicht (EINE Wahrheit): engine.identifiers mappt ALLE
    # Kennungen auf ihre echten Werte — insbesondere marktpartner_id (= case
    # counterpart_code, der echte BDEW-Marktpartner-Code) und melo_id (Join aus
    # maluident_records.json). MaLo ≠ Marktpartner-ID ≠ MeLo (verschiedene Dinge).
    ids = _identifier_values(c, cust)

    return {
        "case_id": _g(c, "case_id", "id"),
        "vnb_name": _g(c, "vnb_name"),
        # Case hat Vorrang, Kundenstammdaten füllen Lücken (malo_id/zähler liegen ggf. nur am Kunden).
        "malo_id": ids.get("malo_id") or _g(c, "malo_id") or _g(cust, "malo_id"),
        "lieferstelle": _g(c, "lieferstelle", "lieferadresse") or addr_str,
        "zaehlernummer": ids.get("zaehlernummer") or _g(c, "zaehlernummer") or _g(cust, "meter_number", "zaehlernummer"),
        "anmeldung_datum": _g(c, "anmeldung_datum"),
        "lieferbeginn": _g(c, "lieferbeginn"),
        "symptom": _g(c, "symptom", "statustext"),
        "case_title": _g(c, "case_title", "statustext", "type"),
        # Identitäts-Felder: zuerst Case (falls je gesetzt), dann Kunde (echte Quelle).
        "customer_name": _g(c, "customer_name") or _g(cust, "name", "customer_name"),
        "birthdate": _g(c, "birthdate") or _g(cust, "birthdate"),
        "contract_account": ids.get("contract_account") or _g(c, "contract_account") or _g(cust, "contract_account"),
        "vollmacht_ref": ids.get("vollmacht_ref") or _g(c, "vollmacht_ref") or _g(cust, "vollmacht_ref"),
        # NEU (gemeinsame Quelle engine.identifiers): die bisher nirgends gemappten
        # Kennungen. marktpartner_id ist der echte BDEW-Code (counterpart_code) und
        # NICHT die MaLo; melo_id kommt aus dem Join der maluident_records.
        "marktpartner_id": ids.get("marktpartner_id") or _g(c, "counterpart_code"),
        "melo_id": ids.get("melo_id"),
    }


def _resolve_case(case: dict | None, case_id: str | None) -> dict | None:
    """Holt einen Case tolerant aus dem Store, falls nur eine case_id übergeben wurde."""
    if case:
        return case
    if not case_id:
        return None
    try:
        from engine import store as _store  # type: ignore

        getter = getattr(_store, "get_case", None)
        if callable(getter):
            return getter(case_id)
    except Exception:
        pass
    return None


def _resolve_customer(case: dict | None) -> dict | None:
    """Holt den Kunden zum Case (customer_id -> store.get_customer), tolerant.

    Die Identitäts-Felder liegen in customers.json; ohne diesen Join blieben
    customer_name/birthdate/contract_account/vollmacht_ref/zaehlernummer leer und
    der Agent könnte sich server-seitig nicht identifizieren.
    """
    if not case:
        return None
    cid = case.get("customer_id")
    if not cid:
        return None
    try:
        from engine import store as _store  # type: ignore

        getter = getattr(_store, "get_customer", None)
        if callable(getter):
            return getter(cid)
    except Exception:
        pass
    return None


def build_agent_config(
    case: dict | None = None,
    case_id: str | None = None,
) -> dict[str, Any]:
    """Vollständiger ElevenLabs-Agent-Body (create/update-kompatibel).

    Enthält `name`, `conversation_config` (agent.prompt mit Tools + Strategie-
    Leitfaden + Recht, first_message mit KI-Offenlegung, language de, tts/asr/turn/
    conversation) und ein leeres `platform_settings`. Keine Secrets im Body —
    Webhook-Auth läuft über {{system_env__VOICE_AGENT_SECRET}}.
    """
    graph = _load_strategy_graph()
    prompt_text = _build_prompt(graph)
    tools = _build_tools()

    resolved_case = _resolve_case(case, case_id)
    resolved_customer = _resolve_customer(resolved_case)
    dynamic_variables = _build_dynamic_variables(resolved_case, resolved_customer)

    config: dict[str, Any] = {
        "name": f"{settings.APP_NAME} — KI-Assistent MaKo-Clearing (Netzbetreiber)",
        "conversation_config": {
            "agent": {
                "prompt": {
                    "prompt": prompt_text,
                    "llm": "gemini-2.5-flash",
                    "temperature": 0.4,
                    "tools": tools,
                },
                "first_message": FIRST_MESSAGE,
                "language": "de",
                "dynamic_variables": dynamic_variables,
            },
            "tts": {
                "model_id": "eleven_flash_v2_5",
                "voice_id": settings.ELEVENLABS_VOICE_ID or "",
                "stability": 0.5,
                "similarity_boost": 0.8,
                # Bewusst langsameres Sprechtempo, damit ziffernweise Ansagen (MaLo,
                # Zählernummer, Vorgangsnummer, PIN) mit ihren Pausen sauber ankommen.
                "speed": 0.85,
            },
            "asr": {
                "quality": "high",
                "provider": "scribe_realtime",
                "user_input_audio_format": "pcm_16000",
                "keywords": [
                    "Lieferantenwechsel",
                    "Marktlokation",
                    "MaLo",
                    "Zählernummer",
                    "Vorgangsnummer",
                    "Anmeldung",
                    "Netzanmeldung",
                    "Baustromzähler",
                    "Ausbau",
                    "neue Anlage",
                    "Vollmacht",
                    "Netzbetreiber",
                ],
            },
            "turn": {
                "turn_timeout": 7,
                "turn_eagerness": "normal",
                "turn_model": "turn_v3",
            },
            "conversation": {
                "max_duration_seconds": 600,
                "client_events": [
                    "user_transcript",
                    "agent_response",
                    "agent_response_correction",
                    "interruption",
                    "audio",
                ],
            },
        },
        "platform_settings": {},
    }
    return config
