#!/usr/bin/env python3
"""Henter dagens avtaler fra en delt kalender (ICS) og lagrer dem KRYPTERT i kalender.json.

Kjøres av GitHub Actions. Kalenderlenken og passordet ligger som hemmeligheter i repoet
(KALENDER_URL og KALENDER_PASSORD) og står aldri i koden eller i det som lagres.
Bare tittel og klokkeslett for avtalene i dag og i morgen tas med, pluss nedtelling til
bursdager de neste 90 dagene. Alt krypteres med AES-256-GCM
før det skrives. Uten passordet er kalender.json uleselig.
"""
import base64
import json
import os
import re
import sys
import urllib.request
from datetime import date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import icalendar
import recurring_ical_events
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

OSLO = ZoneInfo("Europe/Oslo")
UT = Path(__file__).resolve().parent.parent / "kalender.json"
RUNDER = 150000
MAKS = 12
BURSDAG = re.compile(r"bursdag|fødselsdag|birthday", re.IGNORECASE)
SKOLEFRI = re.compile(r"ferie \(skolen\)|skolefri", re.IGNORECASE)
SKOLEDAG = UT.parent / "skoledag"


def b64(b):
    return base64.b64encode(b).decode("ascii")


def nokkel(passord, salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32, salt=salt, iterations=RUNDER).derive(passord.encode("utf-8"))


def til_oslo(verdi):
    """Gjør DTSTART/DTEND om til (datetime i Oslo-tid, er_heldags)."""
    if isinstance(verdi, datetime):
        if verdi.tzinfo is None:
            verdi = verdi.replace(tzinfo=OSLO)
        return verdi.astimezone(OSLO), False
    return datetime.combine(verdi, time.min, tzinfo=OSLO), True


def dagens_avtaler(kal, dag):
    start = datetime.combine(dag, time.min, tzinfo=OSLO)
    slutt = start + timedelta(days=1)
    ut = []
    for ev in recurring_ical_events.of(kal).between(start, slutt):
        if str(ev.get("STATUS", "")).upper() == "CANCELLED":
            continue
        tittel = " ".join(str(ev.get("SUMMARY", "")).split())[:120] or "Avtale"
        s, heldags = til_oslo(ev["DTSTART"].dt)
        if ev.get("DTEND") is not None:
            e, _ = til_oslo(ev["DTEND"].dt)
        else:
            e = s + (timedelta(days=1) if heldags else timedelta(0))
        if e <= start or s >= slutt:
            continue
        hele = heldags or (s <= start and e >= slutt)
        ut.append({
            "title": tittel,
            "allDay": hele,
            "start": "" if hele or s < start else s.strftime("%H:%M"),
            "end": "" if hele or e > slutt or e == s else e.strftime("%H:%M"),
        })
    ut.sort(key=lambda a: (not a["allDay"], a["start"], a["title"].lower()))
    return ut[:MAKS]


def nedtellinger(kal, dag, dager=90, maks=2):
    """Bursdager de neste dagene: tittel og antall dager igjen."""
    start = datetime.combine(dag, time.min, tzinfo=OSLO)
    funnet = {}
    for ev in recurring_ical_events.of(kal).between(start, start + timedelta(days=dager)):
        tittel = " ".join(str(ev.get("SUMMARY", "")).split())[:60]
        if not tittel or not BURSDAG.search(tittel):
            continue
        s, _ = til_oslo(ev["DTSTART"].dt)
        igjen = (s.date() - dag).days
        if igjen < 0:
            continue
        if tittel not in funnet or igjen < funnet[tittel]:
            funnet[tittel] = igjen
    par = sorted(funnet.items(), key=lambda p: (p[1], p[0].lower()))[:maks]
    return [{"title": t, "days": d} for t, d in par]


def skriv_skoledager(dager):
    """Legger ut én åpen, tom-aktig fil per skoledag (i dag og i morgen), med navn DD-MM-ÅÅÅÅ.txt.

    Homey spør etter dagens fil: finnes den, er det skoledag. Ingenting fra kalenderen står i filene;
    det eneste som kan leses ut, er om dagen er en skoledag. Skolefri er helg, eller en avtale med
    «ferie (skolen)» eller «skolefri» i tittelen.
    """
    SKOLEDAG.mkdir(exist_ok=True)
    behold = set()
    for dag, avtaler in dager:
        if dag.weekday() < 5 and not any(SKOLEFRI.search(a["title"]) for a in avtaler):
            behold.add(dag.strftime("%d-%m-%Y") + ".txt")
    for f in SKOLEDAG.glob("*.txt"):
        if f.name not in behold and f.name != "LESMEG.txt":
            f.unlink()
    for navn in behold:
        (SKOLEDAG / navn).write_text("skoledag\n", encoding="utf-8")


def les_forrige(passord):
    try:
        d = json.loads(UT.read_text(encoding="utf-8"))
        salt = base64.b64decode(d["salt"])
        klartekst = AESGCM(nokkel(passord, salt)).decrypt(base64.b64decode(d["iv"]), base64.b64decode(d["ct"]), None)
        return salt, json.loads(klartekst)
    except Exception:
        return None, None


def main():
    url = os.environ.get("KALENDER_URL", "").strip()
    passord = os.environ.get("KALENDER_PASSORD", "").strip()
    if not url or not passord:
        print("Kalender er ikke satt opp (mangler KALENDER_URL eller KALENDER_PASSORD). Hopper over.")
        return
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not url.lower().startswith("https://"):
        print("KALENDER_URL må starte med https:// eller webcal://", file=sys.stderr)
        sys.exit(1)

    dag = datetime.now(OSLO).date()
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "spilles-na hjemskjerm (privat kalenderleser)"})
        with urllib.request.urlopen(req, timeout=30) as svar:
            ics = svar.read()
        kal = icalendar.Calendar.from_ical(ics)
        avtaler = dagens_avtaler(kal, dag)
        i_morgen = dag + timedelta(days=1)
        avtaler_i_morgen = dagens_avtaler(kal, i_morgen)
        teller = nedtellinger(kal, dag)
    except Exception as feil:
        # Skriv aldri ut lenken eller innholdet. Behold forrige fil.
        print(f"Kunne ikke hente eller lese kalenderen ({type(feil).__name__}). Beholder forrige.", file=sys.stderr)
        return

    skriv_skoledager([(dag, avtaler), (i_morgen, avtaler_i_morgen)])

    nytt = {
        "date": dag.isoformat(),
        "events": avtaler,
        "tomorrow": {"date": i_morgen.isoformat(), "events": avtaler_i_morgen},
        "countdowns": teller,
    }
    salt, forrige = les_forrige(passord)
    if forrige == nytt:
        print("Ingen endring.")
        return
    if salt is None:
        salt = os.urandom(16)
    iv = os.urandom(12)
    ct = AESGCM(nokkel(passord, salt)).encrypt(iv, json.dumps(nytt, ensure_ascii=False).encode("utf-8"), None)
    UT.write_text(json.dumps({"v": 1, "kdf": "PBKDF2-SHA256", "rounds": RUNDER, "salt": b64(salt), "iv": b64(iv), "ct": b64(ct)}) + "\n", encoding="utf-8")
    print(f"Oppdatert: {len(avtaler)} avtale(r) i dag, {len(avtaler_i_morgen)} i morgen.")


if __name__ == "__main__":
    main()
