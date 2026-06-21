"""VoltVoice — Modul CORPUS: Muster-Mining aus Gespraechstranskripten (B39-B43).

Pipeline: Transkripte -> Muster-Extraktion (LLM, parallel) -> leichte deterministische
Embeddings -> Cosine-Greedy-Clustering -> Graph-Wachstums-Vorschlaege (Staging).

Skaliert auf die echten ~100 Calls. Faellt NIE hart aus: ohne LLM greift eine
regelbasierte Extraktion aus den Turns; fehlende Daten -> leere Ergebnisse.

Ausgaben (data/):
  * patterns.json         — flache Liste extrahierter Muster-Items je Transkript
  * clusters.json         — geclusterte Muster (Einwand-/Situations-/Move-Cluster)
  * pattern_staging.json  — Vorschlaege fuer neue States/Moves + Knackpunkt-Kanten
                            (Staging, KEIN Auto-Write in strategy_graph.json)

CLI:  python3 -m pipeline.pattern_mining
"""
from __future__ import annotations

import concurrent.futures
import hashlib
import math
import os
import re
from typing import Optional

# ──────────────────────────── Store (Datenzugriff) ────────────────────────────
# Importpfade relativ zu backend/ (uvicorn/CLI-Lauf) mit Fallback auf Paket-Pfad.
try:  # pragma: no cover - umgebungsabhaengig
    from engine import store as _store  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import store as _store  # type: ignore
    except Exception:
        _store = None  # type: ignore

# LLM-Adapter (Mimo 2.5 Pro via opencode). Optional, tolerant.
try:  # pragma: no cover
    from engine import llm_client as _llm  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import llm_client as _llm  # type: ignore
    except Exception:
        _llm = None  # type: ignore

# Settings (Threshold/Embedding-Dim konfigurierbar). Tolerant: fehlt das Modul,
# greifen die Defaults unten (kein harter Fail).
try:  # pragma: no cover
    from config import settings as _settings  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.config import settings as _settings  # type: ignore
    except Exception:
        _settings = None  # type: ignore


# ──────────────────────────── Mining-Tuning (granularitaet) ────────────────────────────
# Default-Schwelle 0.60 (nicht 0.55): auf der ~50-Item-Demo verschmolz 0.55 zu grob
# (4-5 Cluster, weil zwei Zentroide ~40 Items aufsaugten); 0.60 liefert ~13 nach
# Einwand/Situation getrennte Cluster mit gleichmaessiger Groessenverteilung
# (10/9/7/6/6/3/...). Per Env (PATTERN_CLUSTER_THRESHOLD) bzw. config.settings
# ueberschreibbar (hoeher = granularer).
_DEFAULT_CLUSTER_THRESHOLD = 0.60
_DEFAULT_EMBED_DIM = 256


def _cluster_threshold() -> float:
    """Aktive Clustering-Schwelle: settings > Env > Default. Hoeher = granularer."""
    val = getattr(_settings, "PATTERN_CLUSTER_THRESHOLD", None) if _settings else None
    if val is None:
        try:
            val = float(os.getenv("PATTERN_CLUSTER_THRESHOLD", _DEFAULT_CLUSTER_THRESHOLD))
        except Exception:
            val = _DEFAULT_CLUSTER_THRESHOLD
    try:
        return float(val)
    except Exception:
        return _DEFAULT_CLUSTER_THRESHOLD


def _embed_dim() -> int:
    """Aktive Embedding-Dimension: settings > Env > Default."""
    val = getattr(_settings, "PATTERN_EMBED_DIM", None) if _settings else None
    if val is None:
        try:
            val = int(os.getenv("PATTERN_EMBED_DIM", _DEFAULT_EMBED_DIM))
        except Exception:
            val = _DEFAULT_EMBED_DIM
    try:
        return max(64, int(val))
    except Exception:
        return _DEFAULT_EMBED_DIM


# Bekannte Einwand-Typen (Spiegel zu models.EINWAND_TYPEN) fuer die Heuristik.
_EINWAND_TYPEN = [
    "keiner", "vollmacht", "nur_schriftlich", "datenschutz",
    "identitaet_unklar", "zustaendigkeit", "grundsaetzliche_ablehnung",
]

# Schluesselwoerter -> Einwand-Typ (regelbasierter Fallback).
_EINWAND_KEYWORDS = {
    "vollmacht": ["vollmacht", "bevollmächtig", "berechtig"],
    "nur_schriftlich": ["schriftlich", "per post", "per mail", "schriftform", "e-mail"],
    "datenschutz": ["datenschutz", "dsgvo", "daten weiter", "auskunft"],
    "identitaet_unklar": ["wer sind sie", "identität", "ki", "roboter", "echt"],
    "zustaendigkeit": ["nicht zuständig", "falsche stelle", "andere abteilung", "kollege"],
    "grundsaetzliche_ablehnung": ["nein", "kein interesse", "lehne ab", "nicht machen"],
}

# Knackpunkt-Marker: counterpart-Turns, die auf einen kritischen Moment deuten.
_KNACKPUNKT_MARKERS = [
    "vollmacht", "schriftlich", "datenschutz", "nicht zuständig", "wer sind sie",
    "ki", "roboter", "nein", "kann ich nicht", "geht nicht", "darf ich nicht",
    "leider", "müssen sie", "brauche ich",
]


# ──────────────────────────── Muster-Extraktion ────────────────────────────


def _transcript_text(t: dict) -> str:
    """Rendert ein Transkript als rollen-praefixierten Klartext fuer den LLM."""
    lines = []
    for turn in (t.get("turns") or []):
        role = turn.get("role", "?")
        who = {"agent": "AGENT", "counterpart": "GEGENSEITE", "system": "SYSTEM"}.get(role, role.upper())
        txt = (turn.get("text") or "").strip()
        if txt:
            lines.append(f"{who}: {txt}")
    return "\n".join(lines)


_EXTRACT_SYS = (
    "Du analysierst Telefon-Transkripte eines KI-Agenten, der im Energie-Markt "
    "Lieferantenwechsel-Clearing-Calls bei Netzbetreibern/Altlieferanten fuehrt. "
    "Extrahiere das wichtigste WIEDERVERWENDBARE Verhandlungs-Muster aus dem Gespraech. "
    "Antworte AUSSCHLIESSLICH mit einem JSON-Objekt, keine Erklaerung."
)


def _extract_prompt(text: str, scenario: str) -> str:
    return (
        f"Szenario: {scenario or 'unbekannt'}\n\n"
        "Transkript:\n"
        f"{text}\n\n"
        "Liefere JSON mit genau diesen Feldern:\n"
        '{\n'
        '  "move": "<der entscheidende Zug des Agenten, kurz>",\n'
        '  "situation": "<die Gespraechssituation in einem Satz>",\n'
        '  "einwand_typ": "<einer aus: ' + ", ".join(_EINWAND_TYPEN) + '>",\n'
        '  "was_wirkte": "<was den Durchbruch brachte, kurz>",\n'
        '  "knackpunkt": "<der kritischste Moment, kurz>",\n'
        '  "snippet": "<woertliches Zitat (1-2 Saetze) des Knackpunkts>",\n'
        '  "outcome": "<bestaetigt|eskaliert|abgelehnt|offen|korrigiert>"\n'
        "}"
    )


def _heuristic_item(t: dict) -> dict:
    """Regelbasierte Extraktion aus Turns — ohne LLM. Nie crashen."""
    turns = t.get("turns") or []
    scenario = t.get("scenario") or ""
    meta = t.get("meta") or {}

    # Einwand-Typ ueber Schluesselwoerter der Gegenseite.
    cp_text = " ".join(
        (turn.get("text") or "").lower()
        for turn in turns if turn.get("role") == "counterpart"
    )
    einwand = "keiner"
    for typ, kws in _EINWAND_KEYWORDS.items():
        if any(kw in cp_text for kw in kws):
            einwand = typ
            break

    # Knackpunkt = erster counterpart-Turn mit einem Marker.
    knackpunkt = ""
    snippet = ""
    for turn in turns:
        if turn.get("role") != "counterpart":
            continue
        low = (turn.get("text") or "").lower()
        if any(m in low for m in _KNACKPUNKT_MARKERS):
            knackpunkt = (turn.get("text") or "").strip()
            snippet = knackpunkt
            break
    if not snippet:
        # sonst: letzte Agent-Aussage als Snippet.
        for turn in reversed(turns):
            if turn.get("role") == "agent" and (turn.get("text") or "").strip():
                snippet = (turn.get("text") or "").strip()
                break

    # Move = letzter gesetzter move_type des Agenten (der "Abschluss"-Zug).
    move = ""
    for turn in reversed(turns):
        if turn.get("role") == "agent" and turn.get("move_type"):
            move = turn.get("move_type")
            break

    outcome = meta.get("expected_outcome") or _infer_outcome(scenario, cp_text)

    return {
        "transcript_id": t.get("transcript_id"),
        "scenario": scenario,
        "move": move or "anliegen_schildern",
        "situation": f"Clearing-Call ({scenario or 'unbekannt'})",
        "einwand_typ": einwand,
        "was_wirkte": "Fakten anbieten + Rechtsgrundlage nennen" if einwand != "keiner" else "kooperativer Abschluss",
        "knackpunkt": knackpunkt or "kein klarer Knackpunkt",
        "snippet": snippet[:280],
        "outcome": outcome,
        "source": "heuristik",
    }


def _infer_outcome(scenario: str, cp_text: str) -> str:
    s = (scenario or "").lower()
    if "kooperativ" in s:
        return "bestaetigt"
    if "eskal" in s or "hold" in s:
        return "eskaliert"
    if "wrong" in s or "bounced" in s:
        return "korrigiert"
    if any(k in cp_text for k in ["nein", "kein interesse", "lehne ab"]):
        return "abgelehnt"
    return "offen"


def _norm_einwand(val) -> str:
    v = str(val or "").strip().lower().replace(" ", "_")
    return v if v in _EINWAND_TYPEN else "keiner"


def _llm_item(t: dict) -> Optional[dict]:
    """Ein Transkript via LLM extrahieren. None bei deaktiviertem LLM oder Fehler."""
    if _llm is None or not _llm.available():
        return None
    text = _transcript_text(t)
    if not text:
        return None
    obj = _llm.complete_json(_EXTRACT_SYS, _extract_prompt(text, t.get("scenario") or ""))
    if not isinstance(obj, dict):
        return None
    return {
        "transcript_id": t.get("transcript_id"),
        "scenario": t.get("scenario") or "",
        "move": str(obj.get("move") or "").strip() or "anliegen_schildern",
        "situation": str(obj.get("situation") or "").strip(),
        "einwand_typ": _norm_einwand(obj.get("einwand_typ")),
        "was_wirkte": str(obj.get("was_wirkte") or "").strip(),
        "knackpunkt": str(obj.get("knackpunkt") or "").strip(),
        "snippet": str(obj.get("snippet") or "").strip()[:280],
        "outcome": str(obj.get("outcome") or "").strip().lower() or "offen",
        "source": "llm",
    }


def extract_patterns(transcripts: list[dict]) -> list[dict]:
    """Extrahiert je Transkript ein Muster-Item. Parallelisiert die LLM-Aufrufe
    ueber ThreadPoolExecutor(max_workers=7) — llm_client verteilt round-robin auf
    die Go-Accounts. Ohne/auf fehlgeschlagenem LLM greift die Heuristik."""
    transcripts = [t for t in (transcripts or []) if isinstance(t, dict)]
    if not transcripts:
        return []

    use_llm = _llm is not None and _llm.available()
    items: list[dict] = []

    if use_llm:
        with concurrent.futures.ThreadPoolExecutor(max_workers=7) as ex:
            futures = {ex.submit(_safe_llm_item, t): t for t in transcripts}
            for fut in concurrent.futures.as_completed(futures):
                t = futures[fut]
                item = None
                try:
                    item = fut.result()
                except Exception:
                    item = None
                if item is None:
                    item = _heuristic_item(t)
                items.append(item)
    else:
        items = [_heuristic_item(t) for t in transcripts]

    # Stabile Sortierung nach transcript_id fuer reproduzierbare Ausgaben.
    items.sort(key=lambda it: str(it.get("transcript_id") or ""))
    return items


def _safe_llm_item(t: dict) -> Optional[dict]:
    try:
        return _llm_item(t)
    except Exception:
        return None


# ──────────────────────────── Embeddings (stdlib) ────────────────────────────


def _embed_text(text: str, dim: Optional[int] = None) -> list[float]:
    """Leichtes deterministisches Char-3gram-Hashing-Embedding (stdlib only).

    Jedes 3-Gramm wird per md5 auf einen Bucket gehasht und mit Vorzeichen
    addiert. Anschliessend L2-normalisiert. Keine schweren Deps, voll
    reproduzierbar — gut genug fuer Cosine-Clustering auf Demo-Skala.

    Der Bucket-Index nutzt 2 Hash-Bytes (16 Bit); fuer Dimensionen > 65536 wird
    ein drittes Byte dazugemischt, damit auch sehr grosse PATTERN_EMBED_DIM die
    volle Streuung sehen. Auf der Default-Dimension 256 erzeugt die 2-Byte-Variante
    die gleichmaessigste Cluster-Verteilung (gemessen) — daher Default.
    """
    if dim is None:
        dim = _embed_dim()
    vec = [0.0] * dim
    s = re.sub(r"\s+", " ", (text or "").lower()).strip()
    if not s:
        return vec
    padded = f"  {s}  "
    wide = dim > 65536
    for i in range(len(padded) - 2):
        gram = padded[i:i + 3]
        h = hashlib.md5(gram.encode("utf-8")).digest()
        raw = (h[0] | (h[1] << 8) | (h[2] << 16)) if wide else (h[0] | (h[1] << 8))
        idx = raw % dim
        sign = 1.0 if (h[2] & 1) else -1.0
        vec[idx] += sign
    norm = math.sqrt(sum(v * v for v in vec))
    if norm > 0:
        vec = [v / norm for v in vec]
    return vec


def _item_text(item: dict) -> str:
    """Bildet den Text, ueber den ein Item eingebettet wird."""
    return " ".join(str(item.get(k) or "") for k in (
        "einwand_typ", "situation", "move", "was_wirkte", "knackpunkt"
    ))


def embed_items(items: list[dict]) -> list[list[float]]:
    """Berechnet je Item ein deterministisches Embedding (Char-3gram-Hashing)."""
    return [_embed_text(_item_text(it)) for it in (items or [])]


def _cosine(a: list[float], b: list[float]) -> float:
    # Beide sind L2-normalisiert -> Cosine == Skalarprodukt.
    return sum(x * y for x, y in zip(a, b))


# ──────────────────────────── Clustering (stdlib) ────────────────────────────


def cluster_items(items: list[dict], vecs: list[list[float]],
                  threshold: Optional[float] = None) -> list[dict]:
    """Cosine-Threshold-Greedy-Clustering (stdlib).

    Jedes Item wird dem aehnlichsten Cluster zugeordnet, dessen Zentroid es naeher
    als ``threshold`` liegt; sonst eroeffnet es einen neuen Cluster. Zentroide werden
    inkrementell als Mittelwert (renormalisiert) gefuehrt.

    ``threshold`` steuert die Granularitaet (hoeher = mehr, feinere Cluster). None ->
    konfigurierbarer Default (config.PATTERN_CLUSTER_THRESHOLD / Env, sonst 0.60).

    Cluster werden anschliessend nach Groesse sortiert und mit Metadaten
    (dominanter Einwand-Typ, Move, Snippets, Outcome-Verteilung) angereichert.
    """
    if threshold is None:
        threshold = _cluster_threshold()
    items = items or []
    vecs = vecs or []
    n = min(len(items), len(vecs))

    clusters: list[dict] = []          # {centroid, members:[idx]}
    for i in range(n):
        v = vecs[i]
        best_j, best_sim = -1, -1.0
        for j, c in enumerate(clusters):
            sim = _cosine(v, c["centroid"])
            if sim > best_sim:
                best_sim, best_j = sim, j
        if best_j >= 0 and best_sim >= threshold:
            c = clusters[best_j]
            c["members"].append(i)
            c["centroid"] = _merge_centroid(c["centroid"], len(c["members"]) - 1, v)
        else:
            clusters.append({"centroid": list(v), "members": [i]})

    out = []
    for k, c in enumerate(clusters):
        members = [items[m] for m in c["members"]]
        out.append(_summarize_cluster(k, members))
    out.sort(key=lambda cl: cl["count"], reverse=True)
    for rank, cl in enumerate(out):
        cl["cluster_id"] = f"CL{rank:02d}"
    return out


def _merge_centroid(centroid: list[float], old_count: int, v: list[float]) -> list[float]:
    """Inkrementeller Mittelwert + Renormalisierung."""
    nc = old_count + 1
    merged = [(centroid[i] * old_count + v[i]) / nc for i in range(len(centroid))]
    norm = math.sqrt(sum(x * x for x in merged))
    if norm > 0:
        merged = [x / norm for x in merged]
    return merged


def _mode(values: list[str], default: str = "") -> str:
    counts: dict[str, int] = {}
    for v in values:
        if v:
            counts[v] = counts.get(v, 0) + 1
    if not counts:
        return default
    return max(counts.items(), key=lambda kv: kv[1])[0]


def _classify_cluster(items: list[dict]) -> str:
    """Cluster-Art: einwand | situation | move (je nachdem, was am homogensten ist)."""
    einw = _mode([i.get("einwand_typ") or "" for i in items])
    if einw and einw != "keiner":
        return "einwand"
    moves = {i.get("move") for i in items if i.get("move")}
    if len(moves) == 1:
        return "move"
    return "situation"


def _summarize_cluster(idx: int, members: list[dict]) -> dict:
    einwand = _mode([m.get("einwand_typ") or "" for m in members], "keiner")
    move = _mode([m.get("move") or "" for m in members], "")
    outcome_dist: dict[str, int] = {}
    for m in members:
        oc = m.get("outcome") or "offen"
        outcome_dist[oc] = outcome_dist.get(oc, 0) + 1
    examples = []
    seen = set()
    for m in members:
        snip = (m.get("snippet") or "").strip()
        if snip and snip not in seen:
            seen.add(snip)
            examples.append({
                "transcript_id": m.get("transcript_id"),
                "snippet": snip,
                "was_wirkte": m.get("was_wirkte") or "",
                "outcome": m.get("outcome") or "offen",
            })
        if len(examples) >= 3:
            break
    kind = _classify_cluster(members)
    label = {
        "einwand": f"Einwand: {einwand}",
        "move": f"Move: {move}",
        "situation": _mode([m.get("situation") or "" for m in members], "Situation"),
    }[kind]
    return {
        "cluster_id": f"CL{idx:02d}",
        "kind": kind,
        "label": label,
        "count": len(members),
        "dominant_einwand": einwand,
        "dominant_move": move,
        "outcome_dist": outcome_dist,
        "examples": examples,
        "member_ids": [m.get("transcript_id") for m in members],
    }


# ──────────────────────────── Knackpunkte ────────────────────────────


def collect_knackpunkte(items: list[dict]) -> list[dict]:
    """Aggregiert Knackpunkte zu einer Liste mit Counts (haeufigste zuerst)."""
    by_einwand: dict[str, dict] = {}
    for it in (items or []):
        einwand = it.get("einwand_typ") or "keiner"
        knack = (it.get("knackpunkt") or "").strip()
        if not knack or knack == "kein klarer Knackpunkt":
            continue
        key = einwand
        bucket = by_einwand.setdefault(key, {
            "einwand_typ": einwand, "count": 0, "examples": [], "transcript_ids": [],
        })
        bucket["count"] += 1
        bucket["transcript_ids"].append(it.get("transcript_id"))
        if len(bucket["examples"]) < 3:
            bucket["examples"].append({
                "transcript_id": it.get("transcript_id"),
                "knackpunkt": knack,
                "snippet": it.get("snippet") or "",
                "was_wirkte": it.get("was_wirkte") or "",
            })
    out = list(by_einwand.values())
    out.sort(key=lambda b: b["count"], reverse=True)
    return out


# ──────────────────────────── Graph-Wachstum (Staging) ────────────────────────────


def _current_graph_ids() -> tuple[set, set]:
    """(node_ids, move_types) aus dem aktuellen strategy_graph.json — fuer Neuheit."""
    nodes: set = set()
    moves: set = set()
    if _store is not None:
        try:
            g = _store.get_strategy_graph() or {}
            for nd in (g.get("nodes") or []):
                if nd.get("id"):
                    nodes.add(nd["id"])
            for ed in (g.get("edges") or []):
                if ed.get("move_type"):
                    moves.add(ed["move_type"])
        except Exception:
            pass
    return nodes, moves


def induce_graph_updates(clusters: list[dict]) -> dict:
    """Leitet aus den Clustern Vorschlaege fuer das Graph-Wachstum ab — STAGING.

    Schreibt NICHTS in strategy_graph.json. Liefert:
      * proposed_states  — neue States/Moves, die im Korpus auftauchen, aber im
                           aktuellen Graphen fehlen.
      * knackpunkt_edges — geflaggte Kanten, an denen Gespraeche kippen (aus
                           Einwand-Clustern mit unguenstiger Outcome-Verteilung).
    """
    known_nodes, known_moves = _current_graph_ids()
    proposed_states = []
    knackpunkt_edges = []

    for cl in (clusters or []):
        move = cl.get("dominant_move") or ""
        einwand = cl.get("dominant_einwand") or "keiner"
        count = cl.get("count", 0)
        kind = cl.get("kind")

        # Neuer State/Move-Vorschlag, wenn der Move im Graphen fehlt.
        if move and move not in known_moves and count >= 2:
            state_id = f"MUSTER_{einwand.upper()}" if einwand != "keiner" else f"MUSTER_{move.upper()}"
            proposed_states.append({
                "cluster_id": cl.get("cluster_id"),
                "suggested_state_id": state_id,
                "suggested_move": move,
                "rationale": (
                    f"Move '{move}' tritt in {count} Gespraechen auf, fehlt aber im "
                    f"Strategie-Graphen (Einwand: {einwand})."
                ),
                "support": count,
                "examples": cl.get("examples", [])[:2],
                "status": "staged",
            })

        # Knackpunkt-Kante: Einwand-Cluster, bei dem oft eskaliert/abgelehnt wird.
        if kind == "einwand" and einwand != "keiner":
            dist = cl.get("outcome_dist", {})
            bad = dist.get("eskaliert", 0) + dist.get("abgelehnt", 0)
            total = sum(dist.values()) or 1
            if bad > 0:
                knackpunkt_edges.append({
                    "cluster_id": cl.get("cluster_id"),
                    "einwand_typ": einwand,
                    "suggested_move": move or "einwand_entkraeften",
                    "risk_ratio": round(bad / total, 2),
                    "support": count,
                    "rationale": (
                        f"Bei Einwand '{einwand}' kippen {bad}/{total} Gespraeche "
                        f"(Eskalation/Ablehnung) — Kante als Knackpunkt markiert."
                    ),
                    "examples": cl.get("examples", [])[:2],
                    "status": "flagged",
                })

    return {
        "proposed_states": proposed_states,
        "knackpunkt_edges": knackpunkt_edges,
        "note": "Staging — kein Auto-Write in strategy_graph.json. Annehmen/Verwerfen manuell.",
    }


# ──────────────────────────── Induzierter GESAMTGRAPH (Lern-Ebene) ────────────────────


# Klartext-Beschriftungen mit echten Umlauten fuer den induzierten Graphen.
# KURZ (Titel/Schlagwort) — die lange Cluster-Beschreibung gehoert in den Tooltip,
# nicht ins Knoten-Label. Spiegelt frontend/src/lib/labels.js (EINWAND/MOVE),
# aber backend-seitig, damit der induzierte Graph schon sauber aus dem Backend kommt.
_EINWAND_LABEL = {
    "keiner": "Kein Einwand",
    "vollmacht": "Vollmacht verlangt",
    "nur_schriftlich": "Nur schriftlich",
    "datenschutz": "Datenschutz",
    "identitaet_unklar": "Identität unklar",
    "zustaendigkeit": "Nicht zuständig",
    "grundsaetzliche_ablehnung": "Grundsätzliche Ablehnung",
}
_MOVE_LABEL = {
    "taste_druecken": "Taste drücken", "begruessen": "Begrüßen",
    "offenlegen": "Als KI offenlegen", "anliegen_schildern": "Anliegen schildern",
    "stammdaten_nennen": "Stammdaten nennen", "fakten_anbieten": "Fakten anbieten",
    "ziffern_ruecklesen": "Nummer zurücklesen", "geduld_warten": "Geduldig warten",
    "norm_zitieren": "Rechtsgrundlage nennen", "einwand_entkraeften": "Einwand entkräften",
    "vollmacht_referenzieren": "Vollmacht nennen", "diagnose_aufnehmen": "Diagnose aufnehmen",
    "vorgangsnummer_aufnehmen": "Vorgangsnummer notieren",
    "bestaetigung_bitten": "Um Bestätigung bitten", "mail_zusagen": "Mail zusagen",
    "naechsten_schritt_vereinbaren": "Nächsten Schritt vereinbaren",
    "eskalieren": "Eskalieren", "eskalation_akzeptieren": "Eskalation annehmen",
    "hoeflich_beenden": "Höflich beenden", "abschluss": "Abschluss",
}


def _title_case_de(s: str) -> str:
    s = re.sub(r"[_]+", " ", str(s or "")).strip()
    return " ".join(w[:1].upper() + w[1:] if w else w for w in s.split(" "))


def _einwand_label(einwand: str) -> str:
    return _EINWAND_LABEL.get(einwand) or _title_case_de(einwand)


def _move_label(move: str) -> str:
    return _MOVE_LABEL.get(move) or _title_case_de(move)


def _induced_node_key(cl: dict) -> tuple[str, str, str]:
    """Kanonischer Knoten-Schluessel + kurzes Label + Tooltip fuer einen Cluster.

    Dedupe-Achse:
      * Einwand-Cluster -> EIN Knoten je einwand_typ (alle identitaet_unklar-Cluster
        kollabieren zu einem Knoten),
      * Move-Cluster   -> EIN Knoten je dominantem Move/Funktion,
      * Situations-Cluster -> EIN Knoten je Situations-Schlagwort.

    Label ist KURZ (Schlagwort); die lange Cluster-Beschreibung wird als Tooltip
    zurueckgegeben.
    """
    kind = cl.get("kind") or "situation"
    long_desc = str(cl.get("label") or "").strip()

    def _shorten(raw: str, max_words: int = 4, max_chars: int = 30) -> str:
        """Kurzes Schlagwort aus (oft langer) Roh-Beschreibung; lange Saetze ->
        erste Teilphrase, max. max_words Woerter UND max_chars Zeichen (Rest in
        den Tooltip). Harte Zeichen-Obergrenze, damit kein Label einen ganzen
        Satz traegt (Viz-Kriterium: kurze normierte Bezeichner)."""
        s = re.sub(r"^(move|zug|situation|einwand)\s*[:\-]\s*", "", raw, flags=re.I).strip()
        s = re.split(r"[—–:;.,(]", s, 1)[0].strip()
        words = s.split()
        truncated = False
        if len(words) > max_words:
            words = words[:max_words]
            truncated = True
        # Harte Zeichengrenze: Woerter abschneiden, bis das Label (inkl. Ellipse)
        # unter max_chars liegt — nie mitten im Wort kappen.
        while words and len(" ".join(words)) > max_chars:
            words.pop()
            truncated = True
        s = " ".join(words)
        if truncated and s:
            s = s + "…"
        return s

    if kind == "einwand":
        einwand = cl.get("dominant_einwand") or "keiner"
        return (f"EINWAND::{einwand}", _einwand_label(einwand), long_desc)
    if kind == "move":
        move = cl.get("dominant_move") or ""
        # Kanonischer Move (bekanntes Token) => sauberes Label + harte Dedup-Achse.
        if move in _MOVE_LABEL:
            return (f"MOVE::{move}", _MOVE_LABEL[move], long_desc)
        # LLM-Freitext-Move: kurzes Schlagwort, Dedup ueber den ersten Wortstamm.
        short = _shorten(long_desc or move or "Zug")
        key_base = re.sub(r"[^a-z0-9]+", "_", short.lower()).strip("_") or "zug"
        return (f"MOVE_FREE::{key_base}", short or "Zug", long_desc)
    # Situation: Schlagwort aus dem ersten Teil der (oft langen) Beschreibung.
    short = _shorten(long_desc or "Situation", max_words=5)
    key_base = re.sub(r"[^a-z0-9]+", "_", short.lower()).strip("_") or "situation"
    return (f"SIT::{key_base}", short or "Situation", long_desc)


def build_induced_graph(items: list[dict], clusters: list[dict],
                        knackpunkte: list[dict]) -> dict:
    """Baut den INDUZIERTEN Strategie-Gesamtgraphen aus dem Mining-Ergebnis.

    WICHTIG — dies ist eine SEPARATE Lern-/Induktions-Ebene und NICHT der
    funktionale Basis-Call-Flow-Graph (data/strategy_graph.json), den
    engine.conversation_engine nutzt. Der Basis-Graph wird hier nur als
    *Skelett* gelesen (Einstieg + Terminals), aber NIE veraendert. Diese Funktion
    schreibt nichts in strategy_graph.json.

    Der induzierte Graph waechst aus den echten Mustern:
      * je Cluster ein Muster-Knoten (Einwand-/Situations-/Move-Cluster),
      * Kanten vom Einstieg zu den Mustern (gewichtet nach Support),
      * Kanten vom Muster zum passenden Terminal (Erfolg/Eskalation) gemaess
        Outcome-Verteilung,
      * Knackpunkt-Kanten als markierte Risiko-Kanten.

    Liefert den Graphen im Viz-Kontrakt ``{nodes:[...], edges:[...], meta:{...}}``.
    Leeres Mining -> leerer Graph (Empty-State).
    """
    clusters = clusters or []
    items = items or []

    if not clusters:
        return {
            "nodes": [],
            "edges": [],
            "meta": {
                "kind": "induced",
                "note": (
                    "Induzierter Lern-Gesamtgraph — waechst aus den geminten Mustern. "
                    "Getrennt vom funktionalen Basis-Strategie-Graphen."
                ),
                "cluster_count": 0,
                "item_count": len(items),
            },
        }

    # Anker aus dem Basis-Skelett (nur lesen, nie schreiben).
    entry_id, entry_label = "EINSTIEG", "Gespraechseinstieg"
    success_id, success_label = "ABSCHLUSS_ERFOLG", "Abschluss (Erfolg)"
    eskal_id, eskal_label = "ESKALATION_MENSCH", "Eskalation (Mensch)"
    if _store is not None:
        try:
            g = _store.get_strategy_graph() or {}
            by_id = {n.get("id"): n for n in (g.get("nodes") or []) if isinstance(n, dict)}
            if "IVR_MENU" in by_id:
                entry_id = "IVR_MENU"
                entry_label = by_id["IVR_MENU"].get("label") or entry_label
            if "ABSCHLUSS_ERFOLG" in by_id:
                success_label = by_id["ABSCHLUSS_ERFOLG"].get("label") or success_label
            if "ESKALATION_MENSCH" in by_id:
                eskal_label = by_id["ESKALATION_MENSCH"].get("label") or eskal_label
        except Exception:
            pass

    nodes: list[dict] = [
        {"id": entry_id, "label": entry_label, "type": "entry", "lifecycle": "alive",
         "origin": "induced"},
        {"id": success_id, "label": success_label, "type": "terminal", "lifecycle": "alive",
         "origin": "induced"},
        {"id": eskal_id, "label": eskal_label, "type": "terminal", "lifecycle": "alive",
         "origin": "induced"},
    ]
    edges: list[dict] = []
    seen_nodes = {n["id"] for n in nodes}
    eid_used: set = set()

    def _eid(base: str) -> str:
        e = "E" + re.sub(r"[^A-Z0-9]+", "_", base.upper()).strip("_")[:40]
        cand, i = e, 1
        while cand in eid_used:
            cand = f"{e}_{i}"
            i += 1
        eid_used.add(cand)
        return cand

    # ── DEDUPE nach kanonischem Typ ──────────────────────────────────────────
    # Gleiche Einwand-/Move-/Situations-Klasse => EIN Knoten. Haeufigkeit wird
    # aufaddiert (Gewicht/Groesse statt Duplikat), Outcome-Verteilungen gemerged,
    # Beispiele gesammelt. So entstehen ~10-14 distinkte Knoten statt 22.
    merged: dict[str, dict] = {}
    order: list[str] = []
    for cl in clusters:
        ckey, short_label, tooltip = _induced_node_key(cl)
        node_id = "MUSTER_" + re.sub(r"[^A-Z0-9]+", "_", ckey.upper()).strip("_")
        einwand = cl.get("dominant_einwand") or "keiner"
        move = cl.get("dominant_move") or ""
        count = int(cl.get("count", 0) or 0)
        dist = cl.get("outcome_dist", {}) or {}

        agg = merged.get(node_id)
        if agg is None:
            agg = {
                "id": node_id, "label": short_label, "tooltip": tooltip,
                "kind": cl.get("kind") or "situation",
                "einwand_typ": einwand, "move": move,
                "support": 0, "outcome_dist": {}, "examples": [],
                "cluster_ids": [],
            }
            merged[node_id] = agg
            order.append(node_id)
        agg["support"] += count
        for oc, n in dist.items():
            agg["outcome_dist"][oc] = int(agg["outcome_dist"].get(oc, 0)) + int(n or 0)
        for ex in (cl.get("examples", []) or []):
            if len(agg["examples"]) < 3:
                agg["examples"].append(ex)
        if cl.get("cluster_id"):
            agg["cluster_ids"].append(cl.get("cluster_id"))
        if not agg.get("move") and move:
            agg["move"] = move

    for node_id in order:
        agg = merged[node_id]
        if node_id in seen_nodes:
            continue
        einwand = agg["einwand_typ"]
        move = agg["move"]
        count = int(agg["support"])
        dist = agg["outcome_dist"]
        bad = int(dist.get("eskaliert", 0)) + int(dist.get("abgelehnt", 0))
        good = int(dist.get("bestaetigt", 0)) + int(dist.get("korrigiert", 0))
        total = sum(int(v) for v in dist.values()) or 1

        nodes.append({
            "id": node_id,
            "label": agg["label"] or node_id,
            "tooltip": agg.get("tooltip") or "",
            "type": "muster",
            "kind": agg["kind"],
            "einwand_typ": einwand,
            "move": move,
            "support": count,
            "outcome_dist": dist,
            "lifecycle": "alive",
            "origin": "induced",
            "examples": agg["examples"][:2],
        })
        seen_nodes.add(node_id)

        # Einstieg -> Muster (alpha/beta aus Support, damit Kanten gewichtet wirken).
        edges.append({
            "id": _eid(f"{entry_id}_{node_id}"),
            "source": entry_id,
            "target": node_id,
            "type": "move",
            "move_type": move or "anliegen_schildern",
            "label": _move_label(move) if move else agg["label"],
            "alpha": float(max(2.0, good + 1)),
            "beta": float(max(2.0, bad + 1)),
            "support": count,
            "lifecycle": "alive",
            "origin": "induced",
        })

        # Muster -> Terminal je nach Outcome-Mehrheit.
        target_term = success_id if good >= bad else eskal_id
        is_knack = bad > 0 and einwand != "keiner"
        edges.append({
            "id": _eid(f"{node_id}_{target_term}"),
            "source": node_id,
            "target": target_term,
            "type": "move",
            "move_type": move or "abschluss",
            "label": ("Knackpunkt" if is_knack else (_move_label(move) if move else "")),
            "alpha": float(max(2.0, good + 1)),
            "beta": float(max(2.0, bad + 1)),
            "support": count,
            "knackpunkt": bool(is_knack),
            "risk_ratio": round(bad / total, 2),
            "lifecycle": "alive",
            "origin": "induced",
        })

    return {
        "nodes": nodes,
        "edges": edges,
        "meta": {
            "kind": "induced",
            "note": (
                "Induzierter Lern-Gesamtgraph — aus den geminten Mustern gewachsen. "
                "Getrennt vom funktionalen Basis-Strategie-Graphen "
                "(engine.conversation_engine bleibt graph-getrieben)."
            ),
            "cluster_count": len(clusters),
            "item_count": len(items),
            "knackpunkt_count": len(knackpunkte or []),
            "node_count": len(nodes),
            "edge_count": len(edges),
        },
    }


# ──────────────────────────── Orchestrierung ────────────────────────────


def run() -> dict:
    """Voller Mining-Lauf: liest Transkripte, schreibt patterns/clusters/staging,
    gibt eine Summary zurueck. Nie crashen — fehlende Bausteine -> leere Ergebnisse."""
    transcripts = []
    if _store is not None:
        try:
            transcripts = _store.get_all_transcripts() or []
        except Exception:
            transcripts = []

    items = extract_patterns(transcripts)
    vecs = embed_items(items)
    clusters = cluster_items(items, vecs)
    knackpunkte = collect_knackpunkte(items)
    staging = induce_graph_updates(clusters)
    induced_graph = build_induced_graph(items, clusters, knackpunkte)

    n_llm = sum(1 for it in items if it.get("source") == "llm")
    used_llm = bool(_llm is not None and _llm.available())
    # Modell-Beleg: welcher LLM-Weg hat die Items wirklich extrahiert.
    model = ""
    if used_llm:
        try:
            from config import settings as _s  # type: ignore
        except Exception:
            try:
                from backend.config import settings as _s  # type: ignore
            except Exception:
                _s = None  # type: ignore
        if _s is not None:
            backend_name = getattr(_s, "LLM_BACKEND", "opencode")
            model = getattr(_s, "OPENCODE_MODEL", "") if backend_name in ("opencode", "mimo") \
                else getattr(_s, "SCORING_MODEL", "")

    patterns_doc = {
        "items": items,
        "count": len(items),
        "transcripts": len(transcripts),
        "used_llm": used_llm,
        "llm_items": n_llm,
        "model": model,
    }
    clusters_doc = {
        "clusters": clusters,
        "cluster_count": len(clusters),
        "knackpunkte": knackpunkte,
        "item_count": len(items),
    }

    if _store is not None:
        try:
            _store.save_json("patterns", patterns_doc)
            _store.save_json("clusters", clusters_doc)
            _store.save_json("pattern_staging", staging)
            # Induzierter GESAMTGRAPH (Lern-Ebene) — getrennt von strategy_graph.json.
            _store.save_json("induced_graph", induced_graph)
        except Exception:
            pass

    return {
        "ok": True,
        "transcripts": len(transcripts),
        "items": len(items),
        "clusters": len(clusters),
        "knackpunkte": len(knackpunkte),
        "proposed_states": len(staging.get("proposed_states", [])),
        "knackpunkt_edges": len(staging.get("knackpunkt_edges", [])),
        "used_llm": used_llm,
        "llm_items": n_llm,
        "model": model,
        "graph_nodes": len(induced_graph.get("nodes", [])),
        "graph_edges": len(induced_graph.get("edges", [])),
        "explainer": (
            f"Aus {len(transcripts)} Gespraechen Muster extrahiert (Modell: "
            f"{model or 'heuristik'}, {n_llm} via LLM) -> eingebettet -> in "
            f"{len(clusters)} Cluster geclustert -> induzierter Gesamtgraph: "
            f"{len(induced_graph.get('nodes', []))} Knoten / "
            f"{len(induced_graph.get('edges', []))} Kanten."
        ),
    }


def empty_state() -> dict:
    """Liefert die LEEREN Lern-Artefakte (Demo-Leer-Start). Die rohen Transkripte
    bleiben unberuehrt; NUR die geminte Muster-/Induktions-Ebene ist leer.

    WICHTIG: der funktionale Basis-Call-Flow-Graph (data/strategy_graph.json), den
    engine.conversation_engine nutzt, ist hier NICHT enthalten und wird nie geleert.
    """
    return {
        "patterns": {"items": [], "count": 0, "transcripts": 0,
                     "used_llm": False, "llm_items": 0, "model": ""},
        "clusters": {"clusters": [], "cluster_count": 0, "knackpunkte": [], "item_count": 0},
        "pattern_staging": {
            "proposed_states": [], "knackpunkt_edges": [],
            "note": "Staging — leer (Demo-Reset).",
        },
        "induced_graph": {
            "nodes": [], "edges": [],
            "meta": {
                "kind": "induced",
                "note": (
                    "Induzierter Lern-Gesamtgraph — leer (Demo-Reset). Waechst beim "
                    "naechsten Mining-Lauf aus den geminten Mustern."
                ),
                "cluster_count": 0, "item_count": 0,
            },
        },
    }


def reset() -> dict:
    """Setzt NUR die Lern-/Muster-/Induktions-Ebene auf LEER zurueck (Demo-Leer-Start).

    Geleert werden: patterns.json, clusters.json, pattern_staging.json,
    induced_graph.json. NICHT angefasst: strategy_graph.json (Basis-Call-Flow,
    engine.conversation_engine) und die rohen Transkripte in data/transcripts/.

    Liefert ``{ok, cleared:[...]}``. Tolerant: fehlender Store -> ok:false.
    """
    if _store is None:
        return {"ok": False, "error": "Store nicht verfuegbar.", "cleared": []}
    empties = empty_state()
    cleared = []
    for name, doc in empties.items():
        try:
            _store.save_json(name, doc)
            cleared.append(name)
        except Exception:
            pass
    return {"ok": True, "cleared": cleared,
            "note": "Basis-Strategie-Graph (strategy_graph.json) + Transkripte unberuehrt."}


if __name__ == "__main__":  # pragma: no cover
    import json
    summary = run()
    print(json.dumps(summary, ensure_ascii=False, indent=2))
