# VoltVoice — Architektur & Bau-Vertrag

> KI-Voice-Agent für Energielieferanten: telefonischer Fallback beim Lieferantenwechsel
> (Kunden-Identifikation / Kündigungsbestätigung / Netzanmeldung), wenn der elektronische
> Weg (MaLuIdent / GPKE) scheitert. Pitch-fähige Vollversion für Hackathon.

Dieses Dokument ist der **verbindliche Bau-Vertrag**. Jeder Bau-Agent:
1. liest `backend/models.py` (geteilte Datenkontrakte) + dieses Dokument + die genannte Extrakt-Spec,
2. schreibt **nur** die ihm zugewiesenen Dateien (disjunkt → keine Schreibkonflikte),
3. ändert **keine** Konvergenz-Datei (models.py, app.py, config.py, App.jsx, package.json, *.css).

---

## 1. Drei-Schichten-Architektur

```
Realtime-Voice (ElevenLabs Conversational AI)  ── formuliert nur den vom Graph gewählten Zug
        ▲ Tool-Webhooks (identify / get_legal_basis / log_outcome / draft_followup_mail)
        │
Strategie-Graph (Policy)  ── Zustand × Live-Signal → bester Zug, Offline-Beta-Update
        ▲ Live-Signal kommt aus Call-Scoring
        │
Fakten-Schicht
  ├─ Triangulation (deterministisch)  : Stammdaten → Kunden-/MaLo-Identität + Konfidenz A/B/C/REJECT
  ├─ Rechts-Entscheidungsgraph        : Fall-Fakten → Norm → Anspruch (ersetzt Fakten-RAG)
  └─ Call-Scoring: Transkript → 5 Dims + Einwand-Typ → Live-Signal + Risiko
```

Querschnitt: **Fall/Workflow** (Case) ist die Entry-Einheit. Pipeline exerziert Transkripte
durch Scoring → Strategie-Replay → Outcome → Store. Frontend zeigt alles in 4 Tabs.

**Rechtlicher Rahmen (eingebaut, nicht optional):** KI-Offenlegung in `first_message` (AI Act
Art. 50, ab 02.08.2026 Pflicht). Wichtigster Nachweis = Nachfass-Mail (Bestätigung), nicht Audio.
Autonomie-Stufe je Case (0 = alles Human-Review + Mail … 3 = autonom, keine Mail).

---

## 2. Geteilte Datenkontrakte

Alle in `backend/models.py` (pydantic v2). **Nicht neu definieren, importieren.**
Kernmodelle: `CustomerRecord`, `MaLuRecord`, `BDEWPartner`, `TriangulationInput`,
`TriangulationResult`, `LegalRule`, `LegalQueryResult`, `DimScore`, `CallScore`, `Turn`,
`CallTranscript`, `CallOutcome`, `FollowupMail`, `Case`. Enums: `CaseType`, `CaseStatus`,
`ConfidenceLevel`, `VollmachtForm`. Konstante: `SCORE_DIMS`.

Die **Strategie-Graph-Engine** (`engine/strategy_graph.py`) definiert eigene dataclasses
`StateNode`, `MoveEdge`, `StrategyGraph`, `LiveSignal` (siehe Spec 02) — aber `CallOutcome`
wird aus `models.py` importiert (NICHT als dataclass redefinieren).

---

## 3. Datendateien (von `pipeline/synth_data.py` erzeugt, in `backend/data/`)

| Datei | Inhalt |
|---|---|
| `bdew_partners.json` | Liste `BDEWPartner` (Lieferanten + Netzbetreiber, je ~8) |
| `maluident_records.json` | Liste `MaLuRecord` (Marktlokationen beim NB, ~40) |
| `customers.json` | Liste `CustomerRecord` (wechselwillige Kunden, ~25) |
| `cases.json` | Liste `Case` (Workflow-Einträge, ~15, versch. Typen/Status/Autonomiestufen) |
| `legal_rules.json` | Liste `LegalRule` (R01–R17 aus Spec 05) |
| `anchor_bank.json` | Anker je Score-Dim (siehe Spec 01, §c) |
| `strategy_graph.json` | `{nodes:[StrategyNode], edges:[StrategyEdge]}` (Viz-Kontrakt §6) + Beta-Gewichte |
| `transcripts/<scenario>.json` | 30 `CallTranscript`-Varianten (von `variant_generator.py`) |
| `outcomes.json` | Liste `CallOutcome` (von Pipeline-Lauf erzeugt) |
| `mail_templates.json` | Vorlagen für Nachfass-Mails |

Seed-Transkript für die 30 Varianten: `pipeline/seed_transcript.py` (synthetischer, repräsentativer
Lieferantenwechsel-Anruf). **Wird später durch das echte legale Transkript des Nutzers ersetzt.**

---

## 4. Backend-Module (Eigentümer-Dateien, disjunkt)

Lauf: `cd backend && uvicorn app:app --port 8400`. Importpfade relativ zu `backend/`.

| Modul | Datei(en) | Verantwortung | Spec |
|---|---|---|---|
| **A Triangulation** | `engine/triangulation.py` | `triangulate(inp: TriangulationInput, malu, customers) -> TriangulationResult`. Deterministisch, rapidfuzz (JaroWinkler/Levenshtein). Konfidenz-Logik A/B/C/REJECT exakt aus Spec 05 §b. | 05 |
| **B Rechtsgraph** | `engine/legal_graph.py` | `query_legal(topic, facts) -> LegalQueryResult`. Lädt `legal_rules.json`, traversiert Regeln (Fakten → Norm → Anspruch), liefert `talking_points` + `citations` für den Agenten. | 05 |
| **C Strategie-Graph** | `engine/strategy_graph.py` | `StateNode/MoveEdge/StrategyGraph/LiveSignal` dataclasses, `propagate(graph, state_id, signal) -> MoveEdge`, `update_weights`, `batch_update`, `load_graph(json)/dump_graph`. Hot-Path O(k), kein LLM. `CallOutcome` aus models importieren. | 02 |
| **D Call-Scoring** | `engine/scoring.py` | `score_transcript(transcript) -> CallScore` über `SCORE_DIMS` + `einwand_typ`. Anthropic SDK (`anthropic.Anthropic`), System-Prompt mit `cache_control={"type":"ephemeral"}` auf Anker-Block. Liefert auch `LiveSignal`-Ableitung `signal_from_score(score)`. KEIN claude-CLI/subprocess. | 01 |
| **E Mock-Gegenseite** | `engine/mock_counterpart.py` | `respond(scenario, history) -> str`: simulierter Sachbearbeiter (LLM, Anthropic SDK), Persona je Szenario (kooperativ/skeptisch/nur_schriftlich/vollmacht_verlangt/dsgvo_einwand/identifikation_scheitert/ablehnung). | — |
| **F Nachfass-Mail** | `engine/followup_mail.py` | `draft_followup(case, outcome) -> FollowupMail`. Template + optional LLM-Verfeinerung. Kind `bestaetigung_erbitten`. | 05 |
| **G Pipeline** | `pipeline/transcript_pipeline.py` | `run_case(transcript, case) -> {score, path, outcome, mail}`: Scoring → Strategie-Replay (Turn-für-Turn `propagate`) → Outcome-Klassifikation → Mail-Entwurf → persistiert. `run_all()` über alle Transkripte. | 01,02 |
| **H Synth-Daten + Varianten** | `pipeline/synth_data.py`, `pipeline/variant_generator.py`, `pipeline/seed_transcript.py` | `synth_data.py`: erzeugt ALLE data/*.json (bdew, malu, customers, cases, legal_rules, anchor_bank, strategy_graph, mail_templates). `variant_generator.py`: 30 Transkript-Varianten aus seed (Anthropic). `seed_transcript.py`: 1 repräsentativer Anruf. | 05 |
| **I Weight-Trainer** | `pipeline/weight_trainer.py` | `train(outcomes) -> StrategyGraph`: Offline-Batch `batch_update` der Beta-Gewichte aus `outcomes.json`, schreibt aktualisierten `strategy_graph.json` zurück. | 02 |
| **J Voice-Tools** | `routers/voice_tools.py` | ElevenLabs-Webhooks (kein /api-Prefix): `POST /voice/tools/identify`, `/get_legal_basis`, `/log_outcome`, `/draft_followup_mail`. Bearer-Auth via `VOICE_AGENT_SECRET`. Ruft Module A/B/F + Store. | 06 |
| **K ElevenLabs** | `routers/elevenlabs.py` | `GET /api/elevenlabs/signed-url`, `GET /api/elevenlabs/token`, `POST /api/elevenlabs/provision-agent` (create/update Agent inkl. Tools + first_message KI-Offenlegung + de). Liest `agent_config.py`. Platzhalter-Key aus settings, sauber degradieren wenn leer. | 06 |
| **K2 Agent-Config** | `routers/agent_config.py` | `build_agent_config()` → der vollständige ElevenLabs-Agent-Body (Prompt aus Strategie-Graph + Recht + Offenlegung, Tools, Voice de). | 06 |
| **L Cases/Store** | `routers/cases.py`, `engine/store.py` | `store.py`: JSON-Datei-Store (load/save cases, transcripts, outcomes; thread-safe genug für Demo). `cases.py`: `GET /api/cases`, `GET /api/cases/{id}`, `PATCH /api/cases/{id}` (edit Felder), `POST /api/cases/{id}/drop` (status=dropped), `POST /api/cases/{id}/autonomy`. | — |
| **M Pipeline-Router** | `routers/pipeline.py` | `POST /api/pipeline/run` (alle Transkripte durch Pipeline), `GET /api/pipeline/results`, `POST /api/pipeline/replay/{transcript_id}` (Turn-für-Turn mit Strategie-Pfad für Live-Demo), `GET /api/pipeline/stream/{transcript_id}` (SSE: emittiert pro Turn `{state_id, move_type, edge, score}` für Propagations-Viz). | 02 |
| **N Graph-Router** | `routers/graph.py` | `GET /api/graph/strategy` (strategy_graph.json im Viz-Kontrakt), `GET /api/graph/legal` (Rechtsgraph als nodes/edges), `GET /api/graph/propagation/{transcript_id}` (Knoten-/Kanten-Events des Replays). | 04 |

**Konvergenz-Dateien (von Mensch geschrieben, NICHT ändern):** `models.py`, `config.py`, `app.py`.
`app.py` inkludiert alle Router unter den o.g. exakten Modulnamen mit Symbol `router`.

---

## 5. Strategie-Graph: Zustände & Züge (Domäne Lieferantenwechsel)

Initialer Graph (von `synth_data.py` als `strategy_graph.json`, Beta-Prior alpha=2/beta=2):

Knoten (`type`: intent/action/gate/terminal):
`BEGRUESSUNG` → `KI_OFFENLEGUNG` → `ANLIEGEN_NENNEN` → `IDENT_VERIFIKATION` →
`RECHTSGRUNDLAGE` → `EINWAND_BEHANDLUNG` → `VOLLMACHT_NACHWEIS` → `BESTAETIGUNG_ERFRAGEN` →
`MAIL_ZUSAGE` → `ABSCHLUSS_ERFOLG` (terminal) ; Abzweige: `ESKALATION_MENSCH` (terminal),
`ABBRUCH` (terminal).

Züge (`move_type`, = Kanten): `begruessen`, `offenlegen`, `anliegen_schildern`,
`stammdaten_nennen`, `norm_zitieren`, `einwand_entkraeften`, `vollmacht_referenzieren`,
`bestaetigung_bitten`, `mail_zusagen`, `eskalieren`, `hoeflich_beenden`.

Signal-Mapping (`LiveSignal.match`): hohe `sachbearbeiter_kooperation` boostet `bestaetigung_bitten`;
`einwand_typ == "vollmacht"` boostet `vollmacht_referenzieren`/`norm_zitieren`; hohes
`eskalations_risiko` boostet `eskalieren`; `identifikations_konfidenz < 40` erzwingt `ESKALATION_MENSCH`.

---

## 6. Frontend (Vite + React 18, CC-Design)

Lauf: `cd frontend && npm install && npm run dev` (Port 5310, Proxy → 8400).
CSS aus CC liegt in `src/styles/` (styles.css, pages.css, themes.css, sw.css) — in `main.jsx`
importiert, `data-theme="cockpit"` auf `<html>`. Klassen: `btn`, `chip`, `wb-card`, `wb-board`,
`wb-col`, `sw-card`. API über `src/lib/api.js`.

**Konvergenz (Mensch):** `package.json`, `vite.config.js`, `index.html`, `src/main.jsx`,
`src/App.jsx` (Tab-Routing), `src/lib/api.js`. **NICHT ändern.**

Tabs (Bau-Agenten, je eigene Datei):
| Tab | Datei | Inhalt |
|---|---|---|
| **Fälle** | `src/tabs/FaelleTab.jsx` | Workboard: Liste der Cases, Felder sichtbar, Klick→Modal mit Edit (PATCH) + Drop + Autonomie-Stufe. Vorbild: CC WorkboardPage (Spec 03). Status-Spalten. |
| **Live-Call** | `src/tabs/LiveCallTab.jsx` | ElevenLabs `@elevenlabs/react` `useConversation` (signed-url von Backend). Live-Transkript, Live-Scoring-Anzeige, daneben eingebettete `StrategyGraphViz` die den aktiven Knoten highlightet. Fallback ohne Key: „Simulierter Anruf" der `/api/pipeline/replay` + SSE nutzt. |
| **Strategie-Graph** | `src/tabs/StrategyTab.jsx` + `src/viz/StrategyGraphViz.jsx` + `src/viz/PropagationEngine.js` | three.js Brainviz-Port (Spec 04): Graph rendern, `activeNodeId`-Prop highlightet Knoten, Propagation entlang Kanten. Replay-Steuerung (Transkript wählen → Schritt-für-Schritt). Beta-Gewichte als Kanten-Opacity. |
| **Quellen/Recht** | `src/tabs/SourcesTab.jsx` | BDEW/MaLuIdent-Datensätze (aus Backend), Rechtsgraph-Ansicht (R01–R17 mit Normen + Zitaten), Triangulations-Demo (Felder eingeben → Konfidenz). |

`StrategyGraphViz` Props: `{ graphData, activeNodeId, traversedEdge, onNodeClick }` (Spec 04 §d).

---

## 7. Bau-Regeln (alle Agenten)

- **Modell:** Code-schreibende Agenten = Opus. Reine Datengen/Boilerplate kann Sonnet sein.
- **Keine Konvergenz-Datei ändern.** Bei nötiger Vertragsänderung: in der Rückgabe melden, nicht selbst ändern.
- **Lauffähig abliefern:** Imports korrekt, keine Platzhalter-`pass`-Funktionen in Kernlogik.
- **Platzhalter-Keys:** Wenn `ANTHROPIC_API_KEY`/`ELEVENLABS_API_KEY` leer → sauber degradieren
  (deterministischer Fallback / klare 503-Antwort), NIE crashen. Die Demo muss ohne Keys laufen
  (synthetische Daten + Replay), und mit Keys live werden.
- **Konfidenz/Recht:** Rechtsaussagen sind Demo-Niveau, kein Rechtsrat — so kennzeichnen.
- **Deutsch** in UI-Texten und Agenten-Prompts.

---

## 8. REALIGNMENT v2 — echter Nomos-Task (2026-06-20)

Quelle: `_reference/nomos-voice-agent/` (README, CHEATSHEET, fixtures.json, 4 Recordings).
**Der reale Wettbewerbs-Task:** ausgehende **Clearing-Calls beim Netzbetreiber (VNB)** im Auftrag
von **Nomos (Lieferant)**, wenn eine **Netzanmeldung** klemmt. Leichtes Identitäts-Gate (KEIN
Passwort/Vollmacht); Agent bietet Adresse + MaLo + Anmeldedatum + Lieferbeginn proaktiv an.
Erfolg = **Diagnose + nächster Schritt**, nicht Ticket. Ziffern werden **ziffernweise** angesagt
und **zurückgelesen** ("the whole game"). IVR-Menü zuerst (Taste drücken). Erste Worte = KI-Offenlegung.

**Drei Fall-Typen (fixtures.json CASE-A/B/C, Recordings 1–4):**
- A: Netzanmeldung bounct ("Marktlokation nimmt nicht teil") → echte Ursache (z.B. Baustromzähler ausgebaut → neue Anlage → zurück zum Kunden).
- B: Anmeldung still / Frist verstrichen → in Bearbeitung + Vorgangsnummer.
- C/4: falsche/keine MaLo → Zählernummer disambiguiert → korrekte MaLo, zurückgelesen. (Bsp.4: ergebnisoffen, Eskalation, Vorgangsnummer-Handover.)

**Beibehalten (beide Produktlinien):** Vollmacht/Altlieferanten-`legal_graph.py` BLEIBT. Neu DANEBEN
das MaKo-Prozesswissen. Strategie-States werden ERWEITERT (nicht ersetzt). Close-the-loop voll.
Neue Kontrakt-Felder schon in `models.py`: `CallOutcome.{diagnosis,next_step,plain_note,next_action,
vorgangsnummer,corrected_malo,extracted}`, `NEXT_ACTIONS`, erweiterte `OUTCOME_CLASSES`,
`Case.{case_title,vnb_name,malo_id,lieferstelle,zaehlernummer,anmeldung_datum,lieferbeginn,statustext,symptom,goal}`, `MaKoResult`.

### Realign-Module (disjunkte Eigentümer)

| Modul | Datei(en) | Aufgabe |
|---|---|---|
| **DATA** (Barriere) | `pipeline/synth_data.py`, `pipeline/seed_transcript.py`, `pipeline/variant_generator.py` | Nomos-`fixtures.json` (CASE-A/B/C) als Cases mit neuen Feldern einlesen UND die bestehenden 15 Cases behalten. `strategy_graph.json` ERWEITERN um States `IVR_MENU`,`WARTESCHLEIFE`,`NUMMER_RUECKLESEN` + Moves `taste_druecken`,`geduld_warten`,`fakten_anbieten`,`ziffern_ruecklesen`,`diagnose_aufnehmen`,`vorgangsnummer_aufnehmen`,`naechsten_schritt_vereinbaren`,`eskalation_akzeptieren` (alte States behalten). NEU `data/mako_rules.json` (Fehlerbild→Hypothesen→nächste Schritte) + CHEATSHEET-Glossar. Seed = example-4 (real, messy). 30 Varianten in Szenarien bounced/silent/wrong_malo/messy_hold/eskalation + einige Altlieferanten. AUSFÜHREN (regen). |
| **MAKO** | `engine/mako_graph.py` (neu) | `query_mako(symptom_or_case) -> MaKoResult`: lädt mako_rules.json, matcht Fehlerbild, liefert likely_diagnosis + diagnosis_hypotheses + next_steps + talking_points + glossary. `mako_as_graph()` für Viz. `glossary()`. |
| **REACTIVE** | `routers/voice_tools.py`, `routers/agent_config.py` | voice_tools: NEU `POST /voice/tools/spell_for_dictation` (value,mode=digits|nato → ziffernweiser String mit Pausen) + `POST /voice/tools/readback_confirm`. agent_config: Behavioral-Rules = KI-Offenlegung als ERSTE Worte, ziffernweise ansagen + zurücklesen, Geduld bei Warteschleife/Totzeit, nicht über Clerk reden, IVR-Keypad (DTMF) drücken, warmer menschlicher Ton (Helga-tauglich). `dynamic_variables` aus Case (malo/adresse/datum). spell-Tool + mako-talking-points einweben. |
| **CLOSELOOP** | `engine/outcome_extractor.py` (neu), `engine/email_agent.py` (neu), `pipeline/transcript_pipeline.py` (edit) | outcome_extractor: aus Transkript+Case → diagnosis/next_step/plain_note(Back-Office-Notiz)/next_action(NEXT_ACTIONS)/vorgangsnummer/corrected_malo/extracted (LLM mit Key, sonst Heuristik). email_agent: `trigger_email(case,outcome)` Stub (loggt Aktion, gibt Draft). pipeline: outcome_extractor einhängen, next_action ausführen (write_malo→Case.malo_id, email_customer→email_agent, log_and_wait→Vorgangsnummer), persistieren. |
| **ROUTERS** | `routers/graph.py` (edit), `routers/cases.py` (edit) | graph.py: NEU `GET /api/mako/glossary`, `POST /api/mako/query`, `GET /api/graph/mako`. cases.py: Projektion+Detail um diagnosis/next_step/plain_note/next_action/vorgangsnummer + Case-Clearing-Felder (symptom/goal/statustext/vnb_name) erweitern. |
| **FE-Fälle** | `frontend/src/tabs/FaelleTab.jsx` (edit) | Karte/Detail: symptom/goal/statustext zeigen; Outcome-Block diagnosis/next_step/plain_note/next_action/vorgangsnummer prominent. |
| **FE-Live** | `frontend/src/tabs/LiveCallTab.jsx` (edit) | IVR-/Warteschleife-/Ziffern-Rücklese-Hinweise in der Replay-Ansicht; Outcome-Karte mit Diagnose+nächstem Schritt am Ende. |
| **FE-Quellen** | `frontend/src/tabs/SourcesTab.jsx` (edit) | NEU MaKo-Glossar + Fehlerbild→nächster-Schritt-Ansicht (api/mako) + Fixtures CASE-A/B/C anzeigen. Bestehende BDEW/MaLu/Recht behalten. |

Reihenfolge im Workflow: DATA (Barriere) → MAKO/REACTIVE/CLOSELOOP/ROUTERS (parallel) → Frontend (parallel). Danach Verifikation (Mensch): Pipeline neu laufen, Smoke, Screenshots.
