"""VoltVoice — Seed-Transkript (Modul H).

REALIGNMENT v2: get_seed() liefert jetzt das ECHTE, messy Nomos-Beispiel
(example-4-malo-ident.md) als CallTranscript. Es ist ein MaLo-Ident-Clearing-Call
beim Netzbetreiber, der NICHT mit einem sauberen Ergebnis endet: der Clerk findet
keine MaLo zum Zähler, entdeckt einen Zählerausbau (Siedlungsanlage), stellt in die
Warteschleife, eskaliert intern und übergibt nur eine Vorgangsnummer mit Zusage einer
Rückmeldung. Genau diese messy Realität (IVR-Menü, Warteschleife, ziffernweises
Ansagen/Rücklesen, ergebnisoffen) soll der Agent überstehen.

[Speaker 0] = Sachbearbeiterin (counterpart), [Speaker 1] = Nomos-Anrufer (agent).

Die alte synthetische Lieferantenwechsel-Variante bleibt als get_seed_synthetic()
erhalten (Fallback / zweite Produktlinie).

Funktion get_seed() -> dict (entspricht CallTranscript-Kontrakt aus models.py).
"""
from __future__ import annotations

import json
import os

DATA_DIR = os.path.join(os.path.dirname(__file__), "..", "data")
TRANSCRIPTS_DIR = os.path.join(DATA_DIR, "transcripts")

# Pfad zum echten Recording (für optionales Re-Parsen; das Transkript ist unten
# bereits in strukturierte Turns überführt, damit der Lauf ohne das _reference/
# Verzeichnis funktioniert).
_RECORDING_PATH = os.path.join(
    os.path.dirname(__file__),
    "..", "..", "_reference", "nomos-voice-agent",
    "recordings", "example-4-malo-ident.md",
)


# ──────────────────────────── echtes Seed (example-4) ────────────────────────────

# Aus den [Speaker 0]/[Speaker 1]-Dialogzeilen von example-4-malo-ident.md überführt.
# Reines [Musik]/[räuspert sich]/Backchannel ("Ja.", "Mhm.") ist erhalten, weil es die
# Totzeit/Warteschleife realistisch macht. state_id/move_type sind an die erweiterten
# Strategie-States (IVR_MENU, NUMMER_RUECKLESEN, WARTESCHLEIFE, DIAGNOSE, ...) annotiert.
# (speaker, text, state_id, move_type)  — speaker 0=counterpart, 1=agent
_EX4_LINES: list[tuple[int, str, str, str]] = [
    (0, "Bitte wählen Sie eine der folgenden Optionen durch Drücken der Tasten auf Ihrem Telefon. Für Fragen zum Lieferantenwechsel drücken Sie die 1.", "IVR_MENU", None),
    (1, "[Musik]", "IVR_MENU", "taste_druecken"),
    (0, "Schönen guten Tag, Sie sprechen mit Sabine.", "BEGRUESSUNG", None),
    (1, "Guten Tag, hier spricht ein KI-Assistent im Auftrag des Stromlieferanten Nomos GmbH. Wir versuchen im MaLo-Ident-Verfahren, die MaLo von einem Kunden herauszufinden, den wir in Ihrem Netz anmelden wollen. Aber wir erhalten leider keine Antwort. Dürfte ich Ihnen ganz kurz die Zählernummer ansagen?", "KI_OFFENLEGUNG", "offenlegen"),
    (0, "Geben Sie mir mal die Zählernummer.", "ANLIEGEN_NENNEN", None),
    (1, "Das wäre die eins, K, R, T.", "IDENT_VERIFIKATION", "fakten_anbieten"),
    (0, "Ja.", "IDENT_VERIFIKATION", None),
    (1, "Die null, null, vier.", "IDENT_VERIFIKATION", "ziffern_ruecklesen"),
    (0, "Mhm.", "IDENT_VERIFIKATION", None),
    (1, "Neun, null, null.", "IDENT_VERIFIKATION", "ziffern_ruecklesen"),
    (0, "Ja.", "IDENT_VERIFIKATION", None),
    (1, "Und die acht, drei, sechs, eins.", "IDENT_VERIFIKATION", "ziffern_ruecklesen"),
    (0, "Also eins, K, R, T, null, null, vier, neun, null, null, acht, drei, sechs, eins.", "NUMMER_RUECKLESEN", None),
    (1, "Genau, eins, K, R, T, null, null. Ja.", "NUMMER_RUECKLESEN", "ziffern_ruecklesen"),
    (0, "Mhm. Okay, ich guck mal.", "WARTESCHLEIFE", None),
    (1, "Danke schön.", "WARTESCHLEIFE", "geduld_warten"),
    (0, "Wo müssen wir denn da rauskommen?", "IDENT_VERIFIKATION", None),
    (1, "Das müsste die Lindenstraße zwölf B sein in Bernau.", "IDENT_VERIFIKATION", "fakten_anbieten"),
    (0, "Genau. Mal schauen. Auch nicht die Messlokation. Dazu gibt's auch keine MaLo. Ich habe nur eine Messlokation. Hier ist noch gar keine MaLo vergeben für die Zählernummer.", "DIAGNOSE", None),
    (1, "Ja, das ist interessant.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Ja, hat mir die Kollegin gesagt.", "DIAGNOSE", None),
    (1, "Das kann ich verstehen. Was ist da der Prozess? Warum gibt es dazu keine MaLo?", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Ich guck mal noch, ich guck mal noch anders. Weiß nicht, das dauert einen kleinen Moment.", "WARTESCHLEIFE", None),
    (1, "Mhm.", "WARTESCHLEIFE", "geduld_warten"),
    (0, "Ich guck mal noch was anderes. Ja.", "WARTESCHLEIFE", None),
    (0, "Hier war ein Zählerausbau. Das ist eine Siedlungsanlage. Ich habe jetzt nämlich, wenn ich was anderes aufmache, dann finde ich nämlich auch die MaLo dazu.", "DIAGNOSE", None),
    (1, "Mhm.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Aber die ist gar nicht mehr aktiv.", "DIAGNOSE", None),
    (1, "Das ist eine wichtige Information.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Hier ist ein Ausbau zum 29. Januar erfolgt dieses Jahres.", "DIAGNOSE", None),
    (1, "Das ist eine wichtige Information. Wurde denn ein neuer Zähler eingebaut?", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Nein, also bis jetzt nicht, warten Sie, springen wir hier zurück. Also der 29. war erst das Datum, sehe ich hier.", "DIAGNOSE", None),
    (1, "Mhm.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Ich guck mal noch, ob ich da den Zähler sehe.", "WARTESCHLEIFE", None),
    (0, "Das war die MaLo dazu.", "DIAGNOSE", None),
    (0, "Eins, R, acht.", "DIAGNOSE", None),
    (0, "Das ist die eins, K, R, T.", "DIAGNOSE", None),
    (0, "Was davor war?", "WARTESCHLEIFE", None),
    (0, "Kleinen Moment mal.", "WARTESCHLEIFE", None),
    (0, "Ich stelle Sie mal ganz kurz in die Warteschleife, ja?", "WARTESCHLEIFE", None),
    (1, "Ja, danke schön.", "WARTESCHLEIFE", "geduld_warten"),
    (0, "Ich hole Sie gleich wieder zurück.", "WARTESCHLEIFE", None),
    (1, "Ja.", "WARTESCHLEIFE", "geduld_warten"),
    (0, "Danke schön.", "WARTESCHLEIFE", None),
    (1, "[Musik]", "WARTESCHLEIFE", "geduld_warten"),
    (0, "Also Sie hatten — ich hab jetzt gefunden — Sie hatten uns dazu auch schon mal eine E-Mail geschickt.", "DIAGNOSE", None),
    (1, "Ja.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Ja, die hatte ich jetzt auch gefunden im System.", "DIAGNOSE", None),
    (0, "Weil ich jetzt anhand der Zählernummer suchen musste, dass ich hier irgendwas finde. Und der Vorgang, der ist auch schon in Bearbeitung. Also da hat mein Kollege hier schon eine Zuarbeit gestellt an den Fachbereich.", "DIAGNOSE", None),
    (1, "Ja.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Und hat jetzt auch schon eine Rückmeldung, aber auf den muss ich jetzt noch mal zugehen, weil hier muss noch mal eine neue Zuarbeit erstellt werden an einen anderen Fachbereich.", "DIAGNOSE", None),
    (1, "Alles klar. Gut.", "DIAGNOSE", "diagnose_aufnehmen"),
    (0, "Weil irgendwas passt hier nicht, weil zu diesem Zähler finde ich keine Anlage.", "DIAGNOSE", None),
    (1, "Okay, das ist ein interessanter Fall, aber dann hinterlege ich mir das so und dann warten wir auf Ihre Rückmeldung so Anfang nächster Woche.", "DIAGNOSE", "eskalation_akzeptieren"),
    (0, "Herr Berg, ich gebe Ihnen mal die Vorgangsnummer, unter der Ihr Fall hier bearbeitet wird, dass Sie die mal haben. Ja?", "DIAGNOSE", None),
    (1, "Das ist super.", "DIAGNOSE", "vorgangsnummer_aufnehmen"),
    (0, "Das ist die drei, null, fünf, neun.", "DIAGNOSE", None),
    (1, "Drei, null, fünf, neun.", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen"),
    (0, "Zwei, eins, sechs.", "DIAGNOSE", None),
    (1, "Zwei, eins, sechs.", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen"),
    (0, "Acht, null, acht.", "DIAGNOSE", None),
    (1, "Acht, null, acht.", "NUMMER_RUECKLESEN", "vorgangsnummer_aufnehmen"),
    (0, "Ja? Ich lasse Sie nachher gerne mal mit dem Kollegen sprechen, weil ich jetzt mit meinem Fachbereich — irgendwas passt hier nicht. Also wir haben nicht die Anlage zu der MaLo.", "DIAGNOSE", None),
    (1, "Verstanden. Gut, dann habe ich das so notiert und dann freuen wir uns auf Ihre Rückmeldung.", "DIAGNOSE", "eskalation_akzeptieren"),
    (0, "Genau.", "DIAGNOSE", None),
    (1, "So machen wir es. Alles klar.", "ESKALATION_MENSCH", "eskalation_akzeptieren"),
    (0, "Dann kriegen Sie also eine Zwischeninfo.", "ESKALATION_MENSCH", None),
    (1, "Perfekt. Dann wünsche ich Ihnen noch einen schönen Tag.", "ESKALATION_MENSCH", "naechsten_schritt_vereinbaren"),
    (0, "Wünsche ich Ihnen auch.", "ESKALATION_MENSCH", None),
    (1, "Danke, tschüss.", "ESKALATION_MENSCH", "hoeflich_beenden"),
    (0, "Tschüss.", "ESKALATION_MENSCH", None),
]


def get_seed() -> dict:
    """Echtes, messy Seed (example-4): MaLo-Ident-Clearing-Call, ergebnisoffen,
    Eskalation + Vorgangsnummer-Handover."""
    turns: list[dict] = []
    t = 0.0
    for speaker, text, state_id, move_type in _EX4_LINES:
        role = "counterpart" if speaker == 0 else "agent"
        turns.append(
            {
                "role": role,
                "text": text,
                "ts": round(t, 1),
                # state_id/move_type nur dann, wenn der Agent spricht; beim Counterpart
                # die State-Annotation als Kontext, move_type=None.
                "state_id": state_id,
                "move_type": move_type if role == "agent" else None,
            }
        )
        t += 6.0

    return {
        "transcript_id": "seed",
        "case_id": "CASE-G",  # synthetischer Siedlungsanlage-/Ausbau-Clearing-Fall
        "scenario": "maluident_messy_eskalation",
        "turns": turns,
        "meta": {
            "synthetic": False,
            "source": "example-4-malo-ident.md (Nomos, Details geändert/synthetisch)",
            "note": "Reale, messy MaLo-Ident-Clearing-Call: IVR-Menü, Warteschleife, "
                    "ziffernweises Ansagen/Rücklesen, ergebnisoffen, Eskalation + Vorgangsnummer.",
            "expected_outcome": "eskaliert_warten",
            "expected_next_action": "log_and_wait",
            "vorgangsnummer": "3059216808",
            "demo_only": True,
        },
    }


# ──────────────────────────── alter synthetischer Fallback ────────────────────────────


def get_seed_synthetic() -> dict:
    """Alte, saubere synthetische Lieferantenwechsel-Variante (zweite Produktlinie,
    Vollmacht/Altlieferant). Bleibt als Fallback erhalten."""
    turns = [
        # Begruessung
        {"role": "agent", "text": "Guten Tag, hier ist VoltVoice im Auftrag der Naturstrom AG. Spreche ich mit der Marktkommunikation der Stadtwerke?",
         "state_id": "BEGRUESSUNG", "move_type": "begruessen"},
        {"role": "counterpart", "text": "Ja, Marktkommunikation, mein Name ist Frau Berger. Worum geht es?",
         "state_id": "BEGRUESSUNG", "move_type": None},
        # KI-Offenlegung (AI Act Art. 50)
        {"role": "agent", "text": "Bevor wir starten, ein kurzer Hinweis: Ich bin ein KI-Sprachassistent, kein Mensch. Ist das für Sie in Ordnung?",
         "state_id": "KI_OFFENLEGUNG", "move_type": "offenlegen"},
        {"role": "counterpart", "text": "Eine KI? Gut, sagen Sie einfach, worum es geht.",
         "state_id": "KI_OFFENLEGUNG", "move_type": None},
        # Anliegen
        {"role": "agent", "text": "Es geht um einen Lieferantenwechsel. Unser Kunde möchte zu uns wechseln, der elektronische MaLuIdent-Weg lieferte aber keinen eindeutigen Treffer. Ich möchte die Marktlokation telefonisch identifizieren.",
         "state_id": "ANLIEGEN_NENNEN", "move_type": "anliegen_schildern"},
        {"role": "counterpart", "text": "Verstehe. Welche Daten haben Sie denn?",
         "state_id": "ANLIEGEN_NENNEN", "move_type": None},
        # Stammdaten / Identifikation
        {"role": "agent", "text": "Der Kunde heißt Anna Müller, Lindenstraße 12, 10115 Berlin. Die Zählernummer ist 1ESY12345678.",
         "state_id": "IDENT_VERIFIKATION", "move_type": "stammdaten_nennen"},
        {"role": "counterpart", "text": "Moment, ich schaue nach... Ja, die Adresse und der Zähler stimmen. Ich habe hier die Marktlokation.",
         "state_id": "IDENT_VERIFIKATION", "move_type": None},
        {"role": "agent", "text": "Wunderbar. Können Sie mir die MaLo-ID zur Bestätigung nennen, damit wir den Wechsel sauber zuordnen?",
         "state_id": "IDENT_VERIFIKATION", "move_type": "stammdaten_nennen"},
        {"role": "counterpart", "text": "Die MaLo-ID gebe ich nur heraus, wenn klar ist, dass Sie berechtigt sind.",
         "state_id": "IDENT_VERIFIKATION", "move_type": None},
        # Rechtsgrundlage
        {"role": "agent", "text": "Natürlich. Wir handeln nach § 20a EnWG, der Sie zur Bestätigung des Wechsels verpflichtet. Wir agieren als bevollmächtigter Dritter für den Kunden, eine Vollmacht in Textform liegt vor.",
         "state_id": "RECHTSGRUNDLAGE", "move_type": "norm_zitieren"},
        {"role": "counterpart", "text": "Eine Vollmacht? Können Sie die nachweisen? Sonst kann ich da nichts machen.",
         "state_id": "RECHTSGRUNDLAGE", "move_type": None},
        # Einwand-Behandlung
        {"role": "agent", "text": "Selbstverständlich. Die Vollmacht trägt die Referenz VM-204815 und ist nach § 126b BGB in Textform erteilt. Ich kann sie Ihnen direkt im Anschluss per Mail zusenden.",
         "state_id": "EINWAND_BEHANDLUNG", "move_type": "einwand_entkraeften"},
        {"role": "counterpart", "text": "Gut, das klingt nachvollziehbar. Nach § 174 BGB hätte ich sie sonst zurückweisen müssen.",
         "state_id": "EINWAND_BEHANDLUNG", "move_type": None},
        # Vollmacht-Nachweis
        {"role": "agent", "text": "Genau, deshalb reichen wir die Urkunde unverzüglich nach. Damit ist die Identifikation und der Auftrag eindeutig.",
         "state_id": "VOLLMACHT_NACHWEIS", "move_type": "vollmacht_referenzieren"},
        {"role": "counterpart", "text": "In Ordnung, ich akzeptiere das.",
         "state_id": "VOLLMACHT_NACHWEIS", "move_type": None},
        # Bestaetigung
        {"role": "agent", "text": "Können Sie mir dann den Lieferantenwechsel zum nächsten Monatsersten bestätigen?",
         "state_id": "BESTAETIGUNG_ERFRAGEN", "move_type": "bestaetigung_bitten"},
        {"role": "counterpart", "text": "Ja, das kann ich bestätigen. Der Wechsel ist im System hinterlegt.",
         "state_id": "BESTAETIGUNG_ERFRAGEN", "move_type": None},
        # Mail-Zusage
        {"role": "agent", "text": "Vielen Dank. Ich sende Ihnen gleich eine Bestätigungsmail mit der Vollmacht und bitte um eine kurze schriftliche Rückbestätigung.",
         "state_id": "MAIL_ZUSAGE", "move_type": "mail_zusagen"},
        {"role": "counterpart", "text": "Machen Sie das, ich bestätige dann schriftlich. Auf Wiederhören.",
         "state_id": "MAIL_ZUSAGE", "move_type": None},
        # Abschluss
        {"role": "agent", "text": "Herzlichen Dank für Ihre Hilfe. Einen schönen Tag noch. Auf Wiederhören.",
         "state_id": "ABSCHLUSS_ERFOLG", "move_type": "mail_zusagen"},
    ]

    t = 0.0
    for turn in turns:
        turn["ts"] = round(t, 1)
        t += 7.5

    return {
        "transcript_id": "seed_synthetic",
        "case_id": None,
        "scenario": "kooperativ",
        "turns": turns,
        "meta": {
            "synthetic": True,
            "note": "Repräsentativer synthetischer Lieferantenwechsel-Anruf (zweite Produktlinie).",
            "demo_only": True,
        },
    }


def write_seed() -> str:
    os.makedirs(TRANSCRIPTS_DIR, exist_ok=True)
    path = os.path.join(TRANSCRIPTS_DIR, "seed.json")
    with open(path, "w", encoding="utf-8") as f:
        json.dump(get_seed(), f, ensure_ascii=False, indent=2)
    # synthetischen Fallback ebenfalls schreiben (nicht überschreibend)
    path_syn = os.path.join(TRANSCRIPTS_DIR, "seed_synthetic.json")
    with open(path_syn, "w", encoding="utf-8") as f:
        json.dump(get_seed_synthetic(), f, ensure_ascii=False, indent=2)
    return path


if __name__ == "__main__":
    p = write_seed()
    print(f"Seed-Transkript (echt, example-4) geschrieben: {os.path.relpath(p)}")
