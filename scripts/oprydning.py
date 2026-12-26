"""Bestiller en webshop-oprydning hos hele leverandører. Den kørende app udfører den (se src/butiksdata/oprydning_bestilling.py).

  python -m scripts.oprydning find sisters noa          leverandørernes numre og antal varer
  python -m scripts.oprydning vis 237 67 --krav udsolgt    det, der vil ske. Bestiller intet
  python -m scripts.oprydning bestil 237 67 --krav udsolgt --antal 412 --af Brian
  python -m scripts.oprydning bestil --fil liste.csv --antal 1885 --af Brian     netop de varer (kolonnen produkt_id)
  python -m scripts.oprydning status
  python -m scripts.oprydning stop
  python -m scripts.oprydning salgspause --til "28-12-2026 10:00"    butikken holder lukket: salgstallene hentes ikke, og begge
                                                                     DDD-maskiner rydder op hele døgnet. --til nu ophæver pausen

Bestil kun leverandører, Brian selv har nævnt. --krav:
  stille   0 på lager og ingen handel i 13 måneder (hvis intet er skrevet)
  udsolgt  0 på lager er nok
  intet    alle varer, også dem på lager
"""
import argparse
import csv
import sys
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.butiksdata.oprydning_bestilling import Bestillinger  # noqa: E402
from src.butiksdata.produkter import INTET, STILLE, UDSOLGT, Produkter  # noqa: E402
from src.butiksdata.varemodtagelse import Varemodtagelser  # noqa: E402
from src.butiksdata.webshop_oprydning import OprydningFejl  # noqa: E402
from src.butiksdata.tjeneste import DddHentning  # noqa: E402
from src.config import hent_indstillinger  # noqa: E402
from src.db import DK  # noqa: E402


def laes_fil(sti: str) -> list[int]:
    with open(sti, encoding="utf-8-sig", newline="") as f:
        foerste = f.readline()
        f.seek(0)
        return [int(r["produkt_id"]) for r in csv.DictReader(f, delimiter=";" if ";" in foerste else ",")]


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Bestil en webshop-oprydning hos hele leverandører.")
    p.add_argument("handling", choices=("find", "vis", "bestil", "status", "stop", "salgspause"))
    p.add_argument("leverandoer", nargs="*")
    p.add_argument("--krav", choices=(STILLE, UDSOLGT, INTET), default=STILLE)
    p.add_argument("--fil", default="")
    p.add_argument("--antal", type=int, default=-1)
    p.add_argument("--af", default="")
    p.add_argument("--til", default="")
    a = p.parse_args(argv)
    ind = hent_indstillinger()
    mappe = ind.data_dir
    if a.handling == "salgspause":
        ddd = DddHentning(ind)
        if a.til:
            try:
                ddd.saet_salgspause(None if a.til == "nu" else datetime.strptime(a.til, "%d-%m-%Y %H:%M").replace(tzinfo=DK))
            except ValueError:
                print('Skriv tidspunktet som "28-12-2026 10:00".')
                return 1
        til = ddd.salgspause()
        print(f"Salgstallene er på pause til {til:%d-%m-%Y kl. %H:%M}." if til else "Salgstallene er ikke på pause.")
        return 0
    b = Bestillinger(mappe, Produkter(mappe))
    if a.handling == "stop":
        print("Oprydningen er stoppet. Et job, der er i gang, stopper inden for et par minutter." if b.stop() else "Der er ingen oprydning i gang.")
        return 0
    if a.handling == "status":
        for s in reversed(b.liste()):
            print(f"{s['id']} {s['status']}: {s['levnavn']}\n  {s['besked']}\n  Job: {s['job']}")
        if not b.liste():
            print("Der er ikke bestilt noget.")
        return 0
    navne = {l["nr"]: l["navn"] for l in Varemodtagelser(mappe).leverandoerer()}
    if a.handling == "find":
        valgt = {n: t for n, t in navne.items() if any(x.lower() in t.lower() for x in a.leverandoer)}
    else:
        valgt = {int(x): navne[int(x)] for x in a.leverandoer if x.isdigit() and int(x) in navne}
        if bool(valgt) == bool(a.fil) or len(valgt) != len(a.leverandoer):
            print("Skriv enten leverandørernes numre eller --fil. Find numrene med: find <navn>")
            return 1
    if a.handling == "find":
        stille, udsolgt, alle = (b.antal(list(valgt), k) for k in (STILLE, UDSOLGT, INTET))
        for n, t in valgt.items():
            print(f"{n}: {t}. {alle[n]} varer, {udsolgt[n]} med 0 på lager, {stille[n]} uden kendt handel i 13 måneder")
        return 0
    ider = laes_fil(a.fil) if a.fil else []
    if ider:
        print(f"{len(set(ider))} varer i filen. {b.antal_af(ider, a.krav)} af dem kan ryddes op.")
    else:
        antal = b.antal(list(valgt), a.krav)
        for n, t in valgt.items():
            print(f"{n}: {t}. {antal[n]} varer")
        print(f"I alt {sum(antal.values())} varer.")
    if a.handling == "bestil":
        if not a.af:
            print("Skriv, hvem der har bestilt det: --af <navn>")
            return 1
        try:
            print(f"Bestilling {b.bestil(valgt, a.krav, a.antal, a.af, ider)} er lagt. Appen går i gang inden for et par minutter.")
        except OprydningFejl as e:
            print(e)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
