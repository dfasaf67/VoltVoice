"""VoltVoice — Rechts-Entscheidungsgraph (Modul B).

Laedt `legal_rules.json` (R01–R17 aus Spec 05 §c) via `engine.store.get_legal_rules()`
und beantwortet `query_legal(topic, facts)` -> `LegalQueryResult` (Kontrakt aus models.py).

Vorgehen:
  1. Stichwort/Tag-Matching auf `topic` waehlt eine Start-Regel.
  2. Traversierung entlang `rule.edges`, gesteuert durch `facts` (Gates) — gibt es
     keine passende Fakten-Antwort, wird der erste/„positive" Default-Zweig genommen.
  3. Sammeln von Normen + Zitaten, Bauen deutscher `talking_points` (je 1 Satz: was der
     Agent SAGEN kann) sowie `claim` + `summary`.

Zusaetzlich `legal_as_graph()` -> dict(nodes/edges) fuer die Viz.

WICHTIG: Rechtsaussagen sind Demo-Niveau, KEIN Rechtsrat. Ohne externe API-Keys oder
Datendateien degradiert das Modul sauber (leerer/heuristischer Fallback, nie Crash).
"""
from __future__ import annotations

from typing import Optional

# Geteilte Kontrakte (models.py). Tolerant importieren — falls Importpfad abweicht,
# faellt das Modul auf ein internes Leichtgewichts-Surrogat zurueck (nie Crash).
try:  # pragma: no cover - abhaengig vom Lauf-Kontext
    from models import LegalQueryResult  # type: ignore
except Exception:  # pragma: no cover
    try:
        from backend.models import LegalQueryResult  # type: ignore
    except Exception:  # pragma: no cover
        LegalQueryResult = None  # type: ignore

# Store (Datenquelle). Ebenfalls tolerant.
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


# ──────────────────────────── Quellen (Spec 05 §d) ────────────────────────────
# Zuordnung Norm-Stichwort -> (Kurzquelle, URL). Demo-Niveau, kein Rechtsrat.

_SOURCES: list[tuple[tuple[str, ...], str, str]] = [
    (("20a", "enwg"), "§ 20a EnWG Lieferantenwechsel", "https://dejure.org/gesetze/EnWG/20a.html"),
    (("312h",), "§ 312h BGB Kuendigung/Vollmacht", "https://dejure.org/gesetze/BGB/312h.html"),
    (("174",), "§ 174 BGB Zurueckweisung einseitiges RG", "https://dejure.org/gesetze/BGB/174.html"),
    (("164", "167", "165", "166"), "§§ 164-167 BGB Stellvertretung/Vollmacht",
     "https://rep.jurahilfe.de/wissen/vollmacht-167-i-bgb-zivilrecht--mv"),
    (("bk6-22-024", "maluident"), "BNetzA BK6-22-024 (GPKE/MaLuIdent)",
     "https://www.bundesnetzagentur.de/DE/Beschlusskammern/1_GZ/BK6-GZ/2022/BK6-22-024/Beschluss/BK6-22-024_Beschluss_vom_21_03_2024.pdf"),
    (("gpke", "bk6-24-174"), "BNetzA BK6-24-174 GPKE (gueltig ab 06.06.2025)",
     "https://www.bundesnetzagentur.de/DE/Beschlusskammern/BK06/BK6_83_Zug_Mess/831_gpke/gpke_node.html"),
    (("mitteilung nr. 65", "mitteilung 65", "mitteilung-65"), "GPKE Mitteilung Nr. 65 (Vollmacht)",
     "https://www.bundesnetzagentur.de/DE/Beschlusskammern/BK06/BK6_81_GPKE_GeLi/Mitteilung_Nr_65/Mitteilung_Nr_65_GPKE_Geli_Gas_Inhalt.html"),
    (("art. 32", "art 32", "datensicherheit"), "DSGVO Art. 32 (Authentifizierung Callcenter)",
     "https://datenschutz-agentur.de/blog/authentifizierung-bei-call-centern/"),
    (("art. 6", "art 6"), "DSGVO Art. 6 Abs. 1 lit. b/c (Datenherausgabe Energie)",
     "https://datenschutz-agentur.de/blog/umgang-mit-adressdaten-bei-energieversorgern/"),
    (("280",), "§§ 280 ff. BGB (Schadensersatz)", "https://dejure.org/gesetze/BGB/280.html"),
    (("677", "goa", "geschaeftsfuehrung ohne auftrag"), "§§ 677 ff. BGB (GoA)",
     "https://dejure.org/gesetze/BGB/677.html"),
    (("126b", "textform"), "§ 126b BGB (Textform)", "https://dejure.org/gesetze/BGB/126b.html"),
    (("14 enwg", "§ 14"), "§ 14 EnWG (Netz-Kooperationspflicht)",
     "https://dejure.org/gesetze/EnWG/14.html"),
]

_DISCLAIMER = "Hinweis: Demo-Niveau, kein Rechtsrat."


# ──────────────────────────── Topic-Routing ────────────────────────────
# Stichwort/Tag -> bevorzugte Start-Regel. Reihenfolge = Prioritaet bei Mehrfach-Treffern.

_TOPIC_KEYWORDS: dict[str, list[str]] = {
    "vollmacht": ["vollmacht", "bevollmaecht", "stellvertret", "namen des kunden", "dritter", "dritten"],
    "kuendigung": ["kuendig", "kündig", "kundigung", "kündigung", "abmeldung", "vertrag beenden"],
    "identifikation": ["identif", "triangul", "stammdaten", "maluident", "malo", "zaehler", "zähler"],
    "auskunft": ["auskunft", "datenherausgabe", "datenschutz", "dsgvo", "authentif", "pin", "geheimnis"],
    "frist": ["frist", "24h", "verzug", "schadensersatz", "termin", "drei wochen", "3 wochen"],
    "bestaetigung": ["bestaetig", "bestätig", "wechsel", "lieferantenwechsel", "anmeldung"],
}

# Start-Regel je Topic (Einstieg in den Graphen).
_TOPIC_START: dict[str, str] = {
    "vollmacht": "R07",
    "kuendigung": "R17",
    "identifikation": "R05",
    "auskunft": "R16",
    "frist": "R02",
    "bestaetigung": "R01",
}

# Wenn nichts matcht: sinnvoller Default-Einstieg.
_DEFAULT_START = "R01"
_DEFAULT_TOPIC = "bestaetigung"

# Reihenfolge bevorzugter („positiver") Gate-Zweige, wenn `facts` keine Antwort liefert.
_PREFERRED_EDGE_ORDER = [
    "next", "ja", "ab", "textform", "muendlich", "nein", "keine", "c",
]

# Maximale Traversierungstiefe (Zyklen-Schutz, kleiner Graph).
_MAX_HOPS = 8


# ──────────────────────────── Hilfen ────────────────────────────


def _load_rules() -> dict[str, dict]:
    """Laedt alle Regeln als {rule_id: rule_dict}. Tolerant: fehlt Store/Datei -> {}."""
    rules: list[dict] = []
    if _store is not None:
        try:
            rules = _store.get_legal_rules() or []
        except Exception:
            rules = []
    out: dict[str, dict] = {}
    for r in rules:
        if isinstance(r, dict) and r.get("rule_id"):
            out[str(r["rule_id"])] = r
    return out


def _classify_topic(topic: str) -> str:
    """Mappt freien Topic-Text auf einen kanonischen Topic-Schluessel."""
    t = (topic or "").lower()
    # Direkter Schluessel-Treffer
    if t in _TOPIC_KEYWORDS:
        return t
    best: Optional[str] = None
    best_hits = 0
    for key, kws in _TOPIC_KEYWORDS.items():
        hits = sum(1 for kw in kws if kw in t)
        if hits > best_hits:
            best_hits = hits
            best = key
    return best if best else _DEFAULT_TOPIC


def _start_rule(topic_key: str, rules: dict[str, dict]) -> Optional[str]:
    rid = _TOPIC_START.get(topic_key, _DEFAULT_START)
    if rid in rules:
        return rid
    # Fallback: irgendeine vorhandene Regel mit passendem Tag.
    for rid2, r in rules.items():
        tags = [str(x).lower() for x in (r.get("tags") or [])]
        if topic_key in tags or any(topic_key in t for t in tags):
            return rid2
    # Letzter Ausweg: erste Regel ueberhaupt.
    return next(iter(rules), None)


def _norm_str(v) -> str:
    return "" if v is None else str(v)


def _pick_edge(rule: dict, facts: Optional[dict]) -> Optional[str]:
    """Waehlt die naechste rule_id anhand des Gates und der `facts`.

    facts darf das Gate direkt beantworten via Schluesseln wie
    {"vollmacht": "textform"} / {"frist_abgelaufen": True} / {"R11": "ja"} etc.
    Ohne passende Fakten wird der bevorzugte (positive) Default-Zweig genommen.
    """
    edges: dict = rule.get("edges") or {}
    if not edges:
        return None
    rid = str(rule.get("rule_id", ""))

    if facts:
        # 1) Direkte Antwort per rule_id-Schluessel: facts["R07"] = "textform"
        ans = facts.get(rid)
        if isinstance(ans, str) and ans.lower() in {k.lower(): k for k in edges}:
            return edges[{k.lower(): k for k in edges}[ans.lower()]]
        # 2) Antwort per Edge-Label direkt: facts["textform"] truthy
        for label, target in edges.items():
            if label in facts:
                val = facts[label]
                if isinstance(val, bool):
                    if val:
                        return target
                elif val not in (None, "", False):
                    return target
        # 3) Heuristische Gate-Antworten aus typischen Fakten-Feldern.
        target = _heuristic_gate(rid, edges, facts)
        if target:
            return target

    # 4) Default: bevorzugter positiver Zweig.
    for pref in _PREFERRED_EDGE_ORDER:
        if pref in edges:
            return edges[pref]
    # Sonst: irgendeine Kante (deterministisch erste).
    return next(iter(edges.values()), None)


def _heuristic_gate(rid: str, edges: dict, facts: dict) -> Optional[str]:
    """Mappt bekannte Fakten-Felder auf Gate-Zweige (Demo-Heuristik)."""
    def has(*keys) -> Optional[object]:
        for k in keys:
            if k in facts:
                return facts[k]
        return None

    # R02: Frist abgelaufen?
    if rid == "R02":
        v = has("frist_abgelaufen", "verzug", "fristverletzung")
        if v is True:
            return edges.get("ja")
        if v is False:
            return edges.get("nein")
    # R04/R05: Konfidenz/Identifikation
    if rid in ("R04", "R05"):
        conf = has("konfidenz", "confidence", "confidence_level")
        if isinstance(conf, str):
            c = conf.upper()
            if rid == "R05":
                if c in ("A", "B"):
                    return edges.get("ab")
                if c in ("C", "REJECT"):
                    return edges.get("c")
            if rid == "R04":
                if c in ("A", "B"):
                    return edges.get("ja")
                if c in ("C", "REJECT"):
                    return edges.get("nein")
    # R07: Vollmacht-Form
    if rid == "R07":
        form = has("vollmacht_form", "vollmacht")
        if isinstance(form, str):
            f = form.lower()
            if f in ("textform", "schriftlich", "text"):
                return edges.get("textform")
            if f in ("muendlich", "mündlich", "mundlich"):
                return edges.get("muendlich")
            if f in ("none", "keine", "no", ""):
                return edges.get("keine")
    # R08/R11: Urkunde vorlegbar / nachgereicht?
    if rid in ("R08", "R11"):
        v = has("urkunde_vorlegbar", "urkunde", "vollmachtsurkunde", "nachgereicht")
        if v is True:
            return edges.get("ja")
        if v is False:
            return edges.get("nein")
    # R09: Gegenpartei verlangt Nachweis?
    if rid == "R09":
        v = has("nachweis_verlangt", "verlangt_nachweis")
        if v is True:
            return edges.get("ja")
        if v is False:
            return edges.get("nein")
    # R16: Authentifizierung ausreichend (Geheimnis vorhanden)?
    if rid == "R16":
        v = has("authentifizierung_ok", "geheimnis", "pin", "passwort", "pin_secret")
        if v not in (None, False, "", "none"):
            return edges.get("ja")
        if v in (False, "none"):
            return edges.get("nein")
    return None


def _traverse(start: str, rules: dict[str, dict], facts: Optional[dict]) -> list[str]:
    """Folgt edges ab Startregel; Gates via facts. Zyklen-/Tiefen-geschuetzt."""
    path: list[str] = []
    seen: set[str] = set()
    cur: Optional[str] = start
    hops = 0
    while cur and cur in rules and cur not in seen and hops < _MAX_HOPS:
        path.append(cur)
        seen.add(cur)
        nxt = _pick_edge(rules[cur], facts)
        cur = nxt
        hops += 1
    return path


def _citations_for_norm(norm: str) -> list[str]:
    """Baut Zitate (Norm + Quelle/URL) fuer eine Norm-Zeichenkette."""
    n = (norm or "").lower()
    out: list[str] = []
    for keys, label, url in _SOURCES:
        if any(k in n for k in keys):
            out.append(f"{label} — {url}")
    return out


def _talking_point(rule: dict) -> str:
    """Ein deutscher Satz, den der Agent SAGEN kann (Demo-Niveau)."""
    norm = _norm_str(rule.get("norm")).split("(")[0].strip()
    result = _norm_str(rule.get("result")).strip()
    fact = _norm_str(rule.get("fact")).strip()
    if result:
        base = result
    elif fact:
        base = fact
    else:
        base = norm
    # In eine sprechbare Form bringen.
    base = base.rstrip(".")
    if norm:
        return f"Auf Grundlage von {norm}: {base}."
    return f"{base}."


# ──────────────────────────── Oeffentliche API ────────────────────────────


def query_legal(topic: str, facts: Optional[dict] = None):
    """Beantwortet eine Rechtsfrage entlang des Entscheidungsgraphen.

    Args:
        topic: freier Text/Stichwort (z.B. "vollmacht", "kuendigung",
            "identifikation", "auskunft", "frist", "bestaetigung").
        facts: optionale Fall-Fakten, die Gates beantworten
            (z.B. {"vollmacht_form": "textform", "konfidenz": "A"}).

    Returns:
        LegalQueryResult (aus models.py). Ohne Datendatei/Store: leeres,
        sauber gekennzeichnetes Ergebnis (kein Crash).
    """
    topic = topic or ""
    rules = _load_rules()

    # Degradierter Pfad: keine Regeln verfuegbar.
    if not rules:
        return _build_result(
            topic=topic,
            path=[],
            norms=[],
            claim="",
            summary=("Rechtsgraph nicht verfuegbar (keine legal_rules.json geladen). "
                     + _DISCLAIMER),
            talking_points=[_DISCLAIMER],
            citations=[],
            confidence="c",
        )

    topic_key = _classify_topic(topic)
    start = _start_rule(topic_key, rules)
    path = _traverse(start, rules, facts) if start else []

    norms: list[str] = []
    citations: list[str] = []
    talking_points: list[str] = []
    seen_cit: set[str] = set()
    for rid in path:
        r = rules[rid]
        norm = _norm_str(r.get("norm"))
        if norm and norm not in norms:
            norms.append(norm)
        for c in _citations_for_norm(norm):
            if c not in seen_cit:
                seen_cit.add(c)
                citations.append(c)
        tp = _talking_point(r)
        if tp and tp not in talking_points:
            talking_points.append(tp)

    # Anspruch (claim): das letzte konkrete RESULT im Pfad.
    claim = ""
    for rid in reversed(path):
        res = _norm_str(rules[rid].get("result")).strip()
        if res:
            claim = res
            break

    # Konfidenz-Label (a/b/c) — Demo-Heuristik anhand der Quellen-Lage.
    confidence = "b"
    if citations:
        confidence = "a" if len(citations) >= 2 else "b"
    else:
        confidence = "c"

    summary = _build_summary(topic_key, path, claim, rules)
    # Disclaimer immer als letzter Talking-Point.
    if _DISCLAIMER not in talking_points:
        talking_points.append(_DISCLAIMER)

    return _build_result(
        topic=topic,
        path=path,
        norms=norms,
        claim=claim,
        summary=summary,
        talking_points=talking_points,
        citations=citations,
        confidence=confidence,
    )


def _build_summary(topic_key: str, path: list[str], claim: str, rules: dict[str, dict]) -> str:
    if not path:
        return f"Kein Pfad fuer Thema '{topic_key}' gefunden. {_DISCLAIMER}"
    chain = " → ".join(path)
    lead = {
        "vollmacht": "Vollmacht/Stellvertretung",
        "kuendigung": "Kuendigung durch Dritten",
        "identifikation": "Identifikation/Triangulation",
        "auskunft": "Telefonauskunft/DSGVO",
        "frist": "Wechselfrist/Verzug",
        "bestaetigung": "Wechselbestaetigung",
    }.get(topic_key, topic_key)
    tail = f" Ergebnis: {claim}" if claim else ""
    return f"{lead} ({chain}).{tail} {_DISCLAIMER}"


def _build_result(*, topic, path, norms, claim, summary, talking_points, citations, confidence):
    """Konstruiert ein LegalQueryResult (pydantic) oder ein dict-Surrogat."""
    payload = dict(
        topic=topic,
        path=path,
        norms=norms,
        claim=claim,
        summary=summary,
        talking_points=talking_points,
        citations=citations,
        confidence=confidence,
    )
    if LegalQueryResult is not None:
        try:
            return LegalQueryResult(**payload)
        except Exception:
            pass
    return payload


def legal_as_graph() -> dict:
    """Liefert den Rechtsgraphen als {nodes, edges} fuer die Viz.

    Jeder Knoten ist eine Regel mit `type` in {norm, gate, result}:
      - hat die Regel ein `gate` -> type="gate"
      - sonst hat sie ein `result` -> type="result"
      - sonst (reine Norm-Weiterleitung) -> type="norm"
    Kanten kommen aus `rule.edges` (label = outcome). Ohne Daten: leere Listen.
    """
    rules = _load_rules()
    nodes: list[dict] = []
    edges: list[dict] = []
    for rid, r in rules.items():
        if r.get("gate"):
            ntype = "gate"
        elif _norm_str(r.get("result")).strip():
            ntype = "result"
        else:
            ntype = "norm"
        nodes.append({
            "id": rid,
            "type": ntype,
            "label": rid,
            "fact": _norm_str(r.get("fact")),
            "norm": _norm_str(r.get("norm")),
            "result": _norm_str(r.get("result")),
            "gate": _norm_str(r.get("gate")),
            "tags": list(r.get("tags") or []),
        })
        for label, target in (r.get("edges") or {}).items():
            edges.append({
                "id": f"{rid}->{target}:{label}",
                "source": rid,
                "target": str(target),
                "label": str(label),
            })
    return {"nodes": nodes, "edges": edges}
