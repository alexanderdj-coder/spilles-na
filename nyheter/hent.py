#!/usr/bin/env python3
"""Henter overskrifter fra RSS-strømmene til NRK og Aftenposten og skriver dem til nyheter.json.

Kjøres av GitHub Actions med jevne mellomrom. Bare overskrift, tidspunkt og kilde lagres.
Feiler én kilde, beholdes overskriftene den hadde fra forrige kjøring.
"""
import json
import sys
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

KILDER = [
    ("NRK", "https://www.nrk.no/toppsaker.rss"),
    ("Aftenposten", "https://www.aftenposten.no/rss"),
]
ANTALL = 6
UT = Path(__file__).resolve().parent.parent / "nyheter.json"


def lokalnavn(tag):
    return tag.rsplit("}", 1)[-1]


def hent(url):
    req = urllib.request.Request(url, headers={"User-Agent": "spilles-na hjemskjerm (privat RSS-leser)"})
    with urllib.request.urlopen(req, timeout=20) as svar:
        rot = ET.fromstring(svar.read())
    saker = []
    for el in rot.iter():
        if lokalnavn(el.tag) not in ("item", "entry"):
            continue
        felt = {lokalnavn(b.tag): (b.text or "").strip() for b in el}
        tittel = " ".join(felt.get("title", "").split())
        if not tittel:
            continue
        tid = ""
        raa = felt.get("pubDate") or felt.get("published") or felt.get("updated") or ""
        if raa:
            try:
                tid = parsedate_to_datetime(raa).astimezone(timezone.utc).isoformat()
            except (TypeError, ValueError):
                try:
                    tid = datetime.fromisoformat(raa.replace("Z", "+00:00")).astimezone(timezone.utc).isoformat()
                except ValueError:
                    tid = ""
        saker.append({"title": tittel[:200], "time": tid})
        if len(saker) >= ANTALL:
            break
    return saker


def main():
    try:
        forrige = {k["name"]: k["items"] for k in json.loads(UT.read_text(encoding="utf-8"))["sources"]}
    except (OSError, ValueError, KeyError, TypeError):
        forrige = {}

    kilder = []
    for navn, url in KILDER:
        try:
            saker = hent(url)
            if not saker:
                raise ValueError("ingen saker i strømmen")
        except Exception as feil:  # nettverk, format osv.: behold forrige
            print(f"{navn}: {feil}", file=sys.stderr)
            saker = forrige.get(navn, [])
        kilder.append({"name": navn, "items": saker})

    nytt = {"sources": kilder}
    try:
        gammelt = json.loads(UT.read_text(encoding="utf-8"))
        gammelt.pop("updated", None)
    except (OSError, ValueError):
        gammelt = None
    if gammelt == nytt:
        print("Ingen endring.")
        return
    nytt["updated"] = datetime.now(timezone.utc).isoformat()
    UT.write_text(json.dumps(nytt, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print("Oppdatert.")


if __name__ == "__main__":
    main()
