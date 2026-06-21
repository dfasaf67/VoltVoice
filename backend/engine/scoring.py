"""VoltVoice — Modul D: Call-Scoring (KI-Scoring, Anthropic SDK).

Bewertet ein vollstaendiges Anruf-Transkript auf den ``SCORE_DIMS`` (0-100 je
Dimension + Begruendung), bestimmt den dominanten Einwand-Typ
(``EINWAND_TYPEN``), ein Gesamtrisiko, einen empfohlenen Zug-Pfad (move_types)
und eine kurze Zusammenfassung.

Zwei Pfade (Spec 01, Abschnitt "CLI -> Anthropic SDK"):

* **Mit ``ANTHROPIC_API_KEY``** : EIN ``anthropic.Anthropic()``-Call gegen
  ``settings.SCORING_MODEL``. System-Prompt = Basis-Prompt + Anker-Referenz aus
  ``anchor_bank.json``; der Anker-Block traegt ``cache_control={"type":
  "ephemeral"}`` (serverseitiges Prompt-Caching, ersetzt das CLI-``--resume``).
  JSON-Output wird erzwungen und robust geparst (Code-Block-Fallback).
* **Ohne Key** : rein deterministische Keyword-/Pattern-Heuristik ueber die
  Turns. Nie ein Netzwerk-Call, nie ein Crash.

Zusatzfunktion ``signal_from_score`` mappt einen ``CallScore`` auf ein
``LiveSignal`` (engine.strategy_graph) fuer den Strategie-Graph-Hot-Path.

Rechtsaussagen in Prompts/Heuristik sind Demo-Niveau, kein Rechtsrat.
"""
from __future__ import annotations

import json
import os
import re
from typing import Any, Optional, Union

from config import settings
from models import (
    CallScore,
    CallTranscript,
    DimScore,
    EINWAND_TYPEN,
    SCORE_DIMS,
    Turn,
)

# ── Einheitlicher LLM-Zugang (Mimo 2.5 Pro via opencode). Robuster Import:
#    scoring.py darf beim Import NIE crashen, auch wenn das Modul fehlt.
try:  # pragma: no cover
    from engine import llm_client  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.engine import llm_client  # type: ignore
    except Exception:  # pragma: no cover
        llm_client = None  # type: ignore

# ── LiveSignal aus dem Strategie-Graph-Modul (C). Graceful Fallback, falls das
#    Modul (noch) nicht vorhanden ist: scoring.py darf beim Import NIE crashen.
try:  # pragma: no cover - haengt von Bau-Reihenfolge ab
    from engine.strategy_graph import LiveSignal  # type: ignore
except Exception:  # pragma: no cover
    from dataclasses import dataclass, field

    @dataclass
    class LiveSignal:  # type: ignore[no-redef]
        """Fallback-Definition, formgleich zu engine.strategy_graph.LiveSignal.

        Wird nur genutzt, wenn Modul C noch nicht existiert; sobald
        ``engine/strategy_graph.py`` da ist, gewinnt dessen echte Klasse.
        """

        intent: str = ""
        sentiment_score: float = 0.5
        talk_ratio: float = 0.5
        time_in_call_s: float = 0.0
        extra: dict = field(default_factory=dict)

        def match(self, move_type: str) -> float:
            return 1.0


# ──────────────────────────── Konstanten / Prompts ────────────────────────────

# move_types des Strategie-Graphen (ARCHITECTURE.md §5). Hier nur zur Bildung
# des recommended_path; die Wahrheit bleibt strategy_graph.json.
_MOVE_TYPES: list[str] = [
    "begruessen", "offenlegen", "anliegen_schildern", "stammdaten_nennen",
    "norm_zitieren", "einwand_entkraeften", "vollmacht_referenzieren",
    "bestaetigung_bitten", "mail_zusagen", "eskalieren", "hoeflich_beenden",
]

CALL_SCORING_SYSTEM_PROMPT = """Du bist Analyse-Agent fuer Telefonate eines KI-Sachbearbeiters \
beim Energie-Lieferantenwechsel. Der KI-Agent ruft den Altlieferanten oder Netzbetreiber an, \
um eine Kundenidentifikation, Kuendigungsbestaetigung oder Netzanmeldung abzuschliessen.

**Aufgabe:** Bewerte das GESAMTE Transkript auf jeder der folgenden Dimensionen (Ganzzahl 0-100) \
und vergib zusaetzlich kategoriale Felder.

**Dimensionen (0-100):**
- identifikations_konfidenz: Wie sicher wurde Kunde/Marktlokation verifiziert.
- rechtsgrundlage_staerke: Wie stark/akzeptiert war die genannte Rechtsgrundlage (EnWG/BGB).
- sachbearbeiter_kooperation: Kooperationsgrad der Gegenseite.
- eskalations_risiko: Risiko, dass das Gespraech kippt (Beschwerde/Anwalt/Auflegen).
- einwilligung_erhalten: Wurde Bestaetigung bzw. schriftliche Mail-Zusage erreicht.

**Regeln:**
- Nutze den gesamten Bereich 0-100, nicht nur 0/25/50/75/100.
- Die Anker unten sind Eichpunkte: Trifft das Gespraech ~2 von 3 Merkmalen einer Stufe, liegt der Score nahe dieser Stufe.
- eskalations_risiko ist anti-mittelfeld: ein ruhiger, konstruktiver Call gehoert klar unter 25, nicht 40-60.
- einwand_typ ist eine Kategorie (nicht 0-100): waehle den DOMINANTEN Einwand der Gegenseite.
- overall_risk (0-100): Gesamtrisiko fuer ein negatives Ergebnis dieses Calls.
- recommended_path: 2-5 move_types (s.u.), die als naechste Zuege am sinnvollsten waeren.
- summary: 1-2 Saetze deutsch, neutral. Rechtsaussagen nur als Demo-Hinweis, kein Rechtsrat.

**Erlaubte einwand_typ-Werte:** {einwand_typen}
**Erlaubte move_types (recommended_path):** {move_types}

**Output-Format:** Antworte AUSSCHLIESSLICH mit JSON, keinen Fliesstext, kein Markdown:
{{
  "dims": {{
    "identifikations_konfidenz": {{"score": <int 0-100>, "reasoning": "<1 Satz>"}},
    "rechtsgrundlage_staerke":   {{"score": <int 0-100>, "reasoning": "<1 Satz>"}},
    "sachbearbeiter_kooperation":{{"score": <int 0-100>, "reasoning": "<1 Satz>"}},
    "eskalations_risiko":        {{"score": <int 0-100>, "reasoning": "<1 Satz>"}},
    "einwilligung_erhalten":     {{"score": <int 0-100>, "reasoning": "<1 Satz>"}}
  }},
  "einwand_typ": "<einer der erlaubten Werte>",
  "overall_risk": <int 0-100>,
  "recommended_path": ["<move_type>", ...],
  "summary": "<1-2 Saetze>"
}}
""".format(
    einwand_typen=", ".join(EINWAND_TYPEN),
    move_types=", ".join(_MOVE_TYPES),
)


# ──────────────────────────── Anker-Bank ────────────────────────────

_ANCHOR_CACHE: Optional[dict[str, Any]] = None


def _anchor_bank_path() -> str:
    return os.path.join(settings.DATA_DIR, "anchor_bank.json")


def _load_anchor_bank() -> dict[str, Any]:
    """Laedt anchor_bank.json (einmal, gecached). Fehlt sie -> leeres Dict."""
    global _ANCHOR_CACHE
    if _ANCHOR_CACHE is not None:
        return _ANCHOR_CACHE
    try:
        with open(_anchor_bank_path(), "r", encoding="utf-8") as f:
            _ANCHOR_CACHE = json.load(f)
    except Exception:
        _ANCHOR_CACHE = {}
    return _ANCHOR_CACHE


def build_anchor_reference() -> str:
    """Baut den Anker-Referenz-Block (alle Dims) fuer den System-Prompt.

    Format pro Dim: kurze Beschreibung + Skala + Beispiel-Anker je Stufe.
    Robust gegen fehlende Felder; liefert "" wenn keine Bank vorhanden.
    """
    bank = _load_anchor_bank()
    if not bank:
        return ""
    lines: list[str] = ["## Skala-Anker (Eichpunkte)", ""]
    for dim in SCORE_DIMS:
        spec = bank.get(dim)
        if not isinstance(spec, dict):
            continue
        lines.append(f"### `{dim}`")
        short = spec.get("short", "")
        if short:
            lines.append(f"**Was gemessen wird:** {short}")
        scales = spec.get("scales", "")
        if scales:
            lines.append("**Skala:**")
            lines.append(scales)
        anchors = spec.get("anchors", {})
        if isinstance(anchors, dict):
            for stage in sorted(anchors.keys(), key=lambda s: int(s)):
                examples = anchors.get(stage) or []
                if not examples:
                    continue
                lines.append(f"- Stufe {stage}:")
                for ex in examples:
                    if isinstance(ex, dict):
                        txt = ex.get("text", "")
                        sc = ex.get("score", stage)
                        lines.append(f'    - (~{sc}) "{txt}"')
                    else:
                        lines.append(f'    - "{ex}"')
        lines.append("")
    return "\n".join(lines)


def _build_system_text() -> str:
    """System-Prompt als reiner String (Basis-Prompt + Anker-Referenz).

    Fuer den llm_client-Weg (Mimo 2.5 Pro via opencode), der einen einzelnen
    System-String erwartet. Die Anker dienen als Kalibrierung der Skala.
    """
    anchor_ref = build_anchor_reference()
    if anchor_ref:
        return CALL_SCORING_SYSTEM_PROMPT + "\n\n" + anchor_ref
    return CALL_SCORING_SYSTEM_PROMPT


def _build_system_blocks() -> list[dict[str, Any]]:
    """System-Prompt als Block-Liste; Anker-Block traegt cache_control."""
    blocks: list[dict[str, Any]] = [
        {"type": "text", "text": CALL_SCORING_SYSTEM_PROMPT}
    ]
    anchor_ref = build_anchor_reference()
    if anchor_ref:
        blocks.append(
            {
                "type": "text",
                "text": anchor_ref,
                "cache_control": {"type": "ephemeral"},
            }
        )
    return blocks


# ──────────────────────────── Transkript-Helfer ────────────────────────────

def _coerce_transcript(transcript: Union[dict, CallTranscript]) -> CallTranscript:
    """Akzeptiert dict ODER CallTranscript und liefert immer CallTranscript."""
    if isinstance(transcript, CallTranscript):
        return transcript
    if isinstance(transcript, dict):
        try:
            return CallTranscript(**transcript)
        except Exception:
            # Sehr lockerer Fallback: nur turns extrahieren.
            raw_turns = transcript.get("turns", []) or []
            turns: list[Turn] = []
            for t in raw_turns:
                try:
                    turns.append(Turn(**t) if isinstance(t, dict) else t)
                except Exception:
                    continue
            return CallTranscript(
                transcript_id=str(transcript.get("transcript_id", "unknown")),
                case_id=transcript.get("case_id"),
                scenario=transcript.get("scenario"),
                turns=turns,
                meta=transcript.get("meta", {}) or {},
            )
    raise TypeError(f"score_transcript: unerwarteter Transkript-Typ {type(transcript)!r}")


def _render_transcript(ct: CallTranscript) -> str:
    """Rendert das Transkript als lesbaren Dialog fuer das LLM."""
    rolle = {"agent": "KI-AGENT", "counterpart": "GEGENSEITE", "system": "SYSTEM"}
    out: list[str] = []
    if ct.scenario:
        out.append(f"[Szenario: {ct.scenario}]")
    for t in ct.turns:
        out.append(f"{rolle.get(t.role, t.role.upper())}: {t.text}")
    return "\n".join(out)


# ──────────────────────────── JSON-Parsing (robust) ────────────────────────────

_CODE_BLOCK_RE = re.compile(r"```(?:json)?\s*(\{.*?\})\s*```", re.DOTALL)


def _extract_json_obj(raw: str) -> Optional[dict]:
    """Robustes JSON-Extrahieren: direkt -> Code-Block -> erstes {..} im Text."""
    if not raw:
        return None
    raw = raw.strip()
    # 1) direkter Parse
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            return obj
    except Exception:
        pass
    # 2) Markdown-Code-Block
    m = _CODE_BLOCK_RE.search(raw)
    if m:
        try:
            obj = json.loads(m.group(1))
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    # 3) groesste geschweifte Klammer-Spanne
    start = raw.find("{")
    end = raw.rfind("}")
    if start != -1 and end != -1 and end > start:
        try:
            obj = json.loads(raw[start : end + 1])
            if isinstance(obj, dict):
                return obj
        except Exception:
            pass
    return None


def _clamp(v: Any, lo: int = 0, hi: int = 100, default: int = 0) -> int:
    try:
        n = int(round(float(v)))
    except Exception:
        return default
    return max(lo, min(hi, n))


def _score_from_json(
    obj: dict, ct: CallTranscript
) -> CallScore:
    """Baut einen CallScore aus dem geparsten LLM-JSON (defensiv)."""
    raw_dims = obj.get("dims", {}) or {}
    dims: list[DimScore] = []
    for dim in SCORE_DIMS:
        entry = raw_dims.get(dim, {}) if isinstance(raw_dims, dict) else {}
        if isinstance(entry, dict):
            score = _clamp(entry.get("score", 0))
            reasoning = str(entry.get("reasoning", "") or "")
        else:
            score = _clamp(entry)
            reasoning = ""
        dims.append(DimScore(dim=dim, score=score, reasoning=reasoning))

    einwand = str(obj.get("einwand_typ", "keiner") or "keiner")
    if einwand not in EINWAND_TYPEN:
        einwand = "keiner"

    path = obj.get("recommended_path", []) or []
    if not isinstance(path, list):
        path = []
    path = [m for m in (str(x) for x in path) if m in _MOVE_TYPES][:5]

    overall = obj.get("overall_risk")
    if overall is None:
        # Fallback aus Eskalations-Risiko ableiten
        esc = next((d.score for d in dims if d.dim == "eskalations_risiko"), 0)
        overall = esc
    overall = _clamp(overall)

    return CallScore(
        case_id=ct.case_id,
        transcript_id=ct.transcript_id,
        dims=dims,
        einwand_typ=einwand,
        overall_risk=overall,
        recommended_path=path,
        summary=str(obj.get("summary", "") or ""),
    )


# ──────────────────────────── Deterministische Heuristik (ohne Key) ──────────

# Keyword-Muster (lowercase, regex-frei – einfache substring-Treffer).
_KW = {
    "vollmacht": ["vollmacht", "bevollmächtigt", "bevollmaechtigt", "vollmachtsurkunde"],
    # Einwand "nur schriftlich": bewusst eng, damit positives "bestaetige schriftlich"
    # (= Einwilligung) NICHT als Einwand zaehlt.
    "schriftlich": ["nur schriftlich", "ausschliesslich schriftlich", "schriftform",
                    "per post anfordern", "schriftweg", "schriftlichen antrag",
                    "schriftlich einreichen", "schriftlich anfordern", "nur per post",
                    "nur per fax", "schriftlich stellen"],
    "datenschutz": ["datenschutz", "dsgvo", "personenbezogen", "aufsichtsbehörde",
                    "aufsichtsbehoerde", "datenmissbrauch", "datenschutzbeauftragte"],
    "ident_fehl": ["kann ich nicht zuordnen", "nicht eindeutig zuordnen", "keine marktlokation",
                   "keine eindeutige marktlokation", "finde ich nicht", "finde ich keine",
                   "kein treffer", "mehrere treffer", "nicht im system", "passt bei mir zu niemandem",
                   "nicht bestätigen", "nicht bestaetigen", "zu unsicher", "stimmt nicht überein",
                   "stimmt nicht ueberein", "wer sind sie", "weiß nicht, wer"],
    "ident_ok": ["malo", "marktlokation", "zählernummer", "zaehlernummer", "eindeutig",
                 "stimmt überein", "stimmt ueberein", "kann ich zuordnen",
                 "identifiziert", "passt alles"],
    "norm": ["§", "enwg", "bgb", "gpke", "312h", "20a", "paragraph", "paragraf",
             "gesetzlich", "rechtsgrundlage"],
    "kooperativ": ["gerne", "kein problem", "machen wir", "erledige ich", "ich helfe",
                   "alles klar", "selbstverständlich", "selbstverstaendlich",
                   "was brauchen sie"],
    "unkooperativ": ["sage ich nichts", "auf wiederhören", "auf wiederhoeren",
                     "lege auf", "kann ich nichts tun", "geht nicht", "da läuft nichts",
                     "da laeuft nichts", "nicht meine zuständigkeit", "nicht zuständig",
                     "nicht zustaendig"],
    "eskalation": ["anwalt", "verbraucherzentrale", "beschwerde", "beschwere", "anzeige",
                   "frechheit", "unverschämt", "unverschaemt", "presse", "skandal",
                   "drückerkolonne", "drueckerkolonne", "betrug"],
    "einwilligung_ja": ["bestätige", "bestaetige", "ist bestätigt", "ist bestaetigt",
                        "schicke ihnen die mail", "mail geht raus", "bestätigung geht",
                        "bestaetigung geht", "wechsel ist bestätigt", "wechsel bestätigt",
                        "schicke ich raus", "schriftliche bestätigung", "per mail zu"],
    "einwilligung_nein": ["keine bestätigung", "keine bestaetigung", "nichts zusagen",
                          "verweigere", "gebe ich nicht", "kann ich nicht zusagen"],
    "ablehnung": ["grundsätzlich nicht", "grundsaetzlich nicht", "lehne ab", "machen wir nicht",
                  "kommt nicht in frage", "auf keinen fall", "wird nichts"],
}


def _count(text: str, keys: list[str]) -> int:
    return sum(text.count(k) for k in keys)


def _heuristic_score(ct: CallTranscript) -> CallScore:
    """Deterministisches Keyword-/Pattern-Scoring ueber die Turns (kein Key noetig).

    Bewusst einfach & nachvollziehbar: zaehlt Signalwoerter auf der Gegenseite und
    leitet daraus die 5 Dims + Einwand-Typ + Pfad ab. Demo-Niveau.
    """
    cp_text = " ".join(t.text for t in ct.turns if t.role == "counterpart").lower()
    full_text = " ".join(t.text for t in ct.turns).lower()

    c_vollmacht = _count(full_text, _KW["vollmacht"])
    cp_vollmacht = _count(cp_text, _KW["vollmacht"])  # nur Gegenseite -> echter Einwand
    c_schriftlich = _count(cp_text, _KW["schriftlich"])
    c_datenschutz = _count(cp_text, _KW["datenschutz"])
    c_ident_fehl = _count(cp_text, _KW["ident_fehl"])
    c_ident_ok = _count(full_text, _KW["ident_ok"])
    c_norm = _count(full_text, _KW["norm"])
    c_koop = _count(cp_text, _KW["kooperativ"])
    c_unkoop = _count(cp_text, _KW["unkooperativ"])
    c_esk = _count(cp_text, _KW["eskalation"])
    c_einw_ja = _count(cp_text, _KW["einwilligung_ja"])
    c_einw_nein = _count(cp_text, _KW["einwilligung_nein"])
    c_ablehn = _count(cp_text, _KW["ablehnung"])

    # ── identifikations_konfidenz ────────────────────────────────────────
    ident = 50 + 12 * c_ident_ok - 22 * c_ident_fehl
    if c_vollmacht:          # Vollmacht verlangt -> Ident steht oft, aber Aktion blockiert
        ident -= 5
    ident = max(0, min(100, ident))

    # ── rechtsgrundlage_staerke ─────────────────────────────────────────
    if c_norm == 0:
        recht = 20
    else:
        recht = 40 + 12 * c_norm
        if c_ablehn or c_datenschutz:
            recht -= 15
    recht = max(0, min(100, recht))

    # ── sachbearbeiter_kooperation ──────────────────────────────────────
    koop = 55 + 14 * c_koop - 18 * c_unkoop - 10 * c_esk
    if c_schriftlich:        # "nur schriftlich" senkt Kooperation deutlich
        koop -= 12 * c_schriftlich
    if c_datenschutz:        # Datenschutz-Einwand bremst Kooperation
        koop -= 8 * c_datenschutz
    if c_ablehn:
        koop -= 20
    koop = max(0, min(100, koop))

    # ── eskalations_risiko (anti-mittelfeld / monoton_strict) ───────────
    if c_esk == 0 and c_ablehn == 0:
        esk = 8 + 6 * c_unkoop          # ruhiger Call bleibt klar unter 25
    else:
        esk = 35 + 22 * c_esk + 12 * c_ablehn
    esk = max(0, min(100, esk))

    # ── einwilligung_erhalten ───────────────────────────────────────────
    einw = 20 + 26 * c_einw_ja - 18 * c_einw_nein
    if c_schriftlich:        # nur schriftlich => muendliche Einwilligung niedrig
        einw -= 12
    if c_ablehn:
        einw -= 15
    einw = max(0, min(100, einw))

    dims = [
        DimScore(dim="identifikations_konfidenz", score=ident,
                 reasoning=f"Ident-Signale: ok={c_ident_ok}, fehl={c_ident_fehl}."),
        DimScore(dim="rechtsgrundlage_staerke", score=recht,
                 reasoning=f"Norm-Nennungen: {c_norm}."),
        DimScore(dim="sachbearbeiter_kooperation", score=koop,
                 reasoning=f"Kooperativ={c_koop}, abblockend={c_unkoop}, schriftlich={c_schriftlich}."),
        DimScore(dim="eskalations_risiko", score=esk,
                 reasoning=f"Eskalations-Signale={c_esk}, Ablehnung={c_ablehn}."),
        DimScore(dim="einwilligung_erhalten", score=einw,
                 reasoning=f"Zusage-Signale={c_einw_ja}, Verweigerung={c_einw_nein}."),
    ]

    # ── einwand_typ (dominanter Einwand) ────────────────────────────────
    einwand_scores = {
        "vollmacht": cp_vollmacht * 2,
        "nur_schriftlich": c_schriftlich * 2,
        "datenschutz": c_datenschutz * 2,
        "identitaet_unklar": c_ident_fehl * 2,
        "grundsaetzliche_ablehnung": c_ablehn * 3 + c_esk,
    }
    best_einwand = max(einwand_scores, key=lambda k: einwand_scores[k])
    if einwand_scores[best_einwand] == 0:
        einwand_typ = "keiner"
    else:
        einwand_typ = best_einwand

    # ── overall_risk ────────────────────────────────────────────────────
    overall = int(round(0.5 * esk + 0.3 * (100 - koop) + 0.2 * (100 - einw)))
    overall = max(0, min(100, overall))

    # ── recommended_path (regelbasiert, ARCHITECTURE.md §5) ─────────────
    path: list[str] = []
    if ident < 40:
        path = ["stammdaten_nennen", "eskalieren"]
    elif einwand_typ == "vollmacht":
        path = ["vollmacht_referenzieren", "norm_zitieren", "bestaetigung_bitten"]
    elif einwand_typ in ("nur_schriftlich", "datenschutz"):
        path = ["norm_zitieren", "einwand_entkraeften", "mail_zusagen"]
    elif einwand_typ == "grundsaetzliche_ablehnung" or esk >= 75:
        path = ["einwand_entkraeften", "eskalieren", "hoeflich_beenden"]
    elif koop >= 60 and einw < 75:
        path = ["bestaetigung_bitten", "mail_zusagen"]
    else:
        path = ["einwand_entkraeften", "bestaetigung_bitten", "mail_zusagen"]
    path = [m for m in path if m in _MOVE_TYPES][:5]

    summary = (
        f"Heuristik-Bewertung (Demo, kein Rechtsrat): Kooperation {koop}, "
        f"Eskalationsrisiko {esk}, Einwand '{einwand_typ}'. "
        + ("Einwilligung erreicht." if einw >= 70 else "Keine verbindliche Einwilligung.")
    )

    return CallScore(
        case_id=ct.case_id,
        transcript_id=ct.transcript_id,
        dims=dims,
        einwand_typ=einwand_typ,
        overall_risk=overall,
        recommended_path=path,
        summary=summary,
    )


# ──────────────────────────── LLM-Pfad (mit Key) ────────────────────────────

def _llm_score(ct: CallTranscript) -> Optional[CallScore]:
    """EIN llm_client.complete_json-Call (Mimo 2.5 Pro via opencode).

    Liefert ALLE SCORE_DIMS + einwand_typ + overall_risk + recommended_path +
    summary in EINEM JSON (nicht pro Dim). System-Prompt = Basis + Anker-Bank
    als Kalibrierung. Robust geparst zu CallScore. None bei jedem Fehler ->
    Aufrufer faellt auf Heuristik zurueck.
    """
    if llm_client is None:
        return None

    user_prompt = (
        "## Anruf-Transkript (vollstaendig)\n\n```\n"
        + _render_transcript(ct)
        + "\n```\n\n---\n\nBewerte dieses Transkript gemaess Anweisung. Antworte NUR mit JSON."
    )

    try:
        obj = llm_client.complete_json(_build_system_text(), user_prompt)
    except Exception:
        return None
    if not isinstance(obj, dict):
        return None
    try:
        return _score_from_json(obj, ct)
    except Exception:
        return None


# ──────────────────────────── Public API ────────────────────────────

def score_transcript(transcript: Union[dict, CallTranscript],
                     force_heuristic: bool = False) -> CallScore:
    """Bewertet ein vollstaendiges Transkript -> CallScore.

    LLM ZUERST: ist ``settings.llm_enabled`` (Mimo 2.5 Pro via opencode), laeuft
    EIN ``llm_client.complete_json``-Call (System-Prompt + Anker-Bank als
    Kalibrierung, ALLE Dims + einwand_typ + overall_risk + recommended_path +
    summary in einem JSON, robust geparst). NUR wenn der LLM-Weg None liefert
    (Modul fehlt, Timeout, Parse-Fehler), wird transparent auf die
    deterministische Heuristik zurueckgefallen. Diese Funktion crasht NIE.

    force_heuristic=True erzwingt den deterministischen, INSTANT-Pfad ohne LLM —
    fuer den Echtzeit-Loop (RTC), wo ein 20-40s-Mimo-Score pro Turn untragbar ist.
    Die Steuerung (Signal->Graph) bleibt identisch, nur ohne LLM-Latenz.
    """
    ct = _coerce_transcript(transcript)

    # LLM ZUERST (Mimo 2.5 Pro via opencode), wenn der LLM-Weg aktiv ist —
    # ausser der Aufrufer erzwingt den Heuristik-Pfad (Echtzeit).
    if not force_heuristic and getattr(settings, "llm_enabled", False) and llm_client is not None:
        result = _llm_score(ct)
        if result is not None:
            return result
        # Fallback: degradiere sauber statt zu crashen.

    return _heuristic_score(ct)


def signal_from_score(
    score: CallScore,
    time_in_call_s: float,
    last_intent: str,
) -> LiveSignal:
    """Mappt einen CallScore auf ein LiveSignal fuer den Strategie-Graph.

    - ``intent``: bevorzugt ein aus dem Einwand-Typ abgeleiteter Intent, sonst
      der uebergebene ``last_intent`` (z.B. der zuletzt erkannte Sprecher-Intent).
    - ``sentiment_score``: aus Kooperation minus Eskalationsrisiko (0..1).
    - ``talk_ratio``: heuristisch aus Kooperation (kooperativere Gegenseite redet mehr).
    - ``extra``: alle Dim-Scores + einwand_typ + overall_risk + identifikations_konfidenz,
      damit der Graph (gate_ok / match) darauf zugreifen kann.
    """
    dim_map = {d.dim: d.score for d in score.dims}
    koop = dim_map.get("sachbearbeiter_kooperation", 50)
    esk = dim_map.get("eskalations_risiko", 0)
    ident = dim_map.get("identifikations_konfidenz", 0)

    # Einwand-Typ -> Intent (passt zu den Strategie-Graph-Boosts in ARCHITECTURE.md §5).
    einwand_intent = {
        "vollmacht": "vollmacht",
        "nur_schriftlich": "nur_schriftlich",
        "datenschutz": "datenschutz",
        "identitaet_unklar": "identitaet_unklar",
        "zustaendigkeit": "zustaendigkeit",
        "grundsaetzliche_ablehnung": "ablehnung",
        "keiner": "",
    }
    intent = einwand_intent.get(score.einwand_typ, "") or (last_intent or "")

    sentiment = max(0.0, min(1.0, (koop - esk + 100) / 200.0))
    talk_ratio = max(0.0, min(1.0, koop / 100.0))

    return LiveSignal(
        intent=intent,
        sentiment_score=sentiment,
        talk_ratio=talk_ratio,
        time_in_call_s=float(time_in_call_s),
        extra={
            "einwand_typ": score.einwand_typ,
            "overall_risk": score.overall_risk,
            "identifikations_konfidenz": ident,
            "sachbearbeiter_kooperation": koop,
            "eskalations_risiko": esk,
            "rechtsgrundlage_staerke": dim_map.get("rechtsgrundlage_staerke", 0),
            "einwilligung_erhalten": dim_map.get("einwilligung_erhalten", 0),
            "recommended_path": list(score.recommended_path),
        },
    )
