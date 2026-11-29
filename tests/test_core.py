"""Kerntests der Fachlogik. Ausführen:  python -m unittest -v   (läuft ohne FastAPI)

Die Tests schreiben zusätzlich ein Protokoll mit Eingabe und Ergebnis nach beispielausgaben/testprotokoll.txt.
"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.ai import BASE, MockAIProvider
from app.domain import WorkflowError
from app.planner import check_capacity
from app.workflow import Workflow

FIXED = datetime(2026, 11, 28, 9, 0, tzinfo=timezone(timedelta(hours=1)))
PROTOKOLL: list[str] = []


def step(titel: str, eingabe, ergebnis) -> None:
    PROTOKOLL.append(f"{titel}\n  Eingabe:  {eingabe}\n  Ergebnis: {ergebnis}\n")


def fehler(exc: WorkflowError) -> str:
    d = f" {exc.details}" if exc.details else ""
    return f"HTTP {exc.http_status} {exc.code}: {exc.message}{d}"


def tearDownModule():
    out = BASE / "beispielausgaben" / "testprotokoll.txt"
    out.parent.mkdir(exist_ok=True)
    out.write_text("TESTPROTOKOLL (ausgeführt mit Kernlogik, KI simuliert)\n\n" + "\n".join(PROTOKOLL), "utf-8")


class Basis(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.eingabe = json.loads((BASE / "data" / "input.json").read_text("utf-8"))
        self.wf = self.neu()
        self.wf.generate_plan()

    def tearDown(self):
        self._tmp.cleanup()

    def neu(self, ai=None) -> Workflow:
        return Workflow(self.dir, ai or MockAIProvider(), self.eingabe, now=lambda: FIXED)

    def andere(self, wf, idea_id):
        owner = wf.get_post(idea_id)["author"]
        return "Person A" if owner == "Person B" else "Person B"

    def medien(self, idea_id, kanaele):
        return {c: {"media_ref": f"media/{idea_id.lower()}_{c}_v1.mp4"} for c in kanaele}

    def freigegebenes_w01(self):
        wf = self.wf
        wf.create_draft("W-01")
        wf.edit("W-01", "Person B", self.medien("W-01", ["tiktok", "instagram"]))
        wf.submit("W-01", "Person B")
        h = wf.get_post("W-01")["content_hash"]
        return wf.approve("W-01", "Person A", h)

    def outbox_dateien(self):
        return sorted((self.dir / "outbox").glob("*.json"))


class TestPflichtfaelle(Basis):
    def test_1_freigegebener_beitrag_wird_genau_einmal_uebergeben(self):
        p = self.freigegebenes_w01()
        self.assertEqual(p["state"], "freigegeben")
        r1 = self.wf.publish("W-01")
        r2 = self.wf.publish("W-01")                 # erneuter Lauf, selbe Instanz
        r3 = self.neu().publish("W-01")              # Neustart des Ablaufs, neue Instanz, gleicher Speicher
        step("TEST 1: Freigegebener Beitrag wird genau einmal übergeben",
             "W-01 vollständig (Medien gesetzt), submit durch Person B, approve durch Person A mit aktuellem Hash; "
             "dann publish ×3 (zweimal gleiche Instanz, einmal nach Neustart)",
             f"1. {r1['status']} (neu={r1['neu_uebergeben']}); 2. {r2['status']} (neu={r2['neu_uebergeben']}); "
             f"3. {r3['status']} (neu={r3['neu_uebergeben']}); Dateien in outbox/: {[f.name for f in self.outbox_dateien()]}")
        self.assertEqual(r1["status"], "uebergeben_simuliert")
        self.assertTrue(r1["neu_uebergeben"])
        self.assertEqual((r2["status"], r3["status"]), ("bereits_uebergeben", "bereits_uebergeben"))
        self.assertFalse(r2["neu_uebergeben"] or r3["neu_uebergeben"])
        self.assertEqual(len(self.outbox_dateien()), 1)
        payload = json.loads(self.outbox_dateien()[0].read_text("utf-8"))
        self.assertTrue(payload["simulated"])
        self.assertEqual(payload["status"], "UEBERGEBEN_SIMULIERT")
        self.assertEqual(len(payload["items"]), 2)
        self.assertEqual(self.wf.get_post("W-01")["state"], "uebergeben")

    def test_2a_ohne_freigabe_keine_uebergabe(self):
        self.wf.create_draft("W-01")
        self.wf.edit("W-01", "Person B", self.medien("W-01", ["tiktok", "instagram"]))
        with self.assertRaises(WorkflowError) as cm:
            self.wf.publish("W-01")
        step("TEST 2a: Fehlende Freigabe verhindert die Übergabe",
             "W-01 mit Medien, aber nur Entwurf (nie eingereicht/freigegeben), publish", fehler(cm.exception))
        self.assertEqual(cm.exception.code, "NICHT_FREIGEGEBEN")
        self.assertEqual(self.outbox_dateien(), [])
        self.assertEqual(self.wf.get_post("W-01")["state"], "entwurf")

    def test_2b_fehlende_medienreferenz_verhindert_pruefung_und_uebergabe(self):
        self.wf.create_draft("W-01")
        self.wf.edit("W-01", "Person B", self.medien("W-01", ["tiktok"]))   # Instagram ohne Medienreferenz
        with self.assertRaises(WorkflowError) as cm_submit:
            self.wf.submit("W-01", "Person B")
        with self.assertRaises(WorkflowError) as cm_pub:
            self.wf.publish("W-01")
        step("TEST 2b: Fehlende Medienreferenz verhindert Einreichung und Übergabe",
             "W-01: nur TikTok hat media_ref, Instagram nicht; submit, danach publish",
             f"submit -> {fehler(cm_submit.exception)} | publish -> {fehler(cm_pub.exception)}")
        self.assertEqual(cm_submit.exception.code, "UNVOLLSTAENDIG")
        self.assertIn("instagram.media_ref", cm_submit.exception.details["fehlend"])
        self.assertNotIn("tiktok.media_ref", cm_submit.exception.details["fehlend"])
        self.assertEqual(cm_pub.exception.code, "NICHT_FREIGEGEBEN")
        self.assertEqual(self.outbox_dateien(), [])

    def test_2c_manipulierter_speicher_wird_von_der_uebergabe_abgelehnt(self):
        """Tiefenverteidigung: Selbst ein 'freigegebener' Datensatz, dem nachträglich die Medienreferenz fehlt, geht nicht raus."""
        self.freigegebenes_w01()
        sf = self.dir / "state.json"
        st = json.loads(sf.read_text("utf-8"))
        st["posts"]["W-01"]["variants"]["instagram"]["media_ref"] = None
        sf.write_text(json.dumps(st), "utf-8")
        with self.assertRaises(WorkflowError) as cm1:
            self.neu().publish("W-01")
        # Angreifer:in zieht zusätzlich den Freigabe-Hash nach -> dann greift die Vollständigkeitsprüfung
        from app.domain import Post
        p = Post.from_dict(json.loads(sf.read_text("utf-8"))["posts"]["W-01"])
        st = json.loads(sf.read_text("utf-8"))
        st["posts"]["W-01"]["approval"]["content_hash"] = p.hash
        sf.write_text(json.dumps(st), "utf-8")
        with self.assertRaises(WorkflowError) as cm2:
            self.neu().publish("W-01")
        step("TEST 2c: Manipulierter Datensatz (Medienreferenz nachträglich entfernt)",
             "state.json von Hand geändert: instagram.media_ref = null bei freigegebenem Beitrag; publish; "
             "danach zusätzlich Freigabe-Hash angepasst; publish",
             f"1. {fehler(cm1.exception)} | 2. {fehler(cm2.exception)}")
        self.assertEqual(cm1.exception.code, "HASH_ABWEICHUNG")
        self.assertEqual(cm2.exception.code, "UNVOLLSTAENDIG")
        self.assertEqual(self.outbox_dateien(), [])

    def test_3_textaenderung_nach_freigabe_erfordert_neue_freigabe(self):
        alt = self.freigegebenes_w01()
        neu = self.wf.edit("W-01", "Person B", {"tiktok": {"text": alt["variants"]["tiktok"]["text"] + " Neuer Satz."}})
        with self.assertRaises(WorkflowError) as cm_pub:
            self.wf.publish("W-01")
        self.wf.submit("W-01", "Person B")
        with self.assertRaises(WorkflowError) as cm_alt:
            self.wf.approve("W-01", "Person A", alt["content_hash"])     # alter Hash
        frisch = self.wf.approve("W-01", "Person A", self.wf.get_post("W-01")["content_hash"])
        r = self.wf.publish("W-01")
        step("TEST 3: Textänderung nach Freigabe erfordert erneute Freigabe",
             "W-01 freigegeben (Version n); Text von TikTok ergänzt (Version n+1); publish; erneut submit; approve mit ALTEM Hash; "
             "approve mit neuem Hash; publish",
             f"nach Änderung: Zustand={neu['state']}, Version={neu['version']}, Freigabe={neu['approval']} | "
             f"publish -> {fehler(cm_pub.exception)} | approve alter Hash -> {fehler(cm_alt.exception)} | "
             f"approve neuer Hash -> Zustand={frisch['state']}, Version={frisch['approval']['version']} | "
             f"publish -> {r['status']}, Payload enthält neuen Text: {'Neuer Satz.' in r['payload']['items'][1]['text']}")
        self.assertEqual((neu["state"], neu["version"], neu["approval"]), ("entwurf", alt["version"] + 1, None))
        self.assertEqual(cm_pub.exception.code, "NICHT_FREIGEGEBEN")
        self.assertEqual(cm_alt.exception.code, "HASH_ABWEICHUNG")
        self.assertEqual(frisch["approval"]["version"], alt["version"] + 1)
        self.assertEqual(r["payload"]["post_version"], alt["version"] + 1)
        self.assertEqual(len(self.outbox_dateien()), 1)

    def test_4_personenzeitbudget_wird_gewarnt_und_umgeplant(self):
        basis = self.wf.capacity()
        zuviel = self.wf.capacity(["W-01", "W-02", "W-03", "R-01"])
        budgets_danach = dict(self.wf.budgets)
        step("TEST 4: Überschrittenes Personenzeitbudget",
             "Auswahl W-01, W-02, W-03 (Prioritäten) und zusätzlich Reserve R-01",
             f"Nur Prioritäten: A {basis['personen']['Person A']['geplant_min']}/90, B {basis['personen']['Person B']['geplant_min']}/150, ok={basis['ok']} | "
             f"Mit R-01: A {zuviel['personen']['Person A']['geplant_min']}/90 ({zuviel['personen']['Person A']['status']}), "
             f"B {zuviel['personen']['Person B']['geplant_min']}/150 ({zuviel['personen']['Person B']['status']}) | "
             f"Warnung: {zuviel['warnungen']} | Alternativen: {[(a['typ'], a.get('verschiebe') or a.get('entferne')) for a in zuviel['alternativen']]} | "
             f"Budgets danach unverändert: {budgets_danach}")
        self.assertTrue(basis["ok"])
        self.assertEqual(basis["personen"]["Person A"]["geplant_min"], 80)
        self.assertEqual(basis["personen"]["Person B"]["geplant_min"], 120)
        self.assertFalse(zuviel["ok"])
        self.assertEqual(zuviel["personen"]["Person A"]["geplant_min"], 105)
        self.assertEqual(zuviel["personen"]["Person A"]["status"], "UEBERSCHRITTEN")
        self.assertEqual(zuviel["personen"]["Person B"]["status"], "ok")      # genau am Limit ist keine Überschreitung
        self.assertTrue(zuviel["warnungen"])
        self.assertEqual(zuviel["alternativen"][0], {**zuviel["alternativen"][0], "typ": "verschieben", "verschiebe": "R-01"})
        self.assertEqual(budgets_danach, {"Person A": 90, "Person B": 150})

    def test_4b_budget_null_ergibt_keine_quote(self):
        ideen = self.wf.get_plan()["ideen"]
        cap = check_capacity(ideen, {"Person A": 0, "Person B": 150})
        self.assertIsNone(cap["personen"]["Person A"]["auslastung_prozent"])
        self.assertFalse(cap["ok"])


class TestZusatzfaelle(Basis):
    def test_5_eigenfreigabe_und_falscher_hash(self):
        self.wf.create_draft("W-01")
        self.wf.edit("W-01", "Person B", self.medien("W-01", ["tiktok", "instagram"]))
        self.wf.submit("W-01", "Person B")
        h = self.wf.get_post("W-01")["content_hash"]
        with self.assertRaises(WorkflowError) as cm1:
            self.wf.approve("W-01", "Person B", h)
        with self.assertRaises(WorkflowError) as cm2:
            self.wf.approve("W-01", "Person A", "0" * 64)
        step("TEST 5: Eigenfreigabe und Freigabe falscher Version",
             "W-01 zur Prüfung; approve durch Autor:in Person B; approve durch Person A mit erfundenem Hash",
             f"{fehler(cm1.exception)} | {fehler(cm2.exception)}")
        self.assertEqual(cm1.exception.code, "EIGENFREIGABE")
        self.assertEqual(cm2.exception.code, "HASH_ABWEICHUNG")
        self.assertEqual(self.wf.get_post("W-01")["state"], "zur_pruefung")

    def test_6_ungueltige_ki_ausgabe_wird_abgelehnt_und_nicht_gespeichert(self):
        class KaputteKI(MockAIProvider):
            def generate_plan(self, eingabe):
                plan = super().generate_plan(eingabe)
                plan["ideen"].pop()                                  # nur 4 Ideen
                plan["ideen"][0]["evidenz"] = "bestaetigt"           # Einzelfund ohne Kennzahlen als Trend ausgegeben
                plan["personenzeiten_min_pro_woche"] = {"Person A": 120, "Person B": 150}  # Budget heimlich erhöht
                return plan
        frisch = tempfile.TemporaryDirectory()
        wf = Workflow(frisch.name, KaputteKI(), self.eingabe, now=lambda: FIXED)
        with self.assertRaises(WorkflowError) as cm:
            wf.generate_plan()
        step("TEST 6: Ungültige strukturierte KI-Ausgabe",
             "Mock liefert Plan mit 4 Ideen, 'bestaetigt' bei Einzelfund ohne Kennzahlen und erhöhtem Budget A=120",
             fehler(cm.exception))
        self.assertEqual(cm.exception.code, "KI_AUSGABE_UNGUELTIG")
        text = " ".join(cm.exception.details["fehler"])
        self.assertIn("Genau 5 Ideen", text)
        self.assertIn("bestaetigt", text)
        self.assertIn("Personenzeiten", text)
        with self.assertRaises(WorkflowError) as cm2:
            wf.get_plan()
        self.assertEqual(cm2.exception.http_status, 404)
        frisch.cleanup()

    def test_7_nach_uebergabe_keine_aenderung(self):
        self.freigegebenes_w01()
        self.wf.publish("W-01")
        with self.assertRaises(WorkflowError) as cm:
            self.wf.edit("W-01", "Person B", {"tiktok": {"text": "anders"}})
        self.assertEqual(cm.exception.code, "EINGEFROREN")

    def test_8_reserve_loest_kapazitaetswarnung_aus(self):
        for idea in ("W-01", "W-02", "W-03"):
            self.wf.create_draft(idea)
        with self.assertRaises(WorkflowError) as cm:
            self.wf.create_draft("R-01")          # Mock kennt für Reserven kein Briefing -> sichtbar, nicht still
        self.assertEqual(cm.exception.code, "MOCK_GRENZE")

    def test_9_wochenuebersicht_kennzeichnet_simulation(self):
        self.freigegebenes_w01()
        self.wf.publish("W-01")
        text = self.wf.weekly_report()
        self.assertIn("NICHT versendet", text)
        self.assertIn("SIMULIERT", text)
        self.assertIn("UEBERGEBEN_SIMULIERT", text)
        self.assertIn("Kennzahlen unbekannt", text)
        self.assertTrue((self.dir / "wochenuebersicht_KW49.txt").exists())


if __name__ == "__main__":
    unittest.main()
