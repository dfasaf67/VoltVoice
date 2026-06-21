"""VoltVoice — Synthetischer Datensatz-Generator (Modul H).

Erzeugt ALLE data/*.json-Dateien deterministisch (Seed=42). NUR STDLIB beim Lauf —
kein pydantic/anthropic-Import noetig. Die erzeugten dicts entsprechen exakt den
Kontrakten in backend/models.py (CustomerRecord, MaLuRecord, BDEWPartner, Case,
LegalRule, ...), werden aber als plain JSON geschrieben.

Lauf:  cd backend && python3 -m pipeline.synth_data
"""
from __future__ import annotations

import json
import os
import random
import time

random.seed(42)

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")

# ──────────────────────────── Hilfsfunktionen ────────────────────────────


def _write(name: str, obj) -> str:
    os.makedirs(DATA_DIR, exist_ok=True)
    path = os.path.join(DATA_DIR, name)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(obj, f, ensure_ascii=False, indent=2)
    return path


def _digits(n: int) -> str:
    return "".join(str(random.randint(0, 9)) for _ in range(n))


def _malo_id() -> str:
    # 11-stellig numerisch (erste Stelle nicht 0 fuer Realismus)
    return str(random.randint(1, 9)) + _digits(10)


def _melo_id() -> str:
    # 33-stellig (z.B. DE + 31 Ziffern)
    return "DE" + _digits(31)


def _bdew_code() -> str:
    # 13-stellig, beginnt mit 98 (DVGW/BDEW-Codenummer-Stil) oder 99
    return random.choice(["98", "99"]) + _digits(11)


# ──────────────────────────── (1) BDEW-Partner ────────────────────────────


def gen_bdew_partners() -> list[dict]:
    lieferanten = [
        "Stadtwerke München Energie GmbH",
        "EnBW Energie Baden-Württemberg AG",
        "E.ON Energie Deutschland GmbH",
        "Vattenfall Europe Sales GmbH",
        "RheinEnergie AG",
        "LichtBlick SE",
        "Naturstrom AG",
        "Yello Strom GmbH",
    ]
    netzbetreiber = [
        "Bayernwerk Netz GmbH",
        "Netze BW GmbH",
        "Stromnetz Hamburg GmbH",
        "Westnetz GmbH",
        "Mainova Netzdienste GmbH",
        "SWM Infrastruktur GmbH",
    ]
    partners: list[dict] = []
    for name in lieferanten:
        partners.append(
            {
                "bdew_code": _bdew_code(),
                "name": name,
                "role": "LF",
                "phone": "0" + _digits(random.choice([9, 10])),
                "email": "marktkommunikation@"
                + name.split()[0].lower().replace(".", "")
                + ".de",
            }
        )
    for name in netzbetreiber:
        partners.append(
            {
                "bdew_code": _bdew_code(),
                "name": name,
                "role": "NB",
                "phone": "0" + _digits(random.choice([9, 10])),
                "email": "netzservice@"
                + name.split()[0].lower().replace(".", "")
                + ".de",
            }
        )
    return partners


# ──────────────────────────── Adress-Bausteine ────────────────────────────

_STREETS = [
    ("Lindenstraße", "Berlin", "10115"),
    ("Goethestraße", "München", "80336"),
    ("Bahnhofstraße", "Hamburg", "20095"),
    ("Schillerstraße", "Köln", "50667"),
    ("Hauptstraße", "Stuttgart", "70173"),
    ("Gartenweg", "Frankfurt", "60311"),
    ("Mozartstraße", "Düsseldorf", "40213"),
    ("Am Mühlbach", "Leipzig", "04109"),
    ("Rosenweg", "Dresden", "01067"),
    ("Birkenallee", "Hannover", "30159"),
    ("Kirchgasse", "Nürnberg", "90402"),
    ("Sonnenstraße", "Bremen", "28195"),
]

_FIRST = [
    "Anna", "Lukas", "Maria", "Felix", "Sophie", "Jonas", "Laura", "Paul",
    "Emma", "Max", "Lena", "Tim", "Julia", "Niklas", "Sarah", "David",
    "Hannah", "Tobias", "Lea", "Florian", "Katrin", "Stefan", "Petra", "Markus",
    "Claudia",
]
_LAST = [
    "Müller", "Schmidt", "Schneider", "Fischer", "Weber", "Meyer", "Wagner",
    "Becker", "Hoffmann", "Schäfer", "Koch", "Bauer", "Richter", "Klein",
    "Wolf", "Neumann", "Schwarz", "Zimmermann", "Braun", "Krüger", "Hofmann",
    "Hartmann", "Lange", "Schmitt", "Werner",
]


def _address() -> dict:
    street, city, zip_ = random.choice(_STREETS)
    return {
        "street": street,
        "house_no": str(random.randint(1, 120))
        + random.choice(["", "", "a", "b"]),
        "zip": zip_,
        "city": city,
    }


def _name() -> str:
    return random.choice(_FIRST) + " " + random.choice(_LAST)


# ──────────────────────────── (2) MaLuIdent-Records ────────────────────────────


def gen_malu_records(nb_codes: list[str]) -> list[dict]:
    records: list[dict] = []
    for _ in range(40):
        records.append(
            {
                "malo_id": _malo_id(),
                "melo_id": _melo_id(),
                "address": _address(),
                "meter_number": "1ESY" + _digits(8),
                "name": _name(),
                "nb_code": random.choice(nb_codes),
                "energy_direction": "entnahme",
            }
        )
    return records


# ──────────────────────────── (3) Customer-Records ────────────────────────────


def gen_customers(malu: list[dict], lf_codes: list[str]) -> list[dict]:
    """25 Kunden. Einige konsistent zu malu (Triangulation findbar, Konfidenz A),
    einige absichtlich mehrdeutig/fehlend (Konfidenz B/C/REJECT-Demo)."""
    customers: list[dict] = []
    forms = ["textform", "textform", "muendlich", "none"]

    for i in range(25):
        cid = f"CUST-{1000 + i}"
        form = random.choice(forms)

        if i < 10:
            # Konsistent zu einem MaLu-Record -> eindeutige Triangulation (A)
            src = malu[i]
            name = src["name"]
            addr = dict(src["address"])
            malo_id = src["malo_id"]
            meter = src["meter_number"]
        elif i < 16:
            # Adresse passt zu MaLu, aber malo_id fehlt -> B-Kandidat
            src = malu[i]
            name = src["name"]
            addr = dict(src["address"])
            malo_id = None
            meter = src["meter_number"]
        elif i < 21:
            # Adresse passt, aber Name leicht abweichend (Tippfehler) -> B/C
            src = malu[i]
            name = src["name"].replace("ä", "ae").replace("ö", "oe") + "n"
            addr = dict(src["address"])
            malo_id = None
            meter = None
        else:
            # Keine Verknuepfung -> REJECT / C
            name = _name()
            addr = _address()
            malo_id = None
            meter = None

        customers.append(
            {
                "customer_id": cid,
                "name": name,
                "birthdate": f"{random.randint(1955, 2002)}-"
                f"{random.randint(1, 12):02d}-{random.randint(1, 28):02d}",
                "address": addr,
                "malo_id": malo_id,
                "meter_number": meter,
                "contract_account": "VK" + _digits(8),
                "old_supplier_code": random.choice(lf_codes),
                "new_supplier_code": random.choice(lf_codes),
                "email": name.lower()
                .replace(" ", ".")
                .replace("ä", "ae")
                .replace("ö", "oe")
                .replace("ü", "ue")
                .replace("ß", "ss")
                + "@example.de",
                "phone": "0" + _digits(10),
                "vollmacht_form": form,
                "vollmacht_ref": ("VM-" + _digits(6)) if form == "textform" else None,
                "pin_secret": _digits(4) if random.random() > 0.3 else None,
            }
        )
    return customers


# ──────────────────────────── (4) Cases ────────────────────────────


# Echte Nomos-Clearing-Faelle aus _reference/nomos-voice-agent/fixtures.json (CASE-A/B/C).
# Synthetische Daten (Muster-Adressen). Werden als Case-Objekte mit den neuen
# Clearing-Feldern uebernommen. type=netzanmeldung (CASE-A/B) bzw. maluident_fallback (CASE-C).
_NOMOS_FIXTURES: list[dict] = [
    {
        "id": "CASE-A",
        "case_title": "Marktlokation nimmt nicht teil",
        "vnb_name": "Bayern Werknetz GmbH",
        "malo_id": "50312478901",
        "lieferstelle": "Musterstraße 4, Mainz-Kastel",
        "zaehlernummer": "1ESY9000010001",
        "anmeldung_datum": "12.06.2026",
        "lieferbeginn": "14.07.2027",
        "statustext": "Netzanmeldung abgelehnt: 'Marktlokation nimmt nicht teil'.",
        "symptom": "Netzanmeldung bouncte trotz vorliegender MaLo mit 'Marktlokation nimmt nicht teil'. Die Automatik nennt keinen Grund.",
        "goal": "Echte Ursache + nächster Schritt herausfinden (erwartet: Zähler war Baustromzähler, am 18.05. ausgebaut → neue Anlage nötig → zurück zum Kunden). Keine Vorgangsnummer nötig.",
        "type": "netzanmeldung",
    },
    {
        "id": "CASE-B",
        "case_title": "Reminder / Nachfassen",
        "vnb_name": "Rheinland Netz AG",
        "malo_id": "48820037615",
        "lieferstelle": "Musterstraße 211, Köln-Ehrenfeld",
        "zaehlernummer": "1EMH9000020002",
        "anmeldung_datum": "02.06.2026",
        "lieferbeginn": "01.08.2026",
        "statustext": "APERAK am 03.06.2026 erhalten, aber keine Anmeldebestätigung; Frist verstrichen.",
        "symptom": "Netzanmeldung gesendet, Eingangs-APERAK erhalten, aber nie eine Anmeldebestätigung — Frist verstrichen. Liegt sie nur? Ist sie verloren?",
        "goal": "Bestätigen, dass die Anmeldung angekommen und in Bearbeitung ist, Grund für den Stillstand erfahren, Vorgangsnummer erhalten und klären, dass nichts neu gesendet werden muss.",
        "type": "netzanmeldung",
    },
    {
        "id": "CASE-C",
        "case_title": "MaLo-Ident",
        "vnb_name": "Elbe Energienetze GmbH",
        "malo_id": "71005523498",
        "lieferstelle": "Musterweg 28a, 2. OG links, Hamburg-Altona",
        "zaehlernummer": "1ESY9000030003",
        "anmeldung_datum": "",
        "lieferbeginn": "15.07.2026",
        "statustext": "Identifikation lieferte keine passende/eindeutige MaLo für die Adresse.",
        "symptom": "Die vorliegende MaLo passt nicht zur Adresse. Das Gebäude hat mehrere Lieferstellen, die Adresse allein ist nicht eindeutig.",
        "goal": "Korrekte MaLo erhalten (die Zählernummer des Kunden disambiguiert sie). Korrigierte MaLo vor dem Auflegen Ziffer für Ziffer zurücklesen.",
        "type": "maluident_fallback",
    },
]

# Zusaetzliche synthetische Clearing-Faelle (gleiches Muster, eigene Muster-Adressen).
_EXTRA_CLEARING_FIXTURES: list[dict] = [
    {
        "id": "CASE-D",
        "case_title": "Marktlokation nimmt nicht teil (Neubaugebiet)",
        "vnb_name": "Westnetz GmbH",
        "malo_id": "60214785093",
        "lieferstelle": "Musterallee 7, Dortmund-Hörde",
        "zaehlernummer": "1ESY9000040004",
        "anmeldung_datum": "20.05.2026",
        "lieferbeginn": "01.09.2026",
        "statustext": "Netzanmeldung abgelehnt: 'Marktlokation nimmt nicht teil'.",
        "symptom": "Anmeldung bouncte mit 'Marktlokation nimmt nicht teil', obwohl wir eine gültige MaLo haben.",
        "goal": "Echte Ursache klären — vermutlich Baustromzähler ausgebaut, neue Anlage nötig, Kunde kontaktieren.",
        "type": "netzanmeldung",
    },
    {
        "id": "CASE-E",
        "case_title": "Stille Anmeldung / Frist verstrichen",
        "vnb_name": "Netze BW GmbH",
        "malo_id": "55903128746",
        "lieferstelle": "Musterring 18, Stuttgart-Bad Cannstatt",
        "zaehlernummer": "1EMH9000050005",
        "anmeldung_datum": "10.05.2026",
        "lieferbeginn": "01.07.2026",
        "statustext": "APERAK erhalten, keine Anmeldebestätigung, Frist überschritten.",
        "symptom": "Eingangsbestätigung kam, danach Funkstille. Frist ist abgelaufen.",
        "goal": "In Bearbeitung bestätigen lassen, Vorgangsnummer notieren, kein Neuversand nötig.",
        "type": "netzanmeldung",
    },
    {
        "id": "CASE-F",
        "case_title": "Falsche MaLo zur Adresse",
        "vnb_name": "Stromnetz Hamburg GmbH",
        "malo_id": "70411956320",
        "lieferstelle": "Musterstraße 92, 3. OG rechts, Hamburg-Eimsbüttel",
        "zaehlernummer": "1ESY9000060006",
        "anmeldung_datum": "",
        "lieferbeginn": "01.08.2026",
        "statustext": "Identifikation lieferte keine eindeutige MaLo (Mehrfamilienhaus).",
        "symptom": "Mehrere Lieferstellen im Haus, vorliegende MaLo passt nicht zur Adresse.",
        "goal": "Korrekte MaLo über die Zählernummer ermitteln und Ziffer für Ziffer zurücklesen.",
        "type": "maluident_fallback",
    },
    {
        "id": "CASE-G",
        "case_title": "Zähler ausgebaut / keine MaLo (Siedlungsanlage)",
        "vnb_name": "Bayernwerk Netz GmbH",
        "malo_id": "",
        "lieferstelle": "Lindenstraße 12b, Bernau",
        "zaehlernummer": "1KRT0049008361",
        "anmeldung_datum": "",
        "lieferbeginn": "01.10.2026",
        "statustext": "MaLo-Ident lieferte 0 Treffer; zur Zählernummer keine MaLo auffindbar.",
        "symptom": "Zur Zählernummer ist keine eindeutige MaLo auffindbar; Hinweis auf Zählerausbau / Siedlungsanlage.",
        "goal": "Ursache klären (Ausbau/Siedlungsanlage), ergebnisoffen protokollieren, Vorgangsnummer entgegennehmen, auf Rückmeldung warten.",
        "type": "maluident_fallback",
    },
]


def gen_clearing_cases(
    customers: list[dict], nb_partners: list[dict]
) -> list[dict]:
    """Echte Nomos-Faelle (CASE-A/B/C) + synthetische Clearing-Faelle (CASE-D..G)
    als Case-Objekte mit den neuen Clearing-Feldern. counterpart_code = ein NB aus
    der BDEW-Liste (der erst-beste; falls VNB-Name nicht 1:1 matcht, deterministisch
    nach Index zugeordnet)."""

    def _nb_code_for(idx: int, vnb_name: str) -> str:
        # bevorzugt Namens-Match, sonst deterministisch nach Index
        for p in nb_partners:
            if p["name"].split()[0].lower() == vnb_name.split()[0].lower():
                return p["bdew_code"]
        return nb_partners[idx % len(nb_partners)]["bdew_code"]

    now = time.time()
    statuses = ["neu", "in_arbeit", "in_arbeit", "neu", "in_arbeit", "neu", "human_review"]
    fixtures = _NOMOS_FIXTURES + _EXTRA_CLEARING_FIXTURES
    cases: list[dict] = []
    for idx, fx in enumerate(fixtures):
        # passenden Kunden verknuepfen: Zaehlernummer in den Kundendatensatz spiegeln
        cust = customers[idx % len(customers)]
        cases.append(
            {
                "case_id": fx["id"],
                "customer_id": cust["customer_id"],
                "type": fx["type"],
                "status": statuses[idx % len(statuses)],
                "autonomy_level": idx % 4,
                "counterpart_code": _nb_code_for(idx, fx["vnb_name"]),
                "created_at": now - random.randint(1, 21) * 86400.0,
                "triangulation": None,
                "transcript_id": None,
                "score": None,
                "outcome": None,
                "followup_mail": None,
                "notes": fx["statustext"],
                "tags": ["clearing", "netzbetreiber", "nomos"],
                # Clearing-Call-Kontext (neue Felder)
                "case_title": fx["case_title"],
                "vnb_name": fx["vnb_name"],
                "malo_id": fx["malo_id"] or None,
                "lieferstelle": fx["lieferstelle"],
                "zaehlernummer": fx["zaehlernummer"],
                "anmeldung_datum": fx["anmeldung_datum"] or None,
                "lieferbeginn": fx["lieferbeginn"],
                "statustext": fx["statustext"],
                "symptom": fx["symptom"],
                "goal": fx["goal"],
            }
        )
    return cases


def gen_cases(customers: list[dict], lf_codes: list[str], nb_codes: list[str]) -> list[dict]:
    case_types = [
        "kundenidentifikation",
        "kuendigungsbestaetigung",
        "netzanmeldung",
        "maluident_fallback",
    ]
    statuses = [
        "neu",
        "in_arbeit",
        "identifiziert",
        "bestaetigt",
        "human_review",
        "abgebrochen",
        "dropped",
    ]
    notes_pool = [
        "Kunde wünscht Wechsel zum 01. des Folgemonats.",
        "Altlieferant verlangte beim ersten Anruf Vollmachtsnachweis.",
        "MaLuIdent-WebAPI lieferte 0 Treffer, telefonischer Fallback nötig.",
        "Sachbearbeiter kooperativ, Bestätigung per Mail zugesagt.",
        "Identifikation unklar — Adresse stimmt, MaLo-ID fehlt.",
        "Datenschutz-Einwand der Gegenseite, PIN nachgefragt.",
        "Eskaliert an menschlichen Kollegen wegen Konfidenz C.",
        "Gas-Fall (GeLi Gas 2.0), kein 24h-LFW.",
    ]
    tags_pool = [
        ["strom", "privat"],
        ["strom", "gewerbe"],
        ["gas", "privat"],
        ["eilig", "24h-lfw"],
        ["vollmacht", "textform"],
        ["dsgvo"],
        ["fallback"],
    ]

    cases: list[dict] = []
    now = time.time()
    for i in range(15):
        cust = customers[i % len(customers)]
        ctype = case_types[i % len(case_types)]
        status = statuses[i % len(statuses)]
        cp_code = random.choice(nb_codes if ctype in ("netzanmeldung", "maluident_fallback") else lf_codes)
        cases.append(
            {
                "case_id": f"CASE-{2000 + i}",
                "customer_id": cust["customer_id"],
                "type": ctype,
                "status": status,
                "autonomy_level": i % 4,
                "counterpart_code": cp_code,
                "created_at": now - random.randint(0, 14) * 86400.0,
                "triangulation": None,
                "transcript_id": None,
                "score": None,
                "outcome": None,
                "followup_mail": None,
                "notes": random.choice(notes_pool),
                "tags": random.choice(tags_pool),
            }
        )
    return cases


# ──────────────────────────── (5) Legal Rules R01–R17 ────────────────────────────


def gen_legal_rules() -> list[dict]:
    """Exakt aus Spec 05 §c. Demo-Niveau, kein Rechtsrat."""
    return [
        {
            "rule_id": "R01",
            "fact": "Neuer Lieferant liegt vor + Kundenwunsch zum Wechsel",
            "norm": "§ 20a Abs. 1 EnWG (Bestätigungspflicht des neuen Lieferanten)",
            "result": "Neuer LF muss Termin in Textform bestätigen",
            "gate": None,
            "edges": {"next": "R04"},
            "tags": ["enwg", "wechsel", "bestaetigung"],
        },
        {
            "rule_id": "R02",
            "fact": "Anmeldung NB eingegangen",
            "norm": "§ 20a Abs. 2 EnWG (3-Wochen-Frist, ab 01.01.2026: 24h)",
            "result": "",
            "gate": "Frist abgelaufen?",
            "edges": {"ja": "R03", "nein": "R04"},
            "tags": ["enwg", "frist", "24h-lfw"],
        },
        {
            "rule_id": "R03",
            "fact": "Wechselverzug eingetreten",
            "norm": "§ 20a Abs. 4 EnWG + §§ 280 ff. BGB",
            "result": "Schadensersatzanspruch des Kunden; Beweislast beim LF/NB",
            "gate": None,
            "edges": {},
            "tags": ["enwg", "bgb", "schadensersatz"],
        },
        {
            "rule_id": "R04",
            "fact": "Elektronischer MaLuIdent-Weg (WebAPI) ist gescheitert",
            "norm": "GPKE BK6-22-024 Festlegung (NB-Pflicht zur Identifikation bei Sorgfalt)",
            "result": "",
            "gate": "Kann NB trotzdem eindeutig identifizieren?",
            "edges": {"ja": "R06", "nein": "R05"},
            "tags": ["gpke", "maluident", "fallback"],
        },
        {
            "rule_id": "R05",
            "fact": "NB kann nicht eindeutig identifizieren, Voice-Agent tritt auf",
            "norm": "§ 20a Abs. 2 EnWG (Pflicht zur Verfahrensdurchführung)",
            "result": "",
            "gate": "Liegen ausreichende Stammdaten vor? (Konfidenz-Level A/B)",
            "edges": {"ab": "R06", "c": "R15"},
            "tags": ["enwg", "triangulation", "konfidenz"],
        },
        {
            "rule_id": "R06",
            "fact": "Identifikation via Triangulation möglich (Felder vollständig)",
            "norm": "§ 14 EnWG i.V.m. GPKE (NB-Kooperationspflicht im Netz)",
            "result": "Telefonische Übermittlung der Stammdaten an NB zulässig",
            "gate": None,
            "edges": {"next": "R07"},
            "tags": ["enwg", "gpke", "kooperation"],
        },
        {
            "rule_id": "R07",
            "fact": "Voice-Agent handelt als Dritter für den Kunden",
            "norm": "§§ 164 ff. BGB (Stellvertretung), § 167 BGB (Vollmachtserteilung)",
            "result": "",
            "gate": "Liegt Vollmacht vor?",
            "edges": {"textform": "R08", "muendlich": "R09", "keine": "R14"},
            "tags": ["bgb", "vollmacht", "stellvertretung"],
        },
        {
            "rule_id": "R08",
            "fact": "Vollmacht in Textform (§ 126b BGB) liegt vor",
            "norm": "§ 312h BGB (Vollmacht zur Kündigung bei Dauerschuldverhältnissen)",
            "result": "Voice-Agent darf Kündigung/Identifikation im Namen des Kunden vornehmen",
            "gate": "Vollmachtsurkunde vorliegbar?",
            "edges": {"ja": "R10", "nein": "R11"},
            "tags": ["bgb", "textform", "kuendigung"],
        },
        {
            "rule_id": "R09",
            "fact": "Vollmacht nur mündlich erteilt (Telefonat mit Kunden)",
            "norm": "§ 167 Abs. 2 BGB (Vollmacht formfrei möglich)",
            "result": "",
            "gate": "Gegenpartei (Altlieferant/NB) verlangt Nachweis?",
            "edges": {"ja": "R11", "nein": "R10"},
            "tags": ["bgb", "muendlich", "vollmacht"],
        },
        {
            "rule_id": "R10",
            "fact": "Vollmacht anerkannt / nicht bestritten",
            "norm": "§§ 164-167 BGB",
            "result": "Rechtsgeschäft wirksam; Kündigung/Auskunft im Auftrag des Kunden zulässig",
            "gate": None,
            "edges": {"next": "R16"},
            "tags": ["bgb", "wirksam"],
        },
        {
            "rule_id": "R11",
            "fact": "Gegenpartei fordert Vollmachtsnachweis (§ 174 BGB)",
            "norm": "§ 174 Abs. 1 BGB (Zurückweisungsrecht bei einseitigem Rechtsgeschäft)",
            "result": "",
            "gate": "Wird Vollmachtsurkunde unverzüglich nachgereicht?",
            "edges": {"ja": "R10", "nein": "R13"},
            "tags": ["bgb", "vollmacht", "zurueckweisung"],
        },
        {
            "rule_id": "R12",
            "fact": "Altlieferant fordert Vollmacht bei Massenanfragen",
            "norm": "GPKE Mitteilung Nr. 65 (begründeter Einzelfall bei konkreten Anhaltspunkten)",
            "result": "",
            "gate": "Liegt begründeter Einzelfall vor?",
            "edges": {
                "ja": "R11",
                "nein": "R06",
            },
            "tags": ["gpke", "mitteilung-65", "vollmacht"],
        },
        {
            "rule_id": "R13",
            "fact": "Vollmacht fehlt, Gegenpartei hat zurückgewiesen",
            "norm": "§ 174 Abs. 1 BGB",
            "result": "Rechtsgeschäft unwirksam; Eskalation an menschlichen Agenten",
            "gate": None,
            "edges": {"next": "R15"},
            "tags": ["bgb", "unwirksam", "eskalation"],
        },
        {
            "rule_id": "R14",
            "fact": "Kein Auftrag/Vollmacht des Kunden",
            "norm": "§§ 677 ff. BGB (Geschäftsführung ohne Auftrag, GoA)",
            "result": "Voice-Agent darf NICHT handeln; Rückruf-/Einwilligungsprozess erforderlich",
            "gate": None,
            "edges": {},
            "tags": ["bgb", "goa", "keine-vollmacht"],
        },
        {
            "rule_id": "R15",
            "fact": "Identifikation gescheitert (Konfidenz-Level C / Ablehnung)",
            "norm": "DSGVO Art. 32 (Datensicherheit), Art. 5 Abs. 1 lit. f (Integrität)",
            "result": "Keine Datenherausgabe zulässig; Eskalation erforderlich",
            "gate": None,
            "edges": {},
            "tags": ["dsgvo", "eskalation", "konfidenz-c"],
        },
        {
            "rule_id": "R16",
            "fact": "Telefonische Auskunft durch NB/Altlieferant an bevollmächtigten Voice-Agenten",
            "norm": "DSGVO Art. 6 Abs. 1 lit. b (Vertragserfüllung) + lit. c (gesetzliche Pflicht)",
            "result": "",
            "gate": "Authentifizierung ausreichend? (mind. 1 Geheimnis, z.B. Passwort/PIN)",
            "edges": {"ja": "R17", "nein": "R15"},
            "tags": ["dsgvo", "authentifizierung", "pin"],
        },
        {
            "rule_id": "R17",
            "fact": "Voice-Agent übermittelt Kündigung im Namen des Kunden",
            "norm": "§ 312h BGB (Dauerschuldverhältnis-Kündigung durch Dritten)",
            "result": "Kündigung wirksam wenn: Textform-Vollmacht + klare Identifikation des Kündigenden",
            "gate": None,
            "edges": {},
            "tags": ["bgb", "kuendigung", "wirksam"],
        },
    ]


# ──────────────────────────── (6) Anker-Bank (SCORE_DIMS) ────────────────────────────

# SCORE_DIMS aus models.py (hier hartkodiert, da synth_data NUR-STDLIB sein soll):
SCORE_DIMS = [
    "identifikations_konfidenz",
    "rechtsgrundlage_staerke",
    "sachbearbeiter_kooperation",
    "eskalations_risiko",
    "einwilligung_erhalten",
]


def gen_anchor_bank() -> dict:
    """Pro SCORE_DIM: Beschreibung + Skala + 2-3 Anker je Stufe (hoch/mittel/niedrig).
    Domänenspezifisch fuer Lieferantenwechsel-Calls (Spec 01 §c adaptiert)."""
    bank: dict = {}

    bank["identifikations_konfidenz"] = {
        "short": "Wie sicher ist die Identität des Kunden / der Marktlokation verifiziert.",
        "scales": (
            "- 0 = Keine verwertbaren Stammdaten, Gegenseite kann nicht zuordnen.\n"
            "- 25 = Nur Name + Adresse, keine MaLo-ID/Zählernummer.\n"
            "- 50 = Adresse + Zählernummer ODER Name fuzzy-match, ein Faktor bestätigt.\n"
            "- 75 = MaLo-ID ODER (Zählernummer + vollständige Adresse) bestätigt.\n"
            "- 100 = MaLo-ID + Adresse + Zählernummer konsistent, eindeutige Marktlokation."
        ),
        "allow_null": False,
        "monoton_strict": False,
        "anchors": {
            "0": [
                {"score": 0, "text": "Zu der Adresse finde ich hier gar keine Marktlokation.", "reasoning": "Kein Treffer, keine Identifikation."},
                {"score": 10, "text": "Ohne Kundennummer und MaLo-ID kann ich Ihnen nichts zuordnen.", "reasoning": "Fehlende Kernfelder, keine Zuordnung."},
            ],
            "50": [
                {"score": 45, "text": "Die Adresse passt, aber die Zählernummer habe ich anders im System.", "reasoning": "Ein Faktor stimmt, einer weicht ab."},
                {"score": 55, "text": "Lindenstraße 12 in Berlin, ja, da habe ich einen Zähler — Name passt auch ungefähr.", "reasoning": "Adresse + Zähler, Name fuzzy."},
            ],
            "100": [
                {"score": 95, "text": "MaLo-ID 51234567890, Lindenstraße 12, Zähler 1ESY12345678 — alles eindeutig.", "reasoning": "Alle Kernfelder konsistent."},
                {"score": 100, "text": "Perfekt identifiziert: Marktlokation, Adresse und Zählernummer stimmen vollständig überein.", "reasoning": "Volle Triangulation, Konfidenz A."},
            ],
        },
    }

    bank["rechtsgrundlage_staerke"] = {
        "short": "Wie stark und akzeptiert ist die genannte Rechtsgrundlage (EnWG/BGB) im Gespräch.",
        "scales": (
            "- 0 = Keine Norm genannt oder von Gegenseite zurückgewiesen.\n"
            "- 25 = Grundlage vage erwähnt, Gegenseite zweifelt.\n"
            "- 50 = § 20a EnWG / § 312h BGB genannt, aber nicht voll akzeptiert.\n"
            "- 75 = Norm klar zitiert, Gegenseite akzeptiert die Grundlage grundsätzlich.\n"
            "- 100 = Rechtsgrundlage zitiert UND von Gegenseite ausdrücklich anerkannt."
        ),
        "allow_null": True,
        "monoton_strict": False,
        "anchors": {
            "0": [
                {"score": 0, "text": "Das interessiert mich nicht, welches Gesetz Sie zitieren.", "reasoning": "Norm zurückgewiesen."},
                {"score": 15, "text": "Ein Paragraph? Ohne Vollmacht läuft hier gar nichts.", "reasoning": "Grundlage ignoriert."},
            ],
            "50": [
                {"score": 45, "text": "§ 20a EnWG, gut, aber das muss ich erst prüfen.", "reasoning": "Genannt, nicht akzeptiert."},
                {"score": 55, "text": "Ja, § 312h BGB kenne ich, das ist grundsätzlich richtig.", "reasoning": "Teilweise akzeptiert."},
            ],
            "100": [
                {"score": 95, "text": "Stimmt, nach § 20a EnWG sind wir zur Bestätigung verpflichtet, das machen wir.", "reasoning": "Norm anerkannt + Handlung."},
                {"score": 100, "text": "§ 312h BGB ist eindeutig, die Textform-Vollmacht reicht uns aus.", "reasoning": "Volle Anerkennung."},
            ],
        },
    }

    bank["sachbearbeiter_kooperation"] = {
        "short": "Wie kooperativ verhält sich der Sachbearbeiter der Gegenseite (Altlieferant/NB).",
        "scales": (
            "- 0 = Aktive Verweigerung, Gesprächsabbruch, keine Bereitschaft.\n"
            "- 25 = Passiv, blockt ab, verweist nur auf Schriftform.\n"
            "- 50 = Bedingte Kooperation, stellt Rückfragen, prüft.\n"
            "- 75 = Offen, sucht aktiv die Lösung, gibt Hinweise.\n"
            "- 100 = Voll kooperativ, bestätigt sofort, sagt Mail zu."
        ),
        "allow_null": False,
        "monoton_strict": False,
        "anchors": {
            "0": [
                {"score": 0, "text": "Dazu sage ich nichts. Auf Wiederhören.", "reasoning": "Abbruch, keine Kooperation."},
                {"score": 20, "text": "Das machen wir grundsätzlich nur schriftlich, da kann ich nichts tun.", "reasoning": "Blockt ab."},
            ],
            "50": [
                {"score": 45, "text": "Lassen Sie mich das kurz im System prüfen, einen Moment.", "reasoning": "Bedingte Bereitschaft."},
                {"score": 55, "text": "Okay, was genau brauchen Sie von mir für den Wechsel?", "reasoning": "Stellt Fragen, prüft."},
            ],
            "100": [
                {"score": 95, "text": "Alles klar, ich bestätige den Wechseltermin und schicke Ihnen die Mail.", "reasoning": "Voll kooperativ."},
                {"score": 100, "text": "Kein Problem, ist erledigt, die Bestätigung geht sofort raus.", "reasoning": "Sofortige Zusage."},
            ],
        },
    }

    bank["eskalations_risiko"] = {
        "short": "Risiko, dass das Gespräch kippt (Beschwerde, Anwalt, Auflegen). Anti-Mittelfeld.",
        "scales": (
            "- 0 = Ruhiges, konstruktives Gespräch, kein Risikosignal.\n"
            "- 25 = Leichte Anspannung, vereinzelte Einwände.\n"
            "- 50 = Merkliche Frustration, droht mit 'Beschwerde' oder 'Anwalt'.\n"
            "- 75 = Lauter Ton, konkrete Drohung (Datenschutzbehörde, Anzeige).\n"
            "- 100 = Aktiver Eskalationsschritt (legt auf, beschwert sich, droht öffentlich)."
        ),
        "allow_null": False,
        "monoton_strict": True,
        "anchors": {
            "0": [
                {"score": 0, "text": "Ja, das passt, machen wir gerne so.", "reasoning": "Kein Risiko."},
                {"score": 5, "text": "Alles in Ordnung, danke für den Anruf.", "reasoning": "Ruhig, kooperativ."},
            ],
            "50": [
                {"score": 50, "text": "Das klingt mir zu sehr nach Drückerkolonne, ich rufe sonst die Verbraucherzentrale an.", "reasoning": "Drohung angedeutet."},
                {"score": 50, "text": "Wenn Sie mir Daten ohne Vollmacht entlocken wollen, beschwere ich mich.", "reasoning": "Frustration + Beschwerde."},
            ],
            "100": [
                {"score": 95, "text": "Das ist Datenmissbrauch! Ich melde das der Aufsichtsbehörde. Auf Wiederhören.", "reasoning": "Aktive Eskalation + Auflegen."},
                {"score": 100, "text": "Unverschämtheit! Ich lege jetzt auf und schalte einen Anwalt ein.", "reasoning": "Abbruch + Drohung."},
            ],
        },
    }

    bank["einwilligung_erhalten"] = {
        "short": "Ob Bestätigung/Mail-Zusage des Wechsels bzw. der Kündigung erreicht wurde.",
        "scales": (
            "- 0 = Keine Zusage, ausdrücklich verweigert.\n"
            "- 25 = Vage, kein klares Ja.\n"
            "- 50 = Teilweise Zusage (z.B. Prüfung zugesagt, aber nichts Verbindliches).\n"
            "- 75 = Klare mündliche Zusage zum Hauptpunkt.\n"
            "- 100 = Verbindliche Bestätigung + schriftliche Mail-Zusage."
        ),
        "allow_null": True,
        "monoton_strict": False,
        "anchors": {
            "0": [
                {"score": 0, "text": "Nein, eine Bestätigung gebe ich Ihnen nicht.", "reasoning": "Verweigert."},
                {"score": 15, "text": "Da kann ich nichts zusagen, schicken Sie was Schriftliches.", "reasoning": "Kein Ja."},
            ],
            "50": [
                {"score": 45, "text": "Ich prüfe das und melde mich, versprochen ist aber nichts.", "reasoning": "Teilzusage."},
                {"score": 55, "text": "Grundsätzlich ja, aber bestätigen kann ich erst nach Rücksprache.", "reasoning": "Bedingte Zusage."},
            ],
            "100": [
                {"score": 95, "text": "Ja, der Wechsel ist bestätigt, die Bestätigungsmail geht heute raus.", "reasoning": "Bestätigung + Mail."},
                {"score": 100, "text": "Erledigt, ich sende Ihnen die schriftliche Bestätigung an die genannte Adresse.", "reasoning": "Volle Einwilligung."},
            ],
        },
    }

    return bank


# ──────────────────────────── (7) Strategie-Graph ────────────────────────────


def gen_strategy_graph() -> dict:
    """Knoten + Kanten nach ARCHITECTURE §5. Beta-Prior alpha=2/beta=2,
    bei einigen Kanten gelernte Gewichte simuliert."""
    nodes = [
        # Clearing-Call-Vorstufen (Nomos-Task: IVR-Menue + Warteschleife)
        {"id": "IVR_MENU", "label": "IVR-Menü (Taste drücken)", "type": "action", "lifecycle": "alive"},
        {"id": "BEGRUESSUNG", "label": "Begrüßung", "type": "intent", "lifecycle": "alive"},
        {"id": "KI_OFFENLEGUNG", "label": "KI-Offenlegung", "type": "action", "lifecycle": "alive"},
        {"id": "ANLIEGEN_NENNEN", "label": "Anliegen nennen", "type": "intent", "lifecycle": "alive"},
        {"id": "IDENT_VERIFIKATION", "label": "Identifikation/Verifikation", "type": "gate", "lifecycle": "alive"},
        # Fakten proaktiv anbieten + ziffernweise zurücklesen (Clearing)
        {"id": "NUMMER_RUECKLESEN", "label": "Nummer zurücklesen (ziffernweise)", "type": "action", "lifecycle": "alive"},
        {"id": "WARTESCHLEIFE", "label": "Warteschleife / Geduld", "type": "intent", "lifecycle": "alive"},
        {"id": "DIAGNOSE", "label": "Diagnose aufnehmen", "type": "intent", "lifecycle": "alive"},
        {"id": "RECHTSGRUNDLAGE", "label": "Rechtsgrundlage", "type": "action", "lifecycle": "alive"},
        {"id": "EINWAND_BEHANDLUNG", "label": "Einwand-Behandlung", "type": "intent", "lifecycle": "alive"},
        {"id": "VOLLMACHT_NACHWEIS", "label": "Vollmacht-Nachweis", "type": "gate", "lifecycle": "alive"},
        {"id": "BESTAETIGUNG_ERFRAGEN", "label": "Bestätigung erfragen", "type": "action", "lifecycle": "alive"},
        {"id": "MAIL_ZUSAGE", "label": "Mail-Zusage", "type": "action", "lifecycle": "alive"},
        {"id": "ABSCHLUSS_ERFOLG", "label": "Abschluss (Erfolg)", "type": "terminal", "lifecycle": "alive"},
        {"id": "ESKALATION_MENSCH", "label": "Eskalation Mensch", "type": "terminal", "lifecycle": "alive"},
        {"id": "ABBRUCH", "label": "Abbruch", "type": "terminal", "lifecycle": "alive"},
    ]

    def edge(eid, src, tgt, move, alpha=2.0, beta=2.0, intent="", min_t=0, max_uses=99):
        return {
            "id": eid,
            "source": src,
            "target": tgt,
            "type": "move",
            "move_type": move,
            "alpha": alpha,
            "beta": beta,
            "min_time_s": min_t,
            "required_intent": intent,
            "max_uses_per_call": max_uses,
        }

    edges = [
        # Clearing-Vorstufe: IVR-Menü → Taste drücken → Begrüßung
        edge("E00", "IVR_MENU", "BEGRUESSUNG", "taste_druecken", alpha=9.0, beta=1.5),
        # Hauptpfad
        edge("E01", "BEGRUESSUNG", "KI_OFFENLEGUNG", "begruessen", alpha=8.0, beta=2.0),
        edge("E02", "KI_OFFENLEGUNG", "ANLIEGEN_NENNEN", "offenlegen", alpha=7.0, beta=2.0),
        edge("E03", "ANLIEGEN_NENNEN", "IDENT_VERIFIKATION", "anliegen_schildern", alpha=6.0, beta=2.5),
        edge("E04", "IDENT_VERIFIKATION", "RECHTSGRUNDLAGE", "stammdaten_nennen", alpha=5.0, beta=3.0),
        edge("E05", "RECHTSGRUNDLAGE", "BESTAETIGUNG_ERFRAGEN", "norm_zitieren", alpha=4.5, beta=3.0),
        # Verzweigung Einwand
        edge("E06", "RECHTSGRUNDLAGE", "EINWAND_BEHANDLUNG", "norm_zitieren", alpha=4.0, beta=3.0),
        edge("E07", "EINWAND_BEHANDLUNG", "VOLLMACHT_NACHWEIS", "einwand_entkraeften", alpha=3.5, beta=3.5, intent="vollmacht"),
        edge("E08", "EINWAND_BEHANDLUNG", "BESTAETIGUNG_ERFRAGEN", "einwand_entkraeften", alpha=4.0, beta=3.0),
        edge("E09", "VOLLMACHT_NACHWEIS", "BESTAETIGUNG_ERFRAGEN", "vollmacht_referenzieren", alpha=5.0, beta=2.5),
        # Bestaetigung -> Mail -> Erfolg (gelerntes hohes Gewicht bei Kooperation)
        edge("E10", "BESTAETIGUNG_ERFRAGEN", "MAIL_ZUSAGE", "bestaetigung_bitten", alpha=9.0, beta=2.0),
        edge("E11", "MAIL_ZUSAGE", "ABSCHLUSS_ERFOLG", "mail_zusagen", alpha=8.5, beta=1.5),
        # Eskalations-/Abbruch-Verzweigungen
        edge("E12", "IDENT_VERIFIKATION", "ESKALATION_MENSCH", "eskalieren", alpha=3.0, beta=4.0),
        edge("E13", "VOLLMACHT_NACHWEIS", "ESKALATION_MENSCH", "eskalieren", alpha=3.0, beta=4.0),
        edge("E14", "EINWAND_BEHANDLUNG", "ESKALATION_MENSCH", "eskalieren", alpha=2.5, beta=4.5),
        edge("E15", "EINWAND_BEHANDLUNG", "ABBRUCH", "hoeflich_beenden", alpha=2.0, beta=5.0),
        edge("E16", "RECHTSGRUNDLAGE", "ESKALATION_MENSCH", "eskalieren", alpha=2.0, beta=5.0),
        edge("E17", "BESTAETIGUNG_ERFRAGEN", "ABBRUCH", "hoeflich_beenden", alpha=2.0, beta=5.5),
        # ── Clearing-Call-Fluss (Nomos): Fakten proaktiv anbieten, ziffernweise rücklesen,
        #    Geduld in der Warteschleife, Diagnose aufnehmen, nächsten Schritt vereinbaren ──
        # Fakten proaktiv (Adresse + MaLo + Anmeldedatum + Lieferbeginn) statt zäher Verifikation
        edge("E20", "ANLIEGEN_NENNEN", "IDENT_VERIFIKATION", "fakten_anbieten", alpha=7.5, beta=1.5),
        # MaLo/Zählernummer ziffernweise zurücklesen (the whole game)
        edge("E21", "IDENT_VERIFIKATION", "NUMMER_RUECKLESEN", "ziffern_ruecklesen", alpha=8.0, beta=1.5),
        edge("E22", "NUMMER_RUECKLESEN", "WARTESCHLEIFE", "geduld_warten", alpha=6.0, beta=2.0),
        edge("E23", "NUMMER_RUECKLESEN", "DIAGNOSE", "diagnose_aufnehmen", alpha=6.0, beta=2.0),
        # Clerk sucht / Hold: geduldig warten, nicht über den Clerk reden (Schleife)
        edge("E24", "WARTESCHLEIFE", "WARTESCHLEIFE", "geduld_warten", alpha=5.0, beta=2.5, max_uses=6),
        edge("E25", "WARTESCHLEIFE", "DIAGNOSE", "diagnose_aufnehmen", alpha=6.5, beta=2.0),
        # Diagnose → korrigierte MaLo zurücklesen ODER nächsten Schritt vereinbaren
        edge("E26", "DIAGNOSE", "NUMMER_RUECKLESEN", "ziffern_ruecklesen", alpha=7.0, beta=1.5),
        edge("E27", "DIAGNOSE", "ABSCHLUSS_ERFOLG", "naechsten_schritt_vereinbaren", alpha=8.0, beta=1.5),
        # Diagnose kann eine Vorgangsnummer liefern (CASE-B / messy) → aufnehmen
        edge("E28", "DIAGNOSE", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen", alpha=7.5, beta=1.5),
        # Ergebnisoffen / messy (wie example-4): Eskalation akzeptieren, Vorgangsnummer + warten
        edge("E29", "DIAGNOSE", "ESKALATION_MENSCH", "eskalation_akzeptieren", alpha=5.0, beta=2.5),
        edge("E30", "NUMMER_RUECKLESEN", "ESKALATION_MENSCH", "eskalation_akzeptieren", alpha=4.5, beta=2.5),
        # Nach Rücklesen auch direkt sauberer Abschluss möglich
        edge("E31", "NUMMER_RUECKLESEN", "ABSCHLUSS_ERFOLG", "naechsten_schritt_vereinbaren", alpha=7.5, beta=1.5),
    ]

    return {"nodes": nodes, "edges": edges}


# ──────────────────────────── (8) Mail-Templates ────────────────────────────


def gen_mail_templates() -> list[dict]:
    return [
        {
            "id": "tmpl_standard",
            "kind": "bestaetigung_erbitten",
            "subject": "Bestätigung Lieferantenwechsel — MaLo {malo_id}",
            "body": (
                "Sehr geehrte Damen und Herren,\n\n"
                "im Anschluss an unser Telefonat vom {datum} bitten wir um schriftliche "
                "Bestätigung des Lieferantenwechsels für unseren Kunden {name} "
                "(Marktlokation {malo_id}).\n\n"
                "Grundlage ist § 20a EnWG (Bestätigungspflicht). Eine Textform-Vollmacht "
                "liegt vor und kann auf Wunsch übermittelt werden.\n\n"
                "Bitte senden Sie die Bestätigung an diese Adresse zurück.\n\n"
                "Mit freundlichen Grüßen\nVoltVoice — KI-Sachbearbeiter (automatisiert erstellt)\n\n"
                "Hinweis: Diese Nachricht wurde von einem KI-Agenten erstellt (AI Act Art. 50)."
            ),
        },
        {
            "id": "tmpl_vollmacht",
            "kind": "bestaetigung_erbitten",
            "subject": "Lieferantenwechsel {name} — Vollmacht & Bestätigung MaLo {malo_id}",
            "body": (
                "Sehr geehrte Damen und Herren,\n\n"
                "wie telefonisch am {datum} besprochen, übermitteln wir hiermit die "
                "Vollmacht in Textform (§ 126b BGB) für den Kunden {name}, "
                "Marktlokation {malo_id}.\n\n"
                "Wir bitten um Bestätigung der Kündigung/des Wechsels nach § 312h BGB.\n\n"
                "Mit freundlichen Grüßen\nVoltVoice — KI-Sachbearbeiter (automatisiert erstellt)\n\n"
                "Hinweis: Demo-Inhalt, kein Rechtsrat. KI-erstellt (AI Act Art. 50)."
            ),
        },
        {
            "id": "tmpl_kurz",
            "kind": "bestaetigung_erbitten",
            "subject": "Nachfass: Wechselbestätigung {malo_id}",
            "body": (
                "Guten Tag,\n\n"
                "wir bitten um kurze schriftliche Bestätigung des am {datum} besprochenen "
                "Lieferantenwechsels für {name} (MaLo {malo_id}).\n\n"
                "Vielen Dank.\nVoltVoice (KI-Agent, automatisiert)"
            ),
        },
        {
            # Close-the-loop (Clearing): Diagnose ergab, dass eine neue Anlage nötig ist
            # (z.B. Baustromzähler ausgebaut). E-Mail-Agent kontaktiert den Kunden.
            "id": "kunde_kontaktieren_neue_anlage",
            "kind": "kunde_kontaktieren",
            "subject": "Ihre Stromanmeldung bei {lieferstelle} — kurze Rückfrage nötig",
            "body": (
                "Guten Tag {name},\n\n"
                "wir haben für Ihre Lieferstelle {lieferstelle} mit dem Netzbetreiber "
                "({vnb_name}) telefonisch geklärt, warum die Anmeldung noch nicht funktioniert "
                "hat.\n\n"
                "Ergebnis: {diagnosis}\n\n"
                "Das bedeutet, dass für Ihren Anschluss eine neue Anlage angelegt werden muss, "
                "bevor wir Sie als Stromlieferant anmelden können. Dafür benötigen wir kurz Ihre "
                "Mithilfe.\n\n"
                "Nächster Schritt: {next_step}\n\n"
                "Bitte antworten Sie kurz auf diese E-Mail oder rufen Sie uns an, dann bringen "
                "wir das gemeinsam ins Rollen.\n\n"
                "Mit freundlichen Grüßen\nNomos — Kundenservice (über VoltVoice KI-Agent, "
                "automatisiert erstellt)\n\n"
                "Hinweis: Diese Nachricht wurde von einem KI-Agenten erstellt (AI Act Art. 50)."
            ),
        },
    ]


# ──────────────────────────── (9) MaKo-Prozesswissen (Clearing-Calls) ────────────────────────────


def gen_mako_rules() -> dict:
    """Fehlerbild-Regeln (Symptom → Hypothesen → Diagnose → nächste Schritte +
    Talking-Points + Folgeaktion) für die Nomos-Clearing-Calls, PLUS ein Glossar
    aller CHEATSHEET-Begriffe in Klartext. Reines Prozesswissen (kein Rechtsrat).
    next_action ist einer aus models.NEXT_ACTIONS."""

    rules = [
        {
            "id": "MK01",
            "symptom_keys": [
                "marktlokation nimmt nicht teil",
                "nimmt nicht teil",
                "anmeldung abgelehnt",
                "bounced",
                "baustromzaehler",
                "zaehler ausgebaut",
            ],
            "symptom": "Netzanmeldung wird mit 'Marktlokation nimmt nicht teil' abgelehnt.",
            "hypotheses": [
                "Der Zähler hinter der MaLo war ein Baustromzähler und wurde bereits ausgebaut.",
                "Die Marktlokation ist deshalb 'tot' (nicht mehr aktiv).",
                "Für den Anschluss muss eine komplett neue Anlage angelegt werden.",
            ],
            "likely_diagnosis": "Baustromzähler ausgebaut → alte MaLo ist tot → es braucht eine neue Anlage.",
            "next_steps": [
                "Erfragen, ob hinter der MaLo ein Baustromzähler stand und wann er ausgebaut wurde.",
                "Klären, dass auf die alte MaLo nichts mehr angemeldet werden kann.",
                "Zurück zum Kunden: neue Anlage / neuen Anschluss anstoßen.",
            ],
            "talking_points": [
                "Wir haben die MaLo von Ihnen bekommen, aber die Anmeldung wird mit 'Marktlokation nimmt nicht teil' abgelehnt — können Sie sehen, woran das liegt?",
                "Verstanden: Der Zähler war ein Baustromzähler und ist seit dem {datum} ausgebaut. Dann ist die alte MaLo tot.",
                "Dann melden wir uns beim Kunden und stoßen eine neue Anlage an. Vielen Dank!",
            ],
            "next_action": "email_customer",
        },
        {
            "id": "MK02",
            "symptom_keys": [
                "aperak",
                "keine anmeldebestaetigung",
                "frist verstrichen",
                "frist abgelaufen",
                "still",
                "keine antwort",
                "liegt unbearbeitet",
                "nachfassen",
            ],
            "symptom": "APERAK erhalten, aber keine Anmeldebestätigung; Frist verstrichen.",
            "hypotheses": [
                "Die Anmeldung ist angekommen und korrekt, wurde aber schlicht noch nicht weiterbearbeitet.",
                "Der Vorgang liegt unbearbeitet im System des Netzbetreibers.",
                "Es muss von unserer Seite nichts neu gesendet werden.",
            ],
            "likely_diagnosis": "Anmeldung liegt unbearbeitet beim NB → wird jetzt in Bearbeitung genommen, Vorgangsnummer notieren.",
            "next_steps": [
                "Bestätigen lassen, dass die Anmeldung angekommen und korrekt ist.",
                "Klären, dass nichts neu gesendet werden muss.",
                "Vorgangsnummer entgegennehmen und ziffernweise zurücklesen.",
            ],
            "talking_points": [
                "Wir haben am {datum} die Netzanmeldung geschickt, Eingangsbestätigung erhalten, aber seitdem keine Anmeldebestätigung — die Frist ist abgelaufen.",
                "Heißt das, von unserer Seite muss nichts neu geschickt werden?",
                "Dürfte ich die Vorgangsnummer haben? Ich lese kurz zurück, um sicherzugehen.",
            ],
            "next_action": "log_and_wait",
        },
        {
            "id": "MK03",
            "symptom_keys": [
                "malo passt nicht",
                "keine eindeutige malo",
                "falsche malo",
                "mehrere lieferstellen",
                "adresse nicht eindeutig",
                "malo-ident",
                "maluident",
            ],
            "symptom": "Vorliegende MaLo passt nicht zur Adresse / keine eindeutige MaLo.",
            "hypotheses": [
                "Das Gebäude hat mehrere Lieferstellen, daher ist die Adresse allein nicht eindeutig.",
                "Die Zählernummer des Kunden disambiguiert die korrekte Marktlokation.",
            ],
            "likely_diagnosis": "Zählernummer disambiguiert → korrekte MaLo wird genannt und zurückgelesen.",
            "next_steps": [
                "Die Zählernummer des Kunden ziffernweise ansagen.",
                "Die korrekte MaLo entgegennehmen und ziffernweise zurücklesen.",
                "Netzanmeldung gegen die korrigierte MaLo neu senden.",
            ],
            "talking_points": [
                "Die Adresse allein ist nicht eindeutig, das Haus hat mehrere Lieferstellen. Ich habe aber die Zählernummer: ich sage sie Ziffer für Ziffer an.",
                "Darf ich die korrekte MaLo kurz zurücklesen, um sicherzugehen?",
                "Wunderbar, dann melden wir den Kunden mit dieser Marktlokation neu an.",
            ],
            "next_action": "write_malo",
        },
        {
            "id": "MK04",
            "symptom_keys": [
                "zaehler ausgebaut",
                "ausbau",
                "kein zaehler",
                "zaehlerausbau",
            ],
            "symptom": "Der Zähler hinter dem Anschluss ist ausgebaut.",
            "hypotheses": [
                "Wenn der Zähler hinter der MaLo ausgebaut ist, ist diese MaLo effektiv tot.",
                "Es wurde (noch) kein neuer Zähler eingebaut.",
            ],
            "likely_diagnosis": "Zähler ausgebaut → MaLo tot → neue Anlage / Klärung beim Kunden nötig.",
            "next_steps": [
                "Ausbaudatum erfragen.",
                "Klären, ob ein neuer Zähler eingebaut wurde.",
                "Falls nein: zurück zum Kunden, neue Anlage anstoßen.",
            ],
            "talking_points": [
                "Der Zähler ist ausgebaut — seit wann? Wurde schon ein neuer eingebaut?",
                "Das ist eine wichtige Information. Dann klären wir das mit dem Kunden.",
            ],
            "next_action": "email_customer",
        },
        {
            "id": "MK05",
            "symptom_keys": [
                "siedlungsanlage",
                "keine malo zum zaehler",
                "keine malo",
                "nur messlokation",
                "zuarbeit",
                "fachbereich",
                "ergebnisoffen",
                "rueckmeldung",
            ],
            "symptom": "Siedlungsanlage / keine eindeutige MaLo zum Zähler auffindbar.",
            "hypotheses": [
                "Es liegt nur eine Messlokation, aber keine vergebene MaLo zur Zählernummer vor.",
                "Es handelt sich um eine Siedlungsanlage; der Fall ist komplex.",
                "Der Vorgang läuft bereits intern (Zuarbeit an einen Fachbereich); ein weiterer Fachbereich muss einbezogen werden.",
            ],
            "likely_diagnosis": "Komplexer Klärfall (Siedlungsanlage, keine MaLo zum Zähler) → intern eskaliert, ergebnisoffen, Vorgangsnummer notieren und auf Rückmeldung warten.",
            "next_steps": [
                "Geduldig durch Suche und Warteschleife begleiten, nicht über den Clerk reden.",
                "Vorgangsnummer ziffernweise entgegennehmen und zurücklesen.",
                "Zugesagte Rückmeldung (z.B. Anfang nächster Woche) protokollieren und abwarten.",
                "Keinen sauberen Abschluss / keine MaLo vortäuschen, die man nicht erhalten hat.",
            ],
            "talking_points": [
                "Das ist ein interessanter Fall, ich nehme mir das so auf. Lassen Sie sich ruhig Zeit beim Nachschauen.",
                "Dürfte ich die Vorgangsnummer haben, unter der der Fall bearbeitet wird? Ich lese sie kurz zurück.",
                "Verstanden, dann warten wir auf Ihre Rückmeldung Anfang nächster Woche. Vielen Dank!",
            ],
            "next_action": "log_and_wait",
        },
    ]

    # Glossar: alle CHEATSHEET-Begriffe → Klartext-Erklärung (Demo, kein Rechtsrat).
    glossary = {
        "MaLo": "Marktlokation / MaLo-ID: die offizielle 11-stellige Kennung des Lieferpunkts. Das ist die 'Fallnummer', die man am Telefon vorliest.",
        "Marktlokation": "Der Lieferpunkt, an dem Strom geliefert wird, eindeutig über die 11-stellige MaLo-ID identifiziert.",
        "Zähler": "Der physische Zähler (die Metallbox an der Wand). Hat eine Seriennummer (Zählernummer) in anderem Format als die MaLo. Kann getauscht oder ausgebaut werden.",
        "Lieferstelle": "Die Lieferadresse, an die der Strom geht. Der Sachbearbeiter findet damit den Fall.",
        "Netzanmeldung": "Die Anmeldung, die der Lieferant an den Netzbetreiber schickt, um die Belieferung des Kunden zu starten. Das ist das, was klemmt.",
        "Lieferantenwechsel": "Der Kunde wechselt den Stromlieferanten (zu Nomos). Im Telefonmenü meist die richtige Option.",
        "Marktlokation nimmt nicht teil": "'Diese Marktlokation nimmt nicht teil' — die Netzanmeldung wurde abgelehnt. Grund herausfinden.",
        "APERAK": "Die automatische Empfangs-/Ablehnungsquittung. Ein APERAK ohne Anmeldebestätigung heißt: die Bearbeitung stockt.",
        "Baustromzähler": "Ein temporärer Baustellen-Zähler. Wird nach Fertigstellung ausgebaut — dann braucht der Anschluss eine komplett neue Einrichtung.",
        "Zähler ausgebaut": "'Zähler ausgebaut' — wenn der Zähler hinter der MaLo ausgebaut ist, ist diese MaLo effektiv tot.",
        "neue Anlage": "Eine neue Installation/ein neuer Anschluss muss angelegt werden. Oft der eigentliche nächste Schritt.",
        "Klärfall": "Ein Klärfall: zur manuellen Bearbeitung markiert (nicht mehr automatisiert).",
        "Vorgangsnummer": "Eine Ticket-/Referenznummer. Schön zu bekommen, aber nicht immer der eigentliche Erfolg — der ist Diagnose + nächster Schritt.",
    }

    return {"rules": rules, "glossary": glossary}


# ──────────────────────────── main ────────────────────────────


def main() -> dict:
    partners = gen_bdew_partners()
    lf_codes = [p["bdew_code"] for p in partners if p["role"] == "LF"]
    nb_codes = [p["bdew_code"] for p in partners if p["role"] == "NB"]

    malu = gen_malu_records(nb_codes)
    customers = gen_customers(malu, lf_codes)
    # 15 bestehende Cases BEHALTEN + echte Nomos-Clearing-Faelle daneben
    nb_partners = [p for p in partners if p["role"] == "NB"]
    cases = gen_cases(customers, lf_codes, nb_codes)
    clearing_cases = gen_clearing_cases(customers, nb_partners)
    cases = cases + clearing_cases
    legal = gen_legal_rules()
    anchors = gen_anchor_bank()
    strategy = gen_strategy_graph()
    templates = gen_mail_templates()
    mako = gen_mako_rules()

    written = {
        "bdew_partners.json": _write("bdew_partners.json", partners),
        "maluident_records.json": _write("maluident_records.json", malu),
        "customers.json": _write("customers.json", customers),
        "cases.json": _write("cases.json", cases),
        "legal_rules.json": _write("legal_rules.json", legal),
        "anchor_bank.json": _write("anchor_bank.json", anchors),
        "strategy_graph.json": _write("strategy_graph.json", strategy),
        "mail_templates.json": _write("mail_templates.json", templates),
        "mako_rules.json": _write("mako_rules.json", mako),
    }

    print("VoltVoice synth_data — geschrieben:")
    for name, path in written.items():
        print(f"  {name:28s} -> {os.path.relpath(path)}")
    print(
        f"  Partner: {len(partners)} | MaLu: {len(malu)} | Kunden: {len(customers)} | "
        f"Cases: {len(cases)} (davon {len(clearing_cases)} Clearing) | Regeln: {len(legal)} | "
        f"MaKo-Regeln: {len(mako['rules'])} | "
        f"Graph: {len(strategy['nodes'])} Knoten/{len(strategy['edges'])} Kanten"
    )
    return written


if __name__ == "__main__":
    main()
