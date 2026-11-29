"""API-Tests der vier Pflichtfälle über HTTP.  Benötigt: pip install -r requirements.txt

HINWEIS: Diese Datei wurde geschrieben, aber in der Entwicklungsumgebung NICHT ausgeführt (FastAPI nicht
installierbar). Ohne FastAPI werden die Tests übersprungen. Die Fachlogik ist in tests/test_core.py geprüft.
"""
import tempfile
import unittest

try:
    from fastapi.testclient import TestClient
    from app.main import create_app
    HAS_FASTAPI = True
except ImportError:
    HAS_FASTAPI = False

MEDIA = {"tiktok": {"media_ref": "media/w01_tiktok_v1.mp4"}, "instagram": {"media_ref": "media/w01_instagram_v1.mp4"}}


@unittest.skipUnless(HAS_FASTAPI, "FastAPI nicht installiert")
class TestApi(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.c = TestClient(create_app(data_dir=self._tmp.name))
        self.assertEqual(self.c.post("/plan/generate").status_code, 200)

    def tearDown(self):
        self._tmp.cleanup()

    def freigeben(self):
        self.assertEqual(self.c.post("/posts/W-01/draft").status_code, 200)
        self.assertEqual(self.c.patch("/posts/W-01", json={"editor": "Person B", "changes": MEDIA}).status_code, 200)
        self.assertEqual(self.c.post("/posts/W-01/submit", json={"by": "Person B"}).status_code, 200)
        h = self.c.get("/posts/W-01").json()["content_hash"]
        r = self.c.post("/posts/W-01/approve", json={"approver": "Person A", "content_hash": h})
        self.assertEqual(r.status_code, 200)

    def test_1_genau_einmal(self):
        self.freigeben()
        r1 = self.c.post("/posts/W-01/publish").json()
        r2 = self.c.post("/posts/W-01/publish").json()
        self.assertEqual((r1["status"], r2["status"]), ("uebergeben_simuliert", "bereits_uebergeben"))
        self.assertTrue(r1["payload"]["simulated"])

    def test_2_ohne_freigabe_oder_medien(self):
        self.c.post("/posts/W-01/draft")
        r = self.c.post("/posts/W-01/submit", json={"by": "Person B"})
        self.assertEqual(r.status_code, 422)
        self.assertEqual(r.json()["fehler"]["code"], "UNVOLLSTAENDIG")
        r = self.c.post("/posts/W-01/publish")
        self.assertEqual(r.status_code, 409)
        self.assertFalse(r.json()["ok"])

    def test_3_aenderung_nach_freigabe(self):
        self.freigeben()
        p = self.c.get("/posts/W-01").json()
        r = self.c.patch("/posts/W-01", json={"editor": "Person B", "changes": {"tiktok": {"text": p["variants"]["tiktok"]["text"] + " Neu."}}})
        self.assertEqual(r.json()["state"], "entwurf")
        self.assertIsNone(r.json()["approval"])
        self.assertEqual(self.c.post("/posts/W-01/publish").status_code, 409)

    def test_4_kapazitaet(self):
        r = self.c.post("/plan/capacity", json={"idea_ids": ["W-01", "W-02", "W-03", "R-01"]}).json()
        self.assertFalse(r["ok"])
        self.assertEqual(r["personen"]["Person A"]["status"], "UEBERSCHRITTEN")

    def test_5_health_und_pydantic_eingabevalidierung(self):
        health = self.c.get("/health").json()
        self.assertTrue(health["ok"])
        self.assertEqual(health["database"], {"backend": "json", "connected": True})
        bad_ts = self.c.patch(
            "/posts/W-01",
            json={"editor": "Person B", "changes": {"tiktok": {"scheduled_at": "2026-12-01T17:30:00"}}},
        )
        self.assertEqual(bad_ts.status_code, 422)


if __name__ == "__main__":
    unittest.main()
