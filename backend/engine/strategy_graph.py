"""VoltVoice — Modul C: Strategie-Graph-Engine (Pattern-Propagation).

Fixpoint-/Pattern-Propagation auf einen Echtzeit-Dialog-
Strategie-Graphen (Spec ``docs/extract/02_sadiq_propagation.md``).

Architektur-Prinzip (aus das Substrat gelernt): Trennung von **teurem Offline-Lernpfad**
(Beta-Posterior-Update der Kantengewichte, ``update_weights`` / ``batch_update``)
und **billigem Online-Entscheidungspfad** (``propagate`` — O(k), kein LLM, kein
DB-/Datei-I/O, keine Locks). Latenz-Ziel im Hot-Path < 20 ms.

``CallOutcome`` wird aus ``models.py`` importiert (geteilter Kontrakt, NICHT als
dataclass neu definiert). ``LiveSignal`` / ``MoveEdge`` / ``StateNode`` /
``StrategyGraph`` sind modul-eigene dataclasses (siehe Spec 02 §"Python-Klassenmodell").

Signal-Mapping (ARCHITECTURE §5):
  - hohe ``sachbearbeiter_kooperation``        → boostet ``bestaetigung_bitten``
  - ``einwand_typ == "vollmacht"``             → boostet ``vollmacht_referenzieren`` / ``norm_zitieren``
  - hohes ``eskalations_risiko``               → boostet ``eskalieren``
  - ``identifikations_konfidenz < 40``         → erzwingt ``eskalieren`` (Pfad → ESKALATION_MENSCH)
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass, field
from typing import Optional, Union

# ── Geteilter Kontrakt: CallOutcome aus models.py (NICHT neu definieren) ────────
# Import-Konvention wie im restlichen Backend (vgl. engine/store.py).
try:  # pragma: no cover - import-pfad-abhaengig
    from models import CallOutcome  # type: ignore
except ImportError:  # pragma: no cover
    try:
        from backend.models import CallOutcome  # type: ignore
    except ImportError:  # pragma: no cover
        from ..models import CallOutcome  # type: ignore


# ─── Datenmodell ───────────────────────────────────────────────────────────────

@dataclass
class LiveSignal:
    """Aktueller Zustand des Calls: erkannte Intents, Scores, Flags.

    Wird aus dem Call-Scoring (Modul D) abgeleitet (``signal_from_score``). Die
    Felder ``einwand_typ`` und die Score-Dim-Felder spiegeln ``CallScore`` aus
    ``models.py`` (0..100-Skala fuer die Score-Dims).
    """
    intent: str = ""                        # z.B. "vollmacht", "datenschutz", "buy_signal"
    sentiment_score: float = 0.5            # 0=negativ, 1=positiv
    talk_ratio: float = 0.5                 # Anteil Sprache der Gegenseite (0..1)
    time_in_call_s: float = 0.0

    # Score-Dim-Ableitungen (0..100), aus CallScore.dims gespiegelt:
    einwand_typ: str = "keiner"             # einer aus models.EINWAND_TYPEN
    sachbearbeiter_kooperation: int = 50    # 0..100
    eskalations_risiko: int = 0             # 0..100
    identifikations_konfidenz: int = 100    # 0..100

    extra: dict = field(default_factory=dict)

    def match(self, move_type: str) -> float:
        """Heuristischer Signal-Match: wie gut passt ``move_type`` zum Signal?

        Gibt einen Multiplikator >= 0.0 zurueck (1.0 = neutral, >1.0 = Boost,
        <1.0 = Daempfung). Offline kalibriert, im Hot-Path nur Lookups +
        Vergleiche — kein I/O, O(1). Realisiert das Signal-Mapping aus
        ARCHITECTURE §5.
        """
        # (1) Identifikation gescheitert → harte Eskalations-Praeferenz.
        #     identifikations_konfidenz < 40 erzwingt den Eskalationszug; alle
        #     anderen Zuege werden stark gedaempft, sodass propagate die
        #     ESKALATION_MENSCH-Kante waehlt (sofern vorhanden).
        if self.identifikations_konfidenz < 40:
            if move_type == "eskalieren":
                return 5.0
            return 0.01

        # (2) Vollmacht-Einwand → Vollmacht referenzieren / Norm zitieren boosten.
        if self.einwand_typ == "vollmacht":
            if move_type in ("vollmacht_referenzieren", "norm_zitieren"):
                return 1.6

        # (3) Hohes Eskalations-Risiko → eskalieren boosten (monoton steigend).
        if move_type == "eskalieren" and self.eskalations_risiko >= 70:
            # 0.70 → ~1.3, 1.00 → ~2.0
            return 1.0 + (self.eskalations_risiko / 100.0)

        # (4) Hohe Sachbearbeiter-Kooperation → Bestaetigung erbitten boosten.
        if move_type == "bestaetigung_bitten" and self.sachbearbeiter_kooperation >= 60:
            return 1.0 + (self.sachbearbeiter_kooperation / 100.0) * 0.6

        # (5) Generischer Einwands-/Sentiment-Bezug.
        if move_type == "einwand_entkraeften" and self.einwand_typ not in ("keiner", ""):
            return 1.2

        return 1.0  # neutral


@dataclass
class MoveEdge:
    """Kante im Strategie-Graphen: Gesprächszug von ``from_state`` nach ``to_state``.

    ``alpha``/``beta`` sind der Beta-Prior; ``weight`` ist der Bayes-Posterior-
    Erwartungswert E[p(Erfolg)]. Gewichte werden OFFLINE aktualisiert
    (``update_weights``), im Hot-Path nur gelesen.
    """
    edge_id: str
    from_state: str
    to_state: str
    move_type: str                          # fachlicher Name: "norm_zitieren", ...
    alpha: float = 2.0                      # Beta-Prior: initiale Erfolge
    beta: float = 2.0                       # Beta-Prior: initiale Misserfolge

    # Optionale Guards: wann ist dieser Zug erlaubt?
    min_time_s: float = 0.0                 # nicht vor X Sekunden Call-Dauer
    required_intent: str = ""               # leer = immer erlaubt
    max_uses_per_call: int = 99

    @property
    def weight(self) -> float:
        """Bayesianischer Erwartungswert P(Erfolg | Kante). Read-only, thread-safe."""
        denom = self.alpha + self.beta
        if denom <= 0.0:
            return 0.0
        return self.alpha / denom

    def gate_ok(self, signal: LiveSignal, uses: int = 0) -> bool:
        """True wenn die Kante im aktuellen Signal-Kontext erlaubt ist. O(1), kein I/O."""
        if signal.time_in_call_s < self.min_time_s:
            return False
        if self.required_intent:
            # required_intent matcht gegen intent ODER einwand_typ (Spec §5:
            # required_intent "vollmacht" greift, wenn der Einwand vollmacht ist).
            if not (
                signal.intent.startswith(self.required_intent)
                or signal.einwand_typ.startswith(self.required_intent)
            ):
                return False
        if uses >= self.max_uses_per_call:
            return False
        return True


@dataclass
class StateNode:
    """Knoten im Strategie-Graphen: ein Gesprächszustand."""
    state_id: str
    label: str = ""
    type: str = "intent"                    # intent/action/gate/terminal (Viz-Kontrakt)
    lifecycle: str = "alive"
    outgoing_edges: list[MoveEdge] = field(default_factory=list)
    default_edge: Optional[MoveEdge] = None  # Fallback wenn alle Gates scheitern

    def best_move(
        self, signal: LiveSignal, uses: Optional[dict[str, int]] = None
    ) -> Optional[MoveEdge]:
        """Waehlt die Kante mit maximalem erwartetem Wert. O(|outgoing_edges|), kein I/O.

        Greedy/Expected-Value: ``score = edge.weight * signal.match(move_type)``.
        Faellt auf ``default_edge`` zurueck, wenn keine Kante das Gate passiert.
        """
        uses = uses or {}
        best: Optional[MoveEdge] = None
        best_score = -1.0
        for edge in self.outgoing_edges:                    # k ≤ ~10
            if not edge.gate_ok(signal, uses.get(edge.move_type, 0)):
                continue
            score = edge.weight * signal.match(edge.move_type)
            if score > best_score:
                best_score = score
                best = edge
        return best or self.default_edge


@dataclass
class StrategyGraph:
    """Der vollständige Dialog-Strategie-Graph. Wird im RAM gehalten (kein I/O im Hot-Path)."""
    states: dict[str, StateNode] = field(default_factory=dict)
    edges: dict[str, MoveEdge] = field(default_factory=dict)   # edge_id → MoveEdge

    def get_state(self, state_id: str) -> Optional[StateNode]:
        return self.states.get(state_id)


# ─── Hot-Path-API ──────────────────────────────────────────────────────────────

def propagate(
    graph: StrategyGraph,
    state_id: str,
    signal: LiveSignal,
    uses: Optional[dict[str, int]] = None,
) -> Optional[MoveEdge]:
    """HAUPT-API: nächster bester Zug für den aktuellen Gesprächszustand.

    Deterministisch, O(k) mit k = Ausgangskanten des Zustands. Kein LLM-Call,
    kein DB-/Datei-Roundtrip, kein Lock. Latenz typisch < 1 ms.

    Gibt ``None`` zurueck, wenn der Zustand unbekannt ist oder keine Kante
    (auch keine ``default_edge``) verfuegbar ist.
    """
    node = graph.get_state(state_id)
    if node is None:
        return None
    return node.best_move(signal, uses)


# ─── Offline-Update-API ────────────────────────────────────────────────────────

def update_weights(
    graph: StrategyGraph, outcome: CallOutcome, decay: float = 0.99
) -> None:
    """Bayesianisches Gewichtsupdate nach einem abgeschlossenen Call.

    Analog zu das Substrat ``run_lifecycle_fixpoint`` als Batch-Job. NICHT im Hot-Path
    aufrufen — als Offline-Job (z.B. alle 15 min, vgl. Modul I weight_trainer).

    ``decay`` (Standard 0.99) sorgt fuer Nicht-Stationaritaet: effektive
    Fensterbreite ~100 Calls. Erfolgs-Kanten (``outcome.success_edges``)
    erhoehen alpha, Verlust-Kanten (``outcome.failure_edges``) erhoehen beta.
    """
    for edge_id in (outcome.success_edges or []):
        edge = graph.edges.get(edge_id)
        if edge is not None:
            edge.alpha = decay * edge.alpha + 1.0
            edge.beta = decay * edge.beta
    for edge_id in (outcome.failure_edges or []):
        edge = graph.edges.get(edge_id)
        if edge is not None:
            edge.alpha = decay * edge.alpha
            edge.beta = decay * edge.beta + 1.0


def batch_update(
    graph: StrategyGraph, outcomes: list[CallOutcome], decay: float = 0.99
) -> dict:
    """Batch-Update über viele Calls. Analog zu das Substrat ``eg_lifecycle_fixpoint``-Job.

    Läuft als Scheduler-/Offline-Job, nicht inline im Hot-Path. Gibt ein
    Summary-Dict zurueck (analog zu das Substrat convergence-Summary).
    """
    processed = 0
    for outcome in outcomes:
        update_weights(graph, outcome, decay=decay)
        processed += 1
    return {
        "ok": True,
        "calls_processed": processed,
        "edges_total": len(graph.edges),
        "states_total": len(graph.states),
    }


# ─── (De-)Serialisierung: strategy_graph.json (ARCHITECTURE §5/§6 Viz-Kontrakt) ──

def _node_from_dict(d: dict) -> StateNode:
    return StateNode(
        state_id=str(d["id"]),
        label=str(d.get("label", d["id"])),
        type=str(d.get("type", "intent")),
        lifecycle=str(d.get("lifecycle", "alive")),
    )


def _edge_from_dict(d: dict) -> MoveEdge:
    return MoveEdge(
        edge_id=str(d["id"]),
        from_state=str(d["source"]),
        to_state=str(d["target"]),
        move_type=str(d.get("move_type", "")),
        alpha=float(d.get("alpha", 2.0)),
        beta=float(d.get("beta", 2.0)),
        min_time_s=float(d.get("min_time_s", 0.0)),
        required_intent=str(d.get("required_intent", "")),
        max_uses_per_call=int(d.get("max_uses_per_call", 99)),
    )


def load_graph_from_json(source: Union[str, dict]) -> StrategyGraph:
    """Lädt einen StrategyGraph aus dem ``strategy_graph.json``-Schema.

    ``source`` ist entweder ein Dateipfad (str) oder ein bereits geladenes dict
    mit ``{"nodes": [...], "edges": [...]}``. Verdrahtet ausgehende Kanten je
    Knoten und setzt je Knoten eine ``default_edge`` (Kante mit hoechstem
    Beta-Posterior als deterministischer Fallback).
    """
    if isinstance(source, str):
        with open(source, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    else:
        data = source

    graph = StrategyGraph()

    for nd in data.get("nodes", []):
        node = _node_from_dict(nd)
        graph.states[node.state_id] = node

    for ed in data.get("edges", []):
        edge = _edge_from_dict(ed)
        graph.edges[edge.edge_id] = edge
        src = graph.states.get(edge.from_state)
        if src is None:
            # Knoten, der nur als Kanten-Quelle auftaucht, defensiv anlegen.
            src = StateNode(state_id=edge.from_state, label=edge.from_state)
            graph.states[edge.from_state] = src
        src.outgoing_edges.append(edge)
        # Ziel-Knoten ebenfalls defensiv sicherstellen.
        if edge.to_state not in graph.states:
            graph.states[edge.to_state] = StateNode(
                state_id=edge.to_state, label=edge.to_state
            )

    # Default-Edge je State: Kante mit hoechstem Beta-Posterior (greedy-Fallback).
    for node in graph.states.values():
        if node.outgoing_edges:
            node.default_edge = max(node.outgoing_edges, key=lambda e: e.weight)

    return graph


def dump_graph(graph: StrategyGraph) -> dict:
    """Serialisiert den Graphen zurück ins ``strategy_graph.json``-Schema (§5/§6).

    Inverse zu ``load_graph_from_json``. Schreibt KEINE Datei (kein I/O) — gibt
    nur das dict zurueck; das Persistieren ist Aufgabe des Aufrufers
    (z.B. Modul I weight_trainer).
    """
    nodes = [
        {
            "id": n.state_id,
            "label": n.label,
            "type": n.type,
            "lifecycle": n.lifecycle,
        }
        for n in graph.states.values()
    ]
    edges = [
        {
            "id": e.edge_id,
            "source": e.from_state,
            "target": e.to_state,
            "type": "move",
            "move_type": e.move_type,
            "alpha": e.alpha,
            "beta": e.beta,
            "min_time_s": e.min_time_s,
            "required_intent": e.required_intent,
            "max_uses_per_call": e.max_uses_per_call,
        }
        for e in graph.edges.values()
    ]
    return {"nodes": nodes, "edges": edges}


# ─── Statistik-Prompt-Block (EINE Quelle für Live + a2a) ────────────────────────

# Klartext-Bezeichnungen der fachlichen Zugtypen (move_type) — damit der
# Statistik-Block lesbar ist (Fach bleibt, aber mit erklärendem Klartext).
_MOVE_LABELS: dict[str, str] = {
    "taste_druecken": "IVR-Taste drücken",
    "begruessen": "begrüßen",
    "ki_offenlegen": "KI-Offenlegung aussprechen",
    "einwilligung_erfragen": "Einwilligung zur Protokollierung erbitten",
    "anliegen_schildern": "Anliegen schildern",
    "daten_anbieten": "Stammdaten proaktiv anbieten",
    "identifizieren": "identifizieren (Daten nennen)",
    "ziffernweise_ansagen": "Nummer ziffernweise ansagen",
    "readback_bestaetigen": "Nummer zurücklesen lassen",
    "bestaetigung_bitten": "um Bestätigung bitten",
    "vollmacht_referenzieren": "Vollmacht referenzieren",
    "norm_zitieren": "Rechtsnorm zitieren",
    "einwand_entkraeften": "Einwand entkräften",
    "eskalieren": "an Menschen eskalieren",
    "mail_zusagen": "schriftliche Nachfass-Mail zusagen",
    "geduldig_warten": "geduldig abwarten",
}


def _move_label(move_type: str) -> str:
    """Klartext-Label für einen move_type (Fach bleibt, lesbar gemacht)."""
    mt = (move_type or "").strip()
    return _MOVE_LABELS.get(mt, mt or "(unbenannter Zug)")


def _stats_rows_from_dict(data: dict) -> tuple[dict[str, list[dict]], list[dict]]:
    """Aggregiert die gelernten Erfolgsquoten je Zustand aus dem rohen Graph-dict.

    Arbeitet direkt auf dem ``{nodes, edges}``-Store-Schema (alpha/beta sind die
    gelernten Beta-Posterior-Zähler). Pro Kante: erfolgsquote = alpha/(alpha+beta),
    Stichprobengröße n = (alpha-2)+(beta-2) = alpha+beta-4 (die 2/2-Priors sind
    keine echten Beobachtungen; n wird auf >= 0 geklemmt). Gibt
    ``(rows_by_state, all_rows)`` zurück, je Zeile bereits sortiert
    (höchste Erfolgsquote zuerst).
    """
    nodes = {n.get("id"): n for n in data.get("nodes", []) if n.get("id")}
    by_state: dict[str, list[dict]] = {}
    all_rows: list[dict] = []

    for e in data.get("edges", []):
        src = e.get("source", "")
        if not src:
            continue
        alpha = float(e.get("alpha", 2.0))
        beta = float(e.get("beta", 2.0))
        denom = alpha + beta
        rate = (alpha / denom) if denom > 0 else 0.0
        n = max(0, int(round(alpha + beta - 4.0)))  # Prior 2/2 herausrechnen
        src_label = nodes.get(src, {}).get("label", src)
        tgt = e.get("target", "")
        tgt_label = nodes.get(tgt, {}).get("label", tgt)
        row = {
            "state": src,
            "state_label": src_label,
            "move_type": e.get("move_type", ""),
            "move_label": _move_label(e.get("move_type", "")),
            "target_label": tgt_label,
            "rate": rate,
            "n": n,
        }
        by_state.setdefault(src, []).append(row)
        all_rows.append(row)

    # Pro Zustand: bester Zug (höchste Erfolgsquote) zuerst, dann nach n.
    for rows in by_state.values():
        rows.sort(key=lambda r: (r["rate"], r["n"]), reverse=True)
    return by_state, all_rows


def stats_prompt_block(source: Union[StrategyGraph, dict, None]) -> str:
    """Erzeugt EINEN kompakten, lesbaren Statistik-Prompt-Block aus dem ECHTEN
    Strategie-Graphen — die einzige Quelle für Live-Agent UND a2a-Persona.

    Je Gesprächs-Zustand werden die verfügbaren Züge mit ihrer GELERNTEN
    Erfolgsquote (``alpha/(alpha+beta)`` als %), der Stichprobengröße n und dem
    Zielzustand aufgelistet — sortiert, bester Zug zuerst. Abschließend eine kurze
    „Was wirkt am besten"-Zusammenfassung (die Top-Züge über alle Zustände, nach
    Erfolgsquote × Stichprobengröße gewichtet, damit gut belegte Züge zählen).

    ``source`` darf ein ``StrategyGraph`` oder das rohe ``{nodes, edges}``-dict
    (Store-Schema) sein — beide Aufrufer (agent_config live, dialogue a2a) können
    direkt ihren Graphen übergeben. Nie ein Crash: fehlt der Graph oder hat er keine
    Kanten, kommt ein klarer Hinweis-Text zurück (statt einer Lüge über Quoten).
    """
    if isinstance(source, StrategyGraph):
        data = dump_graph(source)
    elif isinstance(source, dict):
        data = source
    else:
        data = {"nodes": [], "edges": []}

    by_state, all_rows = _stats_rows_from_dict(data)

    header = (
        "GELERNTE ERFOLGS-STATISTIK (aus dem echten Strategie-Graphen, je Zug die "
        "gelernte Erfolgsquote und Stichprobengröße n):"
    )
    if not all_rows:
        return (
            header
            + "\n(Noch keine gelernten Erfolgsquoten verfügbar — wähle die Züge nach "
            "dem Gesprächs-Leitfaden.)"
        )

    # Zustände in Graph-Reihenfolge auflisten (nodes-Reihenfolge), Rest hinten.
    ordered_states: list[str] = []
    for n in data.get("nodes", []):
        sid = n.get("id")
        if sid in by_state and sid not in ordered_states:
            ordered_states.append(sid)
    for sid in by_state:
        if sid not in ordered_states:
            ordered_states.append(sid)

    lines: list[str] = [header]
    for sid in ordered_states:
        rows = by_state[sid]
        state_label = rows[0]["state_label"]
        lines.append(f"\nZustand „{state_label}\" — Züge (bester zuerst):")
        for r in rows:
            lines.append(
                f"  - {r['move_label']} → {r['target_label']}: "
                f"{r['rate'] * 100:.0f}% Erfolg (n={r['n']})"
            )

    # „Was wirkt am besten" — über alle Zustände, gewichtet mit n (Evidenz),
    # damit gut belegte Hochquoten-Züge oben stehen und nicht ein 100%-Zufall bei n=0.
    best = sorted(
        all_rows,
        key=lambda r: (r["rate"] * (r["n"] + 1), r["rate"]),
        reverse=True,
    )[:5]
    lines.append("\nWAS WIRKT AM BESTEN (am stärksten belegte, erfolgreichste Züge):")
    for r in best:
        lines.append(
            f"  - „{r['move_label']}\" (im Zustand „{r['state_label']}\"): "
            f"{r['rate'] * 100:.0f}% Erfolg, n={r['n']}"
        )

    return "\n".join(lines)


# ─── __main__-Demo: Graph laden + einen propagate-Schritt zeigen ────────────────

def _default_graph_path() -> str:
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(here, "..", "data", "strategy_graph.json")


def _demo() -> None:
    path = _default_graph_path()
    if not os.path.exists(path):
        print(f"[strategy_graph] Demo: keine Graph-Datei unter {path} — Abbruch.")
        return

    graph = load_graph_from_json(path)
    print(
        f"[strategy_graph] geladen: {len(graph.states)} States, "
        f"{len(graph.edges)} Edges"
    )

    # Szenario 1: kooperativer Sachbearbeiter im Bestaetigungs-Zustand.
    sig_koop = LiveSignal(
        sachbearbeiter_kooperation=85,
        eskalations_risiko=10,
        identifikations_konfidenz=95,
        einwand_typ="keiner",
    )
    move = propagate(graph, "BESTAETIGUNG_ERFRAGEN", sig_koop)
    if move:
        print(
            f"  [kooperativ] BESTAETIGUNG_ERFRAGEN → move='{move.move_type}' "
            f"→ {move.to_state} (w={move.weight:.3f}, "
            f"match={sig_koop.match(move.move_type):.2f})"
        )

    # Szenario 2: Vollmacht-Einwand in der Einwand-Behandlung.
    sig_vm = LiveSignal(
        einwand_typ="vollmacht",
        intent="vollmacht",
        sachbearbeiter_kooperation=40,
        eskalations_risiko=30,
        identifikations_konfidenz=80,
    )
    move = propagate(graph, "EINWAND_BEHANDLUNG", sig_vm)
    if move:
        print(
            f"  [vollmacht]  EINWAND_BEHANDLUNG → move='{move.move_type}' "
            f"→ {move.to_state} (w={move.weight:.3f})"
        )

    # Szenario 3: Identifikation gescheitert → erzwingt Eskalation.
    sig_fail = LiveSignal(
        identifikations_konfidenz=20,
        eskalations_risiko=80,
    )
    move = propagate(graph, "IDENT_VERIFIKATION", sig_fail)
    if move:
        print(
            f"  [ident<40]   IDENT_VERIFIKATION → move='{move.move_type}' "
            f"→ {move.to_state} (erzwungene Eskalation)"
        )

    # Offline-Update-Demo: ein Outcome durch batch_update.
    demo_outcome = CallOutcome(
        case_id="DEMO-1",
        won=True,
        outcome_class="bestaetigt",
        path=["begruessen", "bestaetigung_bitten", "mail_zusagen"],
        success_edges=["E01", "E10", "E11"],
        failure_edges=[],
    )
    before = graph.edges["E10"].weight
    summary = batch_update(graph, [demo_outcome])
    after = graph.edges["E10"].weight
    print(
        f"  [batch_update] {summary} | E10-weight {before:.3f} → {after:.3f}"
    )


if __name__ == "__main__":
    _demo()
