"""Bestiller en webshop-oprydning hos hele leverandører. Den kørende app udfører den (se src/butiksdata/oprydning_bestilling.py).

  python -m scripts.oprydning find sisters noa          leverandørernes numre og antal varer
  python -m scripts.oprydning vis 237 67 --kun-lager    det, der vil ske. Bestiller intet
  python -m scripts.oprydning bestil 237 67 --kun-lager --antal 412 --af Brian
  python -m scripts.oprydning status
  python -m scripts.oprydning stop

Bestil kun leverandører, Brian selv har nævnt. --kun-lager: 0 på lager er nok, uden reglen om 13 måneder.
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from src.butiksdata.oprydning_bestilling import Bestillinger  # noqa: E402
from src.butiksdata.produkter import Produkter  # noqa: E402
from src.butiksdata.varemodtagelse import Varemodtagelser  # noqa: E402
from src.butiksdata.webshop_oprydning import OprydningFejl  # noqa: E402
from src.config import hent_indstillinger  # noqa: E402


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Bestil en webshop-oprydning hos hele leverandører.")
    p.add_argument("handling", choices=("find", "vis", "bestil", "status", "stop"))
    p.add_argument("leverandoer", nargs="*")
    p.add_argument("--kun-lager", action="store_true")
    p.add_argument("--antal", type=int, default=-1)
    p.add_argument("--af", default="")
    a = p.parse_args(argv)
    mappe = hent_indstillinger().data_dir
    b = Bestillinger(mappe, Produkter(mappe))
    if a.handling == "stop":
        print("Oprydningen er stoppet. Et job, der er i gang, stopper inden for et par minutter." if b.stop() else "Der er ingen oprydning i gang.")
        return 0
    if a.handling == "status":
        s = b.seneste()
        print(f"{s['status']}: {s['levnavn']}\n{s['besked']}\nJob: {s['job']}" if s else "Der er ikke bestilt noget.")
        return 0
    navne = {l["nr"]: l["navn"] for l in Varemodtagelser(mappe).leverandoerer()}
    if a.handling == "find":
        valgt = {n: t for n, t in navne.items() if any(x.lower() in t.lower() for x in a.leverandoer)}
    else:
        valgt = {int(x): navne[int(x)] for x in a.leverandoer if x.isdigit() and int(x) in navne}
        if not valgt or len(valgt) != len(a.leverandoer):
            print("Skriv leverandørernes numre. Find dem med: find <navn>")
            return 1
    if a.handling == "find":
        stille, alle = b.antal(list(valgt), False), b.antal(list(valgt), True)
        for n, t in valgt.items():
            print(f"{n}: {t}. {alle[n]} varer med 0 på lager, {stille[n]} uden kendt handel i 13 måneder")
        return 0
    antal = b.antal(list(valgt), a.kun_lager)
    for n, t in valgt.items():
        print(f"{n}: {t}. {antal[n]} varer")
    print(f"I alt {sum(antal.values())} varer.")
    if a.handling == "bestil":
        if not a.af:
            print("Skriv, hvem der har bestilt det: --af <navn>")
            return 1
        try:
            print(f"Bestilling {b.bestil(valgt, a.kun_lager, a.antal, a.af)} er lagt. Appen går i gang inden for et par minutter.")
        except OprydningFejl as e:
            print(e)
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
