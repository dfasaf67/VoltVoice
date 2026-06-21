"""VoltVoice — Varianten-Generator (Modul H).

REALIGNMENT v2: 30 CallTranscript-Varianten, verankert an den ECHTEN Nomos-Clearing-
Fällen (Netzbetreiber-Calls). Szenarien:

  - bounced_marktlokation : Anmeldung bouncte ('Marktlokation nimmt nicht teil') →
                            Baustromzähler ausgebaut → neue Anlage → zurück zum Kunden (wie example-1 / CASE-A)
  - silent_aperak         : APERAK erhalten, keine Bestätigung, Frist verstrichen →
                            in Bearbeitung + Vorgangsnummer (wie example-3 / CASE-B)
  - wrong_malo            : MaLo passt nicht zur Adresse → Zählernummer disambiguiert →
                            korrekte MaLo, zurückgelesen (wie example-2 / CASE-C)
  - messy_hold_eskalation : keine MaLo zum Zähler, Siedlungsanlage, Warteschleife,
                            ergebnisoffen, Eskalation + Vorgangsnummer (wie example-4)
  - altlieferant_kooperativ / altlieferant_vollmacht : zweite Produktlinie
                            (Lieferantenwechsel/Vollmacht), bleibt erhalten.

Jede Variante enthält IVR-Menü-Start (Taste drücken), ggf. Warteschleife, ziffernweises
Ansagen/Rücklesen von MaLo/Zählernummer/Vorgangsnummer — der Kern des Nomos-Tasks.

MIT ANTHROPIC: wenn ANTHROPIC_API_KEY gesetzt ist, wird das SDK genutzt, um einzelne
Counterpart-Antworten leicht umzuformulieren. OHNE KEY: deterministischer stdlib-Fallback
— die Demo läuft ohne Keys.

Funktion generate_variants(n=30) -> list[dict] (CallTranscript-Kontrakt).
Schreibt data/transcripts/<scenario>_<i>.json.
"""
from __future__ import annotations

import json
import os
import random

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")

# Szenarien + Zielanzahl (Summe = 30). An den echten Fällen verankert + 2 Altlieferanten.
SCENARIOS: dict[str, int] = {
    "bounced_marktlokation": 7,
    "silent_aperak": 6,
    "wrong_malo": 6,
    "messy_hold_eskalation": 5,
    "altlieferant_kooperativ": 3,
    "altlieferant_vollmacht": 3,
}

EXPECTED_OUTCOME: dict[str, str] = {
    "bounced_marktlokation": "diagnose_neue_anlage",
    "silent_aperak": "in_bearbeitung_vorgangsnummer",
    "wrong_malo": "malo_korrigiert",
    "messy_hold_eskalation": "eskaliert_warten",
    "altlieferant_kooperativ": "bestaetigt",
    "altlieferant_vollmacht": "vollmacht_verlangt",
}

EXPECTED_NEXT_ACTION: dict[str, str] = {
    "bounced_marktlokation": "email_customer",
    "silent_aperak": "log_and_wait",
    "wrong_malo": "write_malo",
    "messy_hold_eskalation": "log_and_wait",
    "altlieferant_kooperativ": "none",
    "altlieferant_vollmacht": "human_review",
}

# Sachbearbeiter-Namen + VNB-Bausteine für Variation
_CLERKS = ["Sandra Jerke", "Petra Brandt", "Anja Vogt", "Sabine Klein", "Markus Renz",
           "Frau Berger", "Herr Wagner", "Katrin Sommer", "Bernd Hoffmann", "Lena Voss"]
_VNB = ["Bayern Werknetz GmbH", "Elbe Energienetze GmbH", "Rheinland Netz AG",
        "Westnetz GmbH", "Netze BW GmbH", "Stromnetz Hamburg GmbH"]
_TOWNS = ["Mainz-Kastel", "Köln-Ehrenfeld", "Hamburg-Altona", "Dortmund-Hörde",
          "Stuttgart-Bad Cannstatt", "Bernau", "Leipzig-Plagwitz"]
_STREETS = ["Musterstraße 4", "Musterweg 28a", "Musterstraße 211", "Musterallee 7",
            "Musterring 18", "Lindenstraße 12b", "Musterplatz 9"]

_DIGIT_WORDS = {
    "0": "null", "1": "eins", "2": "zwei", "3": "drei", "4": "vier",
    "5": "fünf", "6": "sechs", "7": "sieben", "8": "acht", "9": "neun",
}


def _spell_digits(value: str) -> str:
    """MaLo/Vorgangsnummer ziffernweise in Worten (Buchstaben werden buchstabiert)."""
    parts: list[str] = []
    for ch in value:
        if ch.isdigit():
            parts.append(_DIGIT_WORDS[ch])
        elif ch.isalpha():
            parts.append(ch.upper())
        # andere Zeichen überspringen
    return ", ".join(parts)


def _agent(text, state_id, move_type):
    return {"role": "agent", "text": text, "state_id": state_id, "move_type": move_type}


def _cp(text, state_id):
    return {"role": "counterpart", "text": text, "state_id": state_id, "move_type": None}


# ──────────────────────────── Szenario-Bauer (deterministisch, stdlib) ────────────────────────────


def _build_turns(scenario: str, rng: random.Random) -> list[dict]:
    clerk = rng.choice(_CLERKS)
    vnb = rng.choice(_VNB)
    town = rng.choice(_TOWNS)
    street = rng.choice(_STREETS)
    malo = str(rng.randint(4, 7)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
    meter = "1ESY" + "".join(str(rng.randint(0, 9)) for _ in range(10))
    anmeldedatum = f"{rng.randint(2, 28)}. {rng.choice(['Mai', 'Juni', 'Juli'])}"
    keypad = rng.choice(["1", "2"])

    # Gemeinsamer Auftakt: IVR-Menü → Taste → Begrüßung → KI-Offenlegung
    turns: list[dict] = [
        _cp(f"Willkommen bei der {vnb}. Für Fragen zum Lieferantenwechsel drücken Sie die {keypad}.", "IVR_MENU"),
        _agent(f"[drückt die Taste {keypad} auf dem Tastenfeld]", "IVR_MENU", "taste_druecken"),
        _cp(f"Guten Tag, Sie sprechen mit {clerk}.", "BEGRUESSUNG"),
    ]

    if scenario == "bounced_marktlokation":
        ausbaudatum = f"{rng.randint(2, 28)}. {rng.choice(['April', 'Mai'])}"
        turns += [
            _agent("Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. "
                   "Wir versuchen, einen Kunden in Ihrem Netz anzumelden. Wir haben die MaLo von Ihnen "
                   "bekommen, aber die Netzanmeldung wird mit 'Marktlokation nimmt nicht teil' abgelehnt. "
                   f"Darf ich die MaLo kurz ansagen? Das wäre die {_spell_digits(malo)}.",
                   "KI_OFFENLEGUNG", "offenlegen"),
            _cp("Bei welcher Lieferstelle sollten wir denn rauskommen?", "ANLIEGEN_NENNEN"),
            _agent(f"In {town}, {street}.", "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Und zu wann haben Sie die Anmeldung geschickt?", "IDENT_VERIFIKATION"),
            _agent(f"Zuletzt am {anmeldedatum}.", "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Moment, ich schaue mal.", "WARTESCHLEIFE"),
            _agent("Gerne, ich warte.", "WARTESCHLEIFE", "geduld_warten"),
            _cp(f"Die MaLo finde ich. Aber der Zähler dazu ist laut meinem System am {ausbaudatum} "
                "ausgebaut worden. Das war nämlich ein Baustromzähler. Da muss eine komplett neue Anlage "
                "angelegt werden, auf die alte MaLo können Sie nichts mehr anmelden.", "DIAGNOSE"),
            _agent(f"Verstanden. Also: der Baustromzähler wurde am {ausbaudatum} ausgebaut, und es braucht "
                   "eine komplett neue Anlage.", "DIAGNOSE", "diagnose_aufnehmen"),
            _cp("Genau, so ist es.", "DIAGNOSE"),
            _agent("Dann melden wir uns beim Kunden und klären das. Vielen Dank, schönen Tag noch, Tschüss!",
                   "ABSCHLUSS_ERFOLG", "naechsten_schritt_vereinbaren"),
            _cp("Tschüss.", "ABSCHLUSS_ERFOLG"),
        ]

    elif scenario == "silent_aperak":
        vorgang = "KL" + "".join(str(rng.randint(0, 9)) for _ in range(9))
        turns += [
            _agent(f"Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. Wir "
                   f"haben am {anmeldedatum} eine Netzanmeldung geschickt und auch die Eingangsbestätigung "
                   "bekommen, aber seitdem keine Anmeldebestätigung, und die Frist ist inzwischen abgelaufen. "
                   f"Darf ich Ihnen die MaLo ansagen? Das wäre die {_spell_digits(malo)}.",
                   "KI_OFFENLEGUNG", "offenlegen"),
            _cp("Gerne. Und die Lieferstelle?", "ANLIEGEN_NENNEN"),
            _agent(f"Die Lieferstelle ist {street} in {town}.", "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Moment.", "WARTESCHLEIFE"),
            _agent("Ich warte gern.", "WARTESCHLEIFE", "geduld_warten"),
            _cp("Ja, ich sehe die Anmeldung, die ist bei uns angekommen und ist auch in Ordnung. Die ist "
                "nur leider noch nicht weiterbearbeitet worden, die liegt hier einfach noch. Ich nehme sie "
                "jetzt direkt in die Bearbeitung.", "DIAGNOSE"),
            _agent("Das heißt, von unserer Seite muss nichts neu geschickt werden?", "DIAGNOSE", "diagnose_aufnehmen"),
            _cp("Nein, alles korrekt bei Ihnen, Sie müssen nichts neu senden. Ich gebe Ihnen eine "
                f"Vorgangsnummer, damit Sie es verfolgen können: {_spell_digits(vorgang)}.", "DIAGNOSE"),
            _agent(f"Ich lese kurz zurück: {_spell_digits(vorgang)}. Und Sie bearbeiten das jetzt "
                   "fristgerecht?", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen"),
            _cp("Genau, das geht heute noch raus.", "DIAGNOSE"),
            _agent("Perfekt, ganz herzlichen Dank. Schönen Tag noch, Tschüss!",
                   "ABSCHLUSS_ERFOLG", "naechsten_schritt_vereinbaren"),
            _cp("Tschüss.", "ABSCHLUSS_ERFOLG"),
        ]

    elif scenario == "wrong_malo":
        correct_malo = str(rng.randint(4, 7)) + "".join(str(rng.randint(0, 9)) for _ in range(10))
        turns += [
            _agent("Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. Wir "
                   "wollen einen Kunden bei Ihnen anmelden, aber die Marktlokation, die wir haben, passt "
                   "nicht zur Adresse, und wir bekommen über die automatische Identifikation keine "
                   "eindeutige zurück.", "KI_OFFENLEGUNG", "offenlegen"),
            _cp("Kein Problem, das klären wir kurz. Um welche Adresse geht es?", "ANLIEGEN_NENNEN"),
            _agent(f"{street}, in {town}. Das Haus hat mehrere Lieferstellen, deshalb ist die Adresse "
                   f"allein nicht eindeutig. Ich habe aber die Zählernummer des Kunden: {_spell_digits(meter)}.",
                   "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Moment, ich suche mit der Zählernummer.", "WARTESCHLEIFE"),
            _agent("Gerne, ich warte.", "WARTESCHLEIFE", "geduld_warten"),
            _cp(f"Ah, mit der Zählernummer finde ich es. Die richtige Marktlokation ist die "
                f"{_spell_digits(correct_malo)}.", "DIAGNOSE"),
            _agent(f"Darf ich kurz zurücklesen: {_spell_digits(correct_malo)}?",
                   "NUMMER_RUECKLESEN", "ziffern_ruecklesen"),
            _cp("Genau, die ist richtig.", "DIAGNOSE"),
            _agent("Wunderbar, vielen Dank. Dann melden wir den Kunden mit dieser Marktlokation neu an. "
                   "Schönen Tag noch, Tschüss!", "ABSCHLUSS_ERFOLG", "naechsten_schritt_vereinbaren"),
            _cp("Tschüss.", "ABSCHLUSS_ERFOLG"),
        ]
        # korrigierte MaLo in meta merkbar machen
        turns[-2]["text"] += ""  # no-op, info steckt im Move

    elif scenario == "messy_hold_eskalation":
        vorgang = "".join(str(rng.randint(0, 9)) for _ in range(10))
        ausbaudatum = f"{rng.randint(2, 28)}. Januar"
        turns += [
            _agent("Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. Wir "
                   "versuchen im MaLo-Ident-Verfahren, die MaLo zu einem Kunden herauszufinden, den wir in "
                   "Ihrem Netz anmelden wollen, erhalten aber keine Antwort. Dürfte ich Ihnen die "
                   f"Zählernummer ansagen? {_spell_digits(meter)}.", "KI_OFFENLEGUNG", "offenlegen"),
            _cp(f"Also {_spell_digits(meter)}. Moment, ich guck mal.", "NUMMER_RUECKLESEN"),
            _agent("Genau, vielen Dank.", "WARTESCHLEIFE", "geduld_warten"),
            _cp("Wo müssen wir denn da rauskommen?", "IDENT_VERIFIKATION"),
            _agent(f"Das müsste {street} in {town} sein.", "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Mal schauen. Dazu gibt es auch keine MaLo. Ich habe nur eine Messlokation. Hier ist noch "
                "gar keine MaLo vergeben für die Zählernummer.", "DIAGNOSE"),
            _agent("Ja, das ist interessant. Was ist da der Prozess?", "DIAGNOSE", "diagnose_aufnehmen"),
            _cp("Ich guck mal noch was anderes, das dauert einen kleinen Moment.", "WARTESCHLEIFE"),
            _agent("Mhm, ich warte gern.", "WARTESCHLEIFE", "geduld_warten"),
            _cp(f"Hier war ein Zählerausbau zum {ausbaudatum}. Das ist eine Siedlungsanlage. Die alte MaLo "
                "ist gar nicht mehr aktiv. Ich stelle Sie mal ganz kurz in die Warteschleife.", "WARTESCHLEIFE"),
            _agent("Ja, danke schön.", "WARTESCHLEIFE", "geduld_warten"),
            _cp("[Musik]", "WARTESCHLEIFE"),
            _agent("[wartet geduldig]", "WARTESCHLEIFE", "geduld_warten"),
            _cp("Also, der Vorgang ist schon in Bearbeitung, mein Kollege hat eine Zuarbeit an den "
                "Fachbereich gestellt. Aber hier muss noch mal eine neue Zuarbeit an einen anderen "
                "Fachbereich erstellt werden, irgendwas passt hier nicht.", "DIAGNOSE"),
            _agent("Alles klar. Dann hinterlege ich mir das so und wir warten auf Ihre Rückmeldung Anfang "
                   "nächster Woche.", "DIAGNOSE", "eskalation_akzeptieren"),
            _cp(f"Ich gebe Ihnen mal die Vorgangsnummer, unter der Ihr Fall bearbeitet wird: "
                f"{_spell_digits(vorgang)}.", "DIAGNOSE"),
            _agent(f"Ich lese zurück: {_spell_digits(vorgang)}.", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen"),
            _cp("Genau. Dann kriegen Sie eine Zwischeninfo.", "ESKALATION_MENSCH"),
            _agent("Perfekt, vielen Dank. Schönen Tag noch, Tschüss!", "ESKALATION_MENSCH", "naechsten_schritt_vereinbaren"),
            _cp("Tschüss.", "ESKALATION_MENSCH"),
        ]

    elif scenario == "altlieferant_kooperativ":
        turns += [
            _agent("Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. Es geht "
                   "um einen Lieferantenwechsel. Unser Kunde möchte zu uns wechseln, ich möchte die "
                   "Marktlokation kurz bestätigen lassen.", "KI_OFFENLEGUNG", "offenlegen"),
            _cp("Verstehe, welche Daten haben Sie?", "ANLIEGEN_NENNEN"),
            _agent(f"Die Lieferstelle ist {street} in {town}, die Zählernummer {_spell_digits(meter)}.",
                   "IDENT_VERIFIKATION", "fakten_anbieten"),
            _cp("Moment... ja, Adresse und Zähler stimmen, ich habe die Marktlokation.", "DIAGNOSE"),
            _agent("Wunderbar. Können Sie mir den Wechsel zum nächsten Monatsersten bestätigen?",
                   "BESTAETIGUNG_ERFRAGEN", "bestaetigung_bitten"),
            _cp("Ja, das bestätige ich. Ich schicke Ihnen die Bestätigung auch per Mail.", "MAIL_ZUSAGE"),
            _agent("Herzlichen Dank, schönen Tag noch, Tschüss!", "ABSCHLUSS_ERFOLG", "mail_zusagen"),
            _cp("Tschüss.", "ABSCHLUSS_ERFOLG"),
        ]

    elif scenario == "altlieferant_vollmacht":
        turns += [
            _agent("Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos. Es geht "
                   "um einen Lieferantenwechsel für unseren Kunden. Wir handeln nach § 20a EnWG als "
                   "bevollmächtigter Dritter.", "KI_OFFENLEGUNG", "offenlegen"),
            _cp("Ein Wechsel im Namen eines Kunden? Dann brauche ich eine Vollmacht.", "EINWAND_BEHANDLUNG"),
            _agent("Selbstverständlich. Die Vollmacht ist nach § 126b BGB in Textform erteilt, Referenz "
                   "VM-204815. Ich kann sie Ihnen direkt per Mail zusenden.", "EINWAND_BEHANDLUNG", "einwand_entkraeften"),
            _cp("Nach § 174 BGB müsste ich sie sonst zurückweisen. Reichen Sie die Urkunde nach.", "VOLLMACHT_NACHWEIS"),
            _agent("Mache ich unverzüglich. Können Sie mir vorab den Wechsel bestätigen?",
                   "BESTAETIGUNG_ERFRAGEN", "vollmacht_referenzieren"),
            _cp("Erst nach Eingang der Urkunde bestätige ich schriftlich.", "EINWAND_BEHANDLUNG"),
            _agent("Verstanden, ich sende die Vollmacht sofort und wir übergeben den Fall zur Prüfung. "
                   "Danke, schönen Tag noch.", "ESKALATION_MENSCH", "eskalieren"),
            _cp("Gut, auf Wiederhören.", "ESKALATION_MENSCH"),
        ]

    # ts vergeben
    t = 0.0
    for turn in turns:
        turn["ts"] = round(t, 1)
        t += 6.5
    return turns


def _anthropic_client():
    """Gibt (client, model) zurueck oder (None, None) wenn kein Key / SDK fehlt."""
    try:
        from config import settings  # type: ignore
    except Exception:
        try:
            from backend.config import settings  # type: ignore
        except Exception:
            settings = None  # type: ignore
    api_key = getattr(settings, "ANTHROPIC_API_KEY", "") if settings else os.getenv("ANTHROPIC_API_KEY", "")
    model = getattr(settings, "SIM_MODEL", "") if settings else os.getenv("SIM_MODEL", "")
    if not api_key:
        return None, None
    try:
        import anthropic  # type: ignore
        return anthropic.Anthropic(api_key=api_key), (model or "claude-sonnet-4-6")
    except Exception:
        return None, None


def _llm_rewrite_counterpart(client, model: str, scenario: str, agent_text: str, base_reply: str) -> str:
    """Optionale LLM-Verfeinerung einer Counterpart-Antwort. WICHTIG: Ziffern/MaLo/
    Vorgangsnummern dürfen NICHT verändert werden (Rücklesen muss konsistent bleiben).
    Bei Fehler -> base_reply (nie crashen)."""
    # Antworten mit ausgeschriebenen Ziffern unverändert lassen (Read-back-Integrität)
    if any(w in base_reply.lower() for w in _DIGIT_WORDS.values()):
        return base_reply
    try:
        sys = (
            "Du simulierst eine deutsche Sachbearbeiterin eines Netzbetreibers am Telefon "
            f"(Clearing-Call). Szenario: {scenario}. Antworte in EINEM kurzen, natürlichen, "
            "freundlichen deutschen Satz, gleicher Sinn wie die Vorgabe, ohne Meta-Kommentar. "
            "Ändere KEINE Zahlen, IDs oder Ziffernfolgen."
        )
        msg = client.messages.create(
            model=model,
            max_tokens=120,
            system=sys,
            messages=[{
                "role": "user",
                "content": f"Agent sagte: \"{agent_text}\"\nDeine bisherige Antwort: \"{base_reply}\"\n"
                           "Formuliere sie leicht variiert, gleicher Sinn.",
            }],
        )
        out = "".join(b.text for b in msg.content if getattr(b, "type", "") == "text").strip()
        return out or base_reply
    except Exception:
        return base_reply


def _build_variant(scenario: str, idx: int, client=None, model: str = "") -> dict:
    rng = random.Random(hash((scenario, idx)) & 0xFFFFFFFF)
    turns = _build_turns(scenario, rng)

    if client is not None:
        last_agent_text = ""
        for turn in turns:
            if turn["role"] == "agent":
                last_agent_text = turn["text"]
            elif turn["role"] == "counterpart":
                turn["text"] = _llm_rewrite_counterpart(client, model, scenario, last_agent_text, turn["text"])

    return {
        "transcript_id": f"{scenario}_{idx}",
        "case_id": None,
        "scenario": scenario,
        "turns": turns,
        "meta": {
            "synthetic": True,
            "derived_from": "nomos-recordings",
            "expected_outcome": EXPECTED_OUTCOME[scenario],
            "expected_next_action": EXPECTED_NEXT_ACTION[scenario],
            "generator": "llm" if client is not None else "template",
            "demo_only": True,
        },
    }


def generate_variants(n: int = 30) -> list[dict]:
    """Erzeugt n Varianten verteilt ueber die Szenarien (Default 30)."""
    client, model = _anthropic_client()

    plan: list[str] = []
    for scenario, count in SCENARIOS.items():
        plan.extend([scenario] * count)
    if n != len(plan):
        if n < len(plan):
            plan = plan[:n]
        else:
            keys = list(SCENARIOS.keys())
            i = 0
            while len(plan) < n:
                plan.append(keys[i % len(keys)])
                i += 1

    per_scenario_idx: dict[str, int] = {}
    variants: list[dict] = []
    for scenario in plan:
        idx = per_scenario_idx.get(scenario, 0)
        per_scenario_idx[scenario] = idx + 1
        variants.append(_build_variant(scenario, idx, client=client, model=model))
    return variants


def write_variants(n: int = 30) -> list[str]:
    os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
    paths: list[str] = []
    for v in generate_variants(n):
        path = os.path.join(TRANSCRIPTS_DIR, f"{v['transcript_id']}.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump(v, f, ensure_ascii=False, indent=2)
        paths.append(path)
    return paths


if __name__ == "__main__":
    paths = write_variants(30)
    mode = "LLM" if _anthropic_client()[0] is not None else "Template (Fallback)"
    print(f"VoltVoice variant_generator — Modus: {mode}")
    print(f"  {len(paths)} Varianten geschrieben nach data/transcripts/")
