"""Wochenübersicht als reiner Text. Es wird nichts versendet."""
from __future__ import annotations


def build_week_report(plan: dict, posts: dict, handovers: list[dict], eingabe: dict,
                      budgets: dict[str, int], capacity: dict, created_at: str) -> str:
    L: list[str] = []
    L.append(f"WOCHENÜBERSICHT KW {plan['kw']}  |  {eingabe['betrieb']}")
    L.append(f"Zeitraum: {eingabe['planungswoche']['von']} bis {eingabe['planungswoche']['bis']}   (erstellt {created_at})")
    L.append("HINWEIS: Entwurf für eine E-Mail, NICHT versendet. Übergaben sind SIMULIERT, nichts wurde veröffentlicht.")
    L.append(f"KI-Quelle des Plans: {plan.get('ki_quelle', {}).get('anbieter', 'unbekannt')} (simuliert)")
    L.append("")
    L.append("1. IDEEN")
    for i in plan["ideen"]:
        kanaele = ", ".join(f"{c} {t[8:10]}.{t[5:7]}. {t[11:16]}" for c, t in i["termine"].items())
        aufw = " + ".join(f"{p[-1]} {m} min" for p, m in i["aufwand_min"].items() if m)
        L.append(f"- {i['id']} [{i['rolle']}] {i['thema']}")
        L.append(f"    Format: {i['format']} | Zuständig: {i['owner']} | Aufwand: {aufw}")
        L.append(f"    Kanäle/Termine: {kanaele}")
        L.append(f"    Evidenz: {i['evidenz']} (Kennzahlen unbekannt, kein bestätigter Trend)"
                 if i["evidenz"] != "bestaetigt" else f"    Evidenz: {i['evidenz']}")
    L.append("")
    L.append("2. PERSONENZEITEN (nur Prioritäten, Budget unverändert)")
    for person, c in capacity["personen"].items():
        pct = "n/a" if c["auslastung_prozent"] is None else f"{c['auslastung_prozent']} %"
        L.append(f"- {person}: {c['geplant_min']} von {c['verfuegbar_min']} min ({pct}), Puffer {c['puffer_min']} min, {c['status']}")
    for w in capacity["warnungen"]:
        L.append(f"  WARNUNG: {w}")
    L.append("")
    L.append("3. FREIGABESTATUS")
    if not posts:
        L.append("- Noch keine Entwürfe angelegt.")
    for idea_id, p in sorted(posts.items()):
        ap = p.get("approval")
        freig = f"freigegeben von {ap['approver']} (v{ap['version']}, Hash {ap['content_hash'][:8]})" if ap else "keine gültige Freigabe"
        L.append(f"- {idea_id}: Zustand '{p['state']}', Version {p['version']}, {freig}")
    L.append("")
    L.append("4. SIMULIERTE ÜBERGABEN")
    if not handovers:
        L.append("- Keine.")
    for h in handovers:
        kan = ", ".join(i["channel"] for i in h["items"])
        L.append(f"- {h['idea_id']} v{h['post_version']} -> {h['status']} ({kan}), Schlüssel {h['idempotency_key']}")
    L.append("")
    L.append("5. OFFEN")
    offen = [i["id"] for i in plan["ideen"] if i["rolle"] == "prio" and (i["id"] not in posts or posts[i["id"]]["state"] != "uebergeben")]
    L.append(f"- Prioritäten noch nicht übergeben: {', '.join(offen) if offen else 'keine'}")
    L.append("- Erfolgskennzahlen: unbekannt (keine Messdaten angebunden)")
    return "\n".join(L) + "\n"
