"""Durchgängiger Beispiellauf ohne FastAPI.  Start:  python -m scripts.demo

Schreibt nach beispielausgaben/: wochenplan.json, kapazitaet_mit_reserve.json, briefing_W-01.json,
uebergabe_payload_W-01.json, wochenuebersicht_KW49.txt, ablauf.log
Zeitstempel sind fest (2026-11-28 09:00), damit die Ausgaben reproduzierbar sind. KI = Mock (simuliert).
"""
import json
import shutil
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

from app.ai import BASE, MockAIProvider
from app.workflow import Workflow

OUT = BASE / "beispielausgaben"
FIXED = datetime(2026, 11, 28, 9, 0, tzinfo=timezone(timedelta(hours=1)))


def main() -> None:
    OUT.mkdir(exist_ok=True)
    eingabe = json.loads((BASE / "data" / "input.json").read_text("utf-8"))
    tmp = Path(tempfile.mkdtemp())
    wf = Workflow(tmp, MockAIProvider(), eingabe, now=lambda: FIXED)
    log: list[str] = []

    def say(msg: str) -> None:
        log.append(msg)
        print(msg)

    def dump(name: str, obj) -> None:
        (OUT / name).write_text(json.dumps(obj, ensure_ascii=False, indent=2), "utf-8")

    plan = wf.generate_plan()
    dump("wochenplan.json", plan)
    say(f"[1] Plan erzeugt (simuliert): {[i['id'] for i in plan['ideen']]}, Kapazität ok={plan['kapazitaet']['ok']}")
    dump("kapazitaet_mit_reserve.json", wf.capacity(["W-01", "W-02", "W-03", "R-01"]))
    say("[2] Kapazität mit zusätzlicher Reserve R-01 geprüft -> Warnung für Person A (kapazitaet_mit_reserve.json)")

    dump("briefing_W-01.json", wf.generate_briefing("W-01"))
    say("[3] Briefing W-01 erzeugt und validiert (briefing_W-01.json)")

    # W-01: kompletter Weg bis zur simulierten Übergabe
    wf.create_draft("W-01")
    wf.edit("W-01", "Person B", {"tiktok": {"media_ref": "media/w01_tiktok_v1.mp4"},
                                 "instagram": {"media_ref": "media/w01_instagram_v1.mp4"}})
    wf.submit("W-01", "Person B")
    h = wf.get_post("W-01")["content_hash"]
    wf.approve("W-01", "Person A", h)
    r1 = wf.publish("W-01")
    r2 = wf.publish("W-01")
    dump("uebergabe_payload_W-01.json", r1["payload"])
    say(f"[4] W-01: freigegeben (Hash {h[:12]}…) -> {r1['status']}; erneuter Lauf -> {r2['status']}")

    # W-02: zur Prüfung, W-03: nur Entwurf (Medien fehlen), damit die Übersicht verschiedene Zustände zeigt
    wf.create_draft("W-02")
    wf.edit("W-02", "Person A", {"instagram": {"media_ref": "media/w02_karussell_v1.zip"},
                                 "facebook": {"media_ref": "media/w02_post_v1.png"}})
    wf.submit("W-02", "Person A")
    wf.create_draft("W-03")
    say("[5] W-02 zur Prüfung, W-03 Entwurf (Medienreferenz fehlt noch)")

    text = wf.weekly_report()
    (OUT / "wochenuebersicht_KW49.txt").write_text(text, "utf-8")
    say("[6] Wochenübersicht geschrieben (wochenuebersicht_KW49.txt), NICHT versendet")
    (OUT / "ablauf.log").write_text("\n".join(log) + "\n", "utf-8")
    shutil.rmtree(tmp)


if __name__ == "__main__":
    main()
