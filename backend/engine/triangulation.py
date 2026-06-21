"""VoltVoice — Triangulation (Modul A).

Deterministische Identifikation von Marktlokation (MaLo) bzw. Kunde aus telefonisch
genannten Stammdaten, wenn der elektronische MaLuIdent-/GPKE-Weg scheitert.

Spec: docs/extract/05_domain_legal.md §b. Konfidenz-Logik A/B/C/REJECT exakt nach Spec.

Fuzzy-Matching:
  - Namen        : Jaro-Winkler-Aehnlichkeit (rapidfuzz.distance.JaroWinkler)
  - Strasse/Ort  : Levenshtein-basierte normierte Aehnlichkeit (rapidfuzz.distance.Levenshtein)
Ist rapidfuzz nicht installiert, wird auf difflib.SequenceMatcher zurueckgefallen
(deterministisch, keine externen Keys noetig). Das Modul crasht nie an fehlenden Deps.

Rechtlicher Rahmen: Demo-Niveau, kein Rechtsrat.
"""
from __future__ import annotations

from typing import Optional

# ──────────────────────────── Geteilte Kontrakte ────────────────────────────
# Importkonvention wie in engine/store.py: cwd=backend -> `import models`,
# sonst `from backend import models`.
try:  # pragma: no cover - importpfad-abhaengig
    import models as _models  # type: ignore
except ModuleNotFoundError:  # pragma: no cover
    from backend import models as _models  # type: ignore

TriangulationInput = _models.TriangulationInput
TriangulationResult = _models.TriangulationResult
FieldMatch = _models.FieldMatch
ConfidenceLevel = _models.ConfidenceLevel
Address = _models.Address


# ──────────────────────────── Fuzzy-Backend ────────────────────────────

try:  # rapidfuzz optional
    from rapidfuzz.distance import JaroWinkler as _JaroWinkler  # type: ignore
    from rapidfuzz.distance import Levenshtein as _Levenshtein  # type: ignore

    _HAS_RAPIDFUZZ = True

    def _jaro_winkler(a: str, b: str) -> float:
        return float(_JaroWinkler.normalized_similarity(a, b))

    def _levenshtein_sim(a: str, b: str) -> float:
        """Levenshtein-normalisierte Aehnlichkeit in [0,1]."""
        return float(_Levenshtein.normalized_similarity(a, b))

    def _levenshtein_dist(a: str, b: str) -> int:
        return int(_Levenshtein.distance(a, b))

except ImportError:  # difflib-Fallback (deterministisch, ohne externe Deps)
    import difflib

    _HAS_RAPIDFUZZ = False

    def _jaro_winkler(a: str, b: str) -> float:
        # difflib hat kein Jaro-Winkler; SequenceMatcher.ratio ist eine
        # deterministische, hinreichend monotone Ersatzmetrik fuer die Demo.
        return difflib.SequenceMatcher(None, a, b).ratio()

    def _levenshtein_sim(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

    def _levenshtein_dist(a: str, b: str) -> int:
        # Echte Edit-Distanz via klassischer DP (ohne externe Lib).
        if a == b:
            return 0
        la, lb = len(a), len(b)
        if la == 0:
            return lb
        if lb == 0:
            return la
        prev = list(range(lb + 1))
        for i, ca in enumerate(a, start=1):
            cur = [i] + [0] * lb
            for j, cb in enumerate(b, start=1):
                cost = 0 if ca == cb else 1
                cur[j] = min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + cost)
            prev = cur
        return prev[lb]


FUZZY_BACKEND = "rapidfuzz" if _HAS_RAPIDFUZZ else "difflib"

# Schwellen (Spec §b)
_NAME_A = 0.85   # Adresse vollst. + Name fuzzy >= 0.85 -> A
_NAME_B = 0.75   # Adresse + Name fuzzy >= 0.75 -> B ; < 0.75 -> C
_STREET_OK = 0.80  # Strasse/Ort gilt als uebereinstimmend ab dieser Aehnlichkeit
_LEV_OK = 2        # Levenshtein-Distanz <= 2 bei Strasse/Ort: akzeptabel (Spec)


# ──────────────────────────── Normalisierung ────────────────────────────

def _norm(s: Optional[str]) -> str:
    if not s:
        return ""
    s = s.strip().lower()
    repl = {"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"}
    for k, v in repl.items():
        s = s.replace(k, v)
    # Mehrfach-Whitespace und gaengige Strassen-Abkuerzungen vereinheitlichen
    s = " ".join(s.split())
    s = s.replace("str.", "strasse").replace("str ", "strasse ")
    return s


def _digits(s: Optional[str]) -> str:
    return "".join(ch for ch in (s or "") if ch.isdigit())


def _alnum(s: Optional[str]) -> str:
    return "".join(ch for ch in (s or "").lower() if ch.isalnum())


# ──────────────────────────── Feld-Vergleiche ────────────────────────────

def _name_match(provided: str, candidate: str) -> float:
    a, b = _norm(provided), _norm(candidate)
    if not a or not b:
        return 0.0
    return round(_jaro_winkler(a, b), 4)


def _street_match(provided: str, candidate: str) -> tuple[float, int]:
    a, b = _norm(provided), _norm(candidate)
    if not a or not b:
        return 0.0, 99
    return round(_levenshtein_sim(a, b), 4), _levenshtein_dist(a, b)


def _city_match(provided: str, candidate: str) -> tuple[float, int]:
    return _street_match(provided, candidate)


def _exact(a: Optional[str], b: Optional[str]) -> bool:
    return bool(a) and bool(b) and _alnum(a) == _alnum(b)


def _address_provided(addr: Optional[Address]) -> bool:
    """Vollstaendige Adresse = Strasse, Hausnr, PLZ, Ort vorhanden (Spec Pflichtfelder)."""
    if addr is None:
        return False
    return bool(addr.street and addr.house_no and addr.zip and addr.city)


def _address_components_match(
    inp_addr: Optional[Address], cand_addr: Optional[Address]
) -> tuple[bool, float, list[FieldMatch]]:
    """Vergleicht die Adresskomponenten. Liefert (vollstaendig_bestaetigt, score, fieldmatches).

    vollstaendig_bestaetigt = Strasse(+Hausnr) fuzzy ok UND PLZ exakt UND Ort fuzzy ok.
    PLZ + Hausnummer exakt verstaerken die Konfidenz (Spec).
    """
    fms: list[FieldMatch] = []
    if inp_addr is None or cand_addr is None:
        return False, 0.0, fms

    # Strasse + Hausnummer kombiniert vergleichen
    prov_street = " ".join(p for p in [inp_addr.street, inp_addr.house_no] if p).strip()
    cand_street = " ".join(p for p in [cand_addr.street, cand_addr.house_no] if p).strip()
    st_sim, st_dist = _street_match(prov_street, cand_street)
    st_ok = bool(prov_street) and bool(cand_street) and (st_sim >= _STREET_OK or st_dist <= _LEV_OK)
    fms.append(FieldMatch(
        field="address.street",
        provided=prov_street or None,
        matched_value=cand_street or None,
        similarity=st_sim,
        ok=st_ok,
    ))

    # PLZ exakt
    zip_ok = _exact(inp_addr.zip, cand_addr.zip)
    fms.append(FieldMatch(
        field="address.zip",
        provided=inp_addr.zip or None,
        matched_value=cand_addr.zip or None,
        similarity=1.0 if zip_ok else 0.0,
        ok=zip_ok,
    ))

    # Ort fuzzy
    city_sim, city_dist = _city_match(inp_addr.city, cand_addr.city)
    city_ok = bool(inp_addr.city) and bool(cand_addr.city) and (city_sim >= _STREET_OK or city_dist <= _LEV_OK)
    fms.append(FieldMatch(
        field="address.city",
        provided=inp_addr.city or None,
        matched_value=cand_addr.city or None,
        similarity=city_sim,
        ok=city_ok,
    ))

    full_ok = st_ok and zip_ok and city_ok
    # Adress-Score: Mittel der drei Komponenten
    addr_score = round((st_sim + (1.0 if zip_ok else 0.0) + city_sim) / 3.0, 4)
    return full_ok, addr_score, fms


def _get_addr(rec) -> Optional[Address]:
    a = getattr(rec, "address", None)
    return a if isinstance(a, Address) else (a if a is not None else None)


def _get(rec, attr) -> Optional[str]:
    return getattr(rec, attr, None)


# ──────────────────────────── Kandidaten-Bewertung ────────────────────────────

class _Eval:
    """Bewertung eines Kandidaten gegen die Eingabe."""

    __slots__ = (
        "record", "kind", "malo_id_match", "meter_match",
        "name_sim", "addr_full", "addr_score", "field_matches",
        "agg_score", "fields_present",
    )

    def __init__(self, record, kind: str):
        self.record = record
        self.kind = kind
        self.malo_id_match = False
        self.meter_match = False
        self.name_sim = 0.0
        self.addr_full = False
        self.addr_score = 0.0
        self.field_matches: list[FieldMatch] = []
        self.agg_score = 0.0
        self.fields_present = 0


def _evaluate(inp: TriangulationInput, record, kind: str) -> _Eval:
    ev = _Eval(record, kind)
    fms: list[FieldMatch] = []

    # MaLo-ID
    rec_malo = _get(record, "malo_id")
    if inp.malo_id and rec_malo:
        ev.malo_id_match = _exact(inp.malo_id, rec_malo)
        fms.append(FieldMatch(
            field="malo_id", provided=inp.malo_id, matched_value=rec_malo,
            similarity=1.0 if ev.malo_id_match else 0.0, ok=ev.malo_id_match,
        ))

    # Zaehlernummer
    rec_meter = _get(record, "meter_number")
    if inp.meter_number and rec_meter:
        ev.meter_match = _exact(inp.meter_number, rec_meter)
        fms.append(FieldMatch(
            field="meter_number", provided=inp.meter_number, matched_value=rec_meter,
            similarity=1.0 if ev.meter_match else 0.0, ok=ev.meter_match,
        ))

    # Name
    rec_name = _get(record, "name")
    if inp.name and rec_name:
        ev.name_sim = _name_match(inp.name, rec_name)
        fms.append(FieldMatch(
            field="name", provided=inp.name, matched_value=rec_name,
            similarity=ev.name_sim, ok=ev.name_sim >= _NAME_B,
        ))

    # Adresse
    cand_addr = _get_addr(record)
    if inp.address is not None and cand_addr is not None:
        full_ok, addr_score, addr_fms = _address_components_match(inp.address, cand_addr)
        ev.addr_full = full_ok and _address_provided(inp.address)
        ev.addr_score = addr_score
        fms.extend(addr_fms)

    # Vertragskontonummer (nur bei Kunden-Records vorhanden)
    rec_acct = _get(record, "contract_account")
    if inp.contract_account and rec_acct:
        acct_ok = _exact(inp.contract_account, rec_acct)
        fms.append(FieldMatch(
            field="contract_account", provided=inp.contract_account, matched_value=rec_acct,
            similarity=1.0 if acct_ok else 0.0, ok=acct_ok,
        ))

    ev.field_matches = fms
    ev.fields_present = sum(1 for fm in fms if fm.ok)

    # Aggregat-Score: gewichtete, deterministische Summe in [0,1]
    parts: list[float] = []
    if ev.malo_id_match:
        parts.append(1.0)
    if ev.meter_match:
        parts.append(1.0)
    if inp.name and rec_name:
        parts.append(ev.name_sim)
    if inp.address is not None and cand_addr is not None:
        parts.append(ev.addr_score)
    ev.agg_score = round(sum(parts) / len(parts), 4) if parts else 0.0
    return ev


# ──────────────────────────── Konfidenz-Klassifikation ────────────────────────────

def _classify(inp: TriangulationInput, ev: _Eval) -> tuple[ConfidenceLevel, str, str]:
    """Konfidenz-Level A/B/C/REJECT exakt nach Spec §b.

    Liefert (level, recommended_action, reasoning).
    """
    matched_count = ev.fields_present
    addr_full = ev.addr_full
    name_sim = ev.name_sim
    has_name = bool(inp.name and _get(ev.record, "name"))

    # ── ABLEHNUNG: < 2 uebereinstimmende Felder ──
    if matched_count < 2:
        return (
            ConfidenceLevel.REJECT,
            "eskalation_mensch",
            f"Weniger als 2 uebereinstimmende Felder ({matched_count}) — kein Matching moeglich.",
        )

    # ── Widerspruch zwischen genannten Feldern -> C ──
    # Widerspruch: ein hartes Feld (MaLo/Zaehler) wurde genannt, passt aber NICHT zum
    # Kandidaten, obwohl andere Felder passen.
    contradiction = False
    contra_detail = ""
    if inp.malo_id and _get(ev.record, "malo_id") and not ev.malo_id_match:
        contradiction = True
        contra_detail = "genannte MaLo-ID passt nicht zum sonst uebereinstimmenden Datensatz"
    elif inp.meter_number and _get(ev.record, "meter_number") and not ev.meter_match:
        contradiction = True
        contra_detail = "genannte Zaehlernummer passt nicht zum sonst uebereinstimmenden Datensatz"
    if contradiction:
        return (
            ConfidenceLevel.C,
            "eskalation_mensch",
            f"Widerspruch zwischen genannten Feldern: {contra_detail}.",
        )

    # ── LEVEL A ──
    # A.1: MaLo-ID bekannt UND (Adresse ODER Zaehlernummer bestaetigt)
    if ev.malo_id_match and (addr_full or ev.meter_match):
        basis = "Adresse" if addr_full else "Zaehlernummer"
        return (
            ConfidenceLevel.A,
            "aktion_erlaubt",
            f"MaLo-ID bestaetigt und {basis} bestaetigt — eindeutig identifiziert.",
        )
    # A.2: Zaehlernummer + Adresse vollstaendig + Name fuzzy >= 0.85
    if ev.meter_match and addr_full and has_name and name_sim >= _NAME_A:
        return (
            ConfidenceLevel.A,
            "aktion_erlaubt",
            f"Zaehlernummer + vollstaendige Adresse + Name-Fuzzy {name_sim:.2f} >= {_NAME_A} — eindeutig.",
        )

    # ── LEVEL B ──
    # B.1: Adresse vollstaendig + Name fuzzy >= 0.75
    if addr_full and has_name and name_sim >= _NAME_B:
        return (
            ConfidenceLevel.B,
            "freigabe_oder_zusatzabfrage",
            f"Vollstaendige Adresse + Name-Fuzzy {name_sim:.2f} >= {_NAME_B} — wahrscheinlich, Freigabe noetig.",
        )
    # B.2: Adresse + Geburtsdatum + Zaehlernummer teilweise
    #   "teilweise" = mind. eines von {Zaehler-Teiltreffer, Adresse} plus Geburtsdatum-Beleg.
    if inp.birthdate and addr_full and (ev.meter_match or ev.malo_id_match):
        return (
            ConfidenceLevel.B,
            "freigabe_oder_zusatzabfrage",
            "Vollstaendige Adresse + Geburtsdatum + Zaehler/MaLo teilweise — wahrscheinlich.",
        )

    # ── LEVEL C ──
    # C.1: Fuzzy-match Name < 0.75 (bei vorhandenem Namensvergleich)
    if has_name and 0.0 < name_sim < _NAME_B:
        return (
            ConfidenceLevel.C,
            "eskalation_mensch",
            f"Name-Fuzzy {name_sim:.2f} < {_NAME_B} — unsicher, Eskalation zu Mensch.",
        )
    # C.2: Nur Name + Adresse ohne Zaehlernummer/MaLo
    if has_name and (addr_full or ev.addr_score > 0.0) and not ev.meter_match and not ev.malo_id_match:
        return (
            ConfidenceLevel.C,
            "eskalation_mensch",
            "Nur Name + Adresse ohne Zaehlernummer/MaLo-ID — unsicher, Eskalation zu Mensch.",
        )

    # ── Auffangfall: >=2 Felder passen, aber keine A/B-Kombination erfuellt -> C ──
    return (
        ConfidenceLevel.C,
        "eskalation_mensch",
        f"{matched_count} Felder passen, aber keine eindeutige A/B-Kombination — unsicher.",
    )


# ──────────────────────────── Oeffentliche API ────────────────────────────

# Rangordnung der Konfidenz-Level fuer Kandidatenwahl (A am besten)
_LEVEL_RANK = {
    ConfidenceLevel.A: 3,
    ConfidenceLevel.B: 2,
    ConfidenceLevel.C: 1,
    ConfidenceLevel.REJECT: 0,
}


def triangulate(inp: TriangulationInput, malu: list, customers: list) -> TriangulationResult:
    """Deterministische Triangulation telefonisch genannter Stammdaten.

    Args:
        inp:       genannte Felder (MaLo, Zaehler, Name, Geburtsdatum, Adresse, Vertragskonto).
        malu:      Liste von MaLuRecord (Marktlokationen beim NB) — als pydantic-Modell ODER dict.
        customers: Liste von CustomerRecord (wechselwillige Kunden) — als pydantic-Modell ODER dict.

    Returns:
        TriangulationResult mit confidence_level A/B/C/REJECT (Spec 05 §b), score,
        matched_fields, malo_id (best match), candidate_count, recommended_action, reasoning.

    Crasht nie: leere Listen / fehlende Felder -> REJECT mit Begruendung. Rechtsaussagen
    in nachgelagerten Modulen sind Demo-Niveau, kein Rechtsrat.
    """
    malu_records = [_coerce_malu(r) for r in (malu or [])]
    customer_records = [_coerce_customer(r) for r in (customers or [])]

    # 0 Treffer / keine Datenbasis -> REJECT
    candidate_total = len(malu_records) + len(customer_records)

    # Mindestanforderung: mind. 2 nicht-leere Eingabefelder, sonst kann nie >=2 matchen.
    provided_fields = _count_provided(inp)

    evaluations: list[tuple[_Eval, ConfidenceLevel, str, str]] = []
    for rec in malu_records:
        ev = _evaluate(inp, rec, "malu")
        level, action, reason = _classify(inp, ev)
        evaluations.append((ev, level, action, reason))
    for rec in customer_records:
        ev = _evaluate(inp, rec, "customer")
        level, action, reason = _classify(inp, ev)
        evaluations.append((ev, level, action, reason))

    if not evaluations:
        return TriangulationResult(
            confidence_level=ConfidenceLevel.REJECT,
            score=0.0,
            matched_fields=[],
            malo_id=None,
            candidate_count=0,
            recommended_action="eskalation_mensch",
            reasoning="Keine Stammdaten-Kandidaten (MaLu-/Kundenliste leer) — Adresse ergibt 0 Treffer.",
        )

    # Bestkandidat: hoechstes Level, dann hoechster Aggregat-Score, dann meiste Felder.
    def _key(t):
        ev, level, _a, _r = t
        return (_LEVEL_RANK[level], ev.agg_score, ev.fields_present)

    best_ev, best_level, best_action, best_reason = max(evaluations, key=_key)

    # candidate_count = Anzahl plausibler, DISTINKTER Kandidaten (gleiche Identitaet ueber
    # MaLu- und Kundenliste zaehlt nur einmal).
    plausible_ids = {
        _identity_key(ev.record)
        for ev, _lvl, _a, _r in evaluations
        if ev.fields_present >= 2 or ev.malo_id_match or ev.meter_match
    }
    candidate_count = len(plausible_ids)

    # Mehrdeutigkeit: mehrere A-Kandidaten MIT VERSCHIEDENER Identitaet -> C absenken
    # (Spec: eindeutige Zuordnung noetig). Dieselbe Identitaet kann sowohl als
    # MaLuRecord (NB) als auch als CustomerRecord vorkommen — das ist KEIN Widerspruch.
    # Identitaetsschluessel = malo_id, sonst (meter_number, name, zip) als Fallback.
    a_candidates = [t for t in evaluations if t[1] == ConfidenceLevel.A]
    distinct_ids = {_identity_key(ev.record) for ev, _l, _a, _r in a_candidates}
    if best_level == ConfidenceLevel.A and len(distinct_ids) > 1:
        best_level = ConfidenceLevel.C
        best_action = "eskalation_mensch"
        best_reason = (
            f"{len(distinct_ids)} verschiedene gleich starke Treffer (Mehrdeutigkeit) — keine "
            "eindeutige Zuordnung moeglich, Eskalation zu Mensch."
        )

    # Wenn Eingabe selbst < 2 Felder hat, ist REJECT unabhaengig vom Bestkandidaten korrekt.
    if provided_fields < 2 and best_level != ConfidenceLevel.REJECT:
        best_level = ConfidenceLevel.REJECT
        best_action = "eskalation_mensch"
        best_reason = (
            f"Eingabe enthaelt nur {provided_fields} verwertbares Feld — Mindestanforderung "
            "(>= 2 Felder) nicht erfuellt."
        )

    malo_id = _get(best_ev.record, "malo_id")

    return TriangulationResult(
        confidence_level=best_level,
        score=best_ev.agg_score,
        matched_fields=best_ev.field_matches,
        malo_id=malo_id,
        candidate_count=candidate_count,
        recommended_action=best_action,
        reasoning=best_reason,
    )


# ──────────────────────────── Eingabe-Hilfen ────────────────────────────

def _identity_key(rec) -> str:
    """Stabiler Identitaetsschluessel eines Kandidaten ueber MaLu-/Kundenlisten hinweg.

    MaLo-ID ist eindeutig und unveraenderlich (Spec). Fehlt sie, dient eine Kombination
    aus Zaehlernummer / Name / PLZ als Ersatzschluessel.
    """
    malo = _alnum(_get(rec, "malo_id"))
    if malo:
        return f"malo:{malo}"
    meter = _alnum(_get(rec, "meter_number"))
    if meter:
        return f"meter:{meter}"
    addr = _get_addr(rec)
    zip_ = _alnum(addr.zip) if addr is not None else ""
    name = _norm(_get(rec, "name"))
    return f"nz:{name}|{zip_}|{id(rec) if not (name or zip_) else ''}"


def _count_provided(inp: TriangulationInput) -> int:
    n = 0
    if inp.malo_id:
        n += 1
    if inp.meter_number:
        n += 1
    if inp.name:
        n += 1
    if inp.birthdate:
        n += 1
    if inp.contract_account:
        n += 1
    if inp.address is not None and (
        inp.address.street or inp.address.zip or inp.address.city or inp.address.house_no
    ):
        n += 1
    return n


def _coerce_malu(rec):
    """Akzeptiert MaLuRecord-Modell oder dict; gibt ein Objekt mit Attributzugriff zurueck."""
    if isinstance(rec, dict):
        try:
            return _models.MaLuRecord(**rec)
        except Exception:
            return _DictView(rec)
    return rec


def _coerce_customer(rec):
    if isinstance(rec, dict):
        try:
            return _models.CustomerRecord(**rec)
        except Exception:
            return _DictView(rec)
    return rec


class _DictView:
    """Minimaler Attribut-Wrapper fuer rohe dicts, falls pydantic-Validierung scheitert."""

    __slots__ = ("_d",)

    def __init__(self, d: dict):
        self._d = d

    def __getattr__(self, item):
        val = self._d.get(item)
        if item == "address" and isinstance(val, dict):
            try:
                return Address(**val)
            except Exception:
                return None
        return val


__all__ = ["triangulate", "FUZZY_BACKEND"]
