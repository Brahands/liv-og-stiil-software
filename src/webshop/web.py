"""Området Webshop. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

import threading
from collections import Counter
from datetime import date, timedelta
from typing import Literal
from urllib.parse import urlsplit

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import omraader
from ..butiksdata.egne_billeder import BilledFejl
from ..butiksdata.produkter import WEB_TEKST, farver
from ..butiksdata.webshop_web import levnavne
from ..db import DK, nu, plus_maaneder
from ..integrationer.sumoshop import SumoFejl
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .varer import STATUS, WebshopVarer

MAKS_VIST = 100
SIDER = {"nye": "/webshop/nye", "vedligehold": "/webshop/vedligehold"}
router = APIRouter(prefix="/webshop", dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


def _varer(request: Request) -> WebshopVarer:
    return WebshopVarer(request.app.state.egne_billeder)


def _faelles(request: Request, lev: str) -> dict:
    navne = levnavne(request)
    b = request.app.state.produktbilleder
    return {"navne": navne, "lev": lev, "web_tekst": WEB_TEKST, "maks": MAKS_VIST, "henter": b.arbejder.locked(), "hentebesked": b.besked,
            "leverandoerer": sorted(((x["levnr"], navne.get(x["levnr"], f"Leverandør {x['levnr']}")) for x in request.app.state.produkter.leverandoerer()),
                                    key=lambda x: x[1].lower())}


def _til_webshoppen(varer: list[dict]) -> list[dict]:
    """Uden flueben i DDD skal en ny vare ikke i webshoppen."""
    return [x for x in varer if x["sumo"] or x["web"] != "nej"]


def _forloeb(request: Request, **kendt: int) -> list[dict]:
    """De tre trin med antal. kendt: antal, siden allerede har regnet ud."""
    v = _varer(request)
    tael = {"nye": lambda: len(_til_webshoppen(v.aabne(nu().astimezone(DK).date()))), "uden": lambda: len(v.uden_billeder()), "klar": lambda: len(v.klar())}
    antal = {k: kendt[k] if k in kendt else f() for k, f in tael.items()}
    return [{"navn": "1. Nye varer", "href": "/webshop/vedligehold", "antal": antal["nye"], "tekst": "skal gøres klar"},
            {"navn": "2. Find billeder", "href": "/webshop/uden-billeder", "antal": antal["uden"], "tekst": "varer mangler billede"},
            {"navn": "3. Læg i SUMOshop", "href": "/webshop/klar", "antal": antal["klar"], "tekst": "venter på SUMOshop"}]


def _dato(t: str) -> date | None:
    try:
        return date.fromisoformat(t)
    except ValueError:
        return None


@router.get("")
def forside(request: Request):
    o, antal = omraader.aktuelt("/webshop"), {t["href"]: t["antal"] for t in _forloeb(request)}
    return vis(request, "omraade_forside.html", omraade={**o, "undersider": [
        {**u, "navn": f"{u['navn']} ({antal[u['href']]})"} if u["href"] in antal else u for u in o["undersider"]]})


def _navn(navne: dict, nr: int) -> str:
    return navne.get(nr, f"Leverandør {nr}")


@router.get("/uden-billeder")
def uden_billeder(request: Request, lev: str = "", lager: str = "ja", vises: str = ""):
    """Begynder med leverandørerne. Er en valgt, vises dens varer og kun dens egne billedsteder. lev=alle: alle samlet."""
    nr, vises = int(lev) if lev.isdigit() else None, vises if vises in ("ja", "nej") else ""
    f = _faelles(request, lev)
    e = request.app.state.egne_billeder
    varer = _varer(request).uden_billeder(nr, lager, vises)
    steder = e.billedsteder(f["navne"])
    if nr is None and lev != "alle":
        antal = Counter(v["levnr"] for v in varer)
        oversigt = [{"nr": n, "navn": _navn(f["navne"], n), "antal": a, "steder": steder.get(n, [])} for n, a in antal.items()]
        return vis(request, "webshop/uden_billeder_oversigt.html", oversigt=sorted(oversigt, key=lambda x: (-x["antal"], x["navn"].lower())),
                   ialt=len(varer), lager=lager, vises=vises, forloeb=_forloeb(request), **f)
    lb, fundet = request.app.state.leverandoerbilleder, []
    if nr is not None:
        fundet = [m["forslag"][0]["sikker"] for m in lb.mangler(nr, steder.get(nr, [])) if m["forslag"]]
    job = lb.job if lb.job.get("levnr") == nr else {}
    if job and not job["koerer"]:
        lb.job = {}  # resultatet vises én gang
    return vis(request, "webshop/uden_billeder.html", sikre=sum(fundet), maaske=len(fundet) - sum(fundet), kilder=lb.status(steder.get(nr, [])),
               job=job, varer=varer, lager=lager, vises=vises, forloeb=_forloeb(request), nr=nr, levnavn=_navn(f["navne"], nr) if nr is not None else "",
               steder=[{**s, "forside": _forside(s["adresse"])} for s in steder.get(nr, [])], zip=nr in request.app.state.billedbank.leverandoerer(f["navne"]), **f)


@router.post("/uden-billeder/{nr}/hent")
def hent_sikre(request: Request, nr: int):
    """Lægger alle de billeder på, hvor både varenummer og farve passer."""
    steder = request.app.state.egne_billeder.billedsteder({nr: levnavne(request).get(nr, "")}).get(nr, [])
    if not request.app.state.leverandoerbilleder.brug_sikre(nr, steder):
        besked(request, "Appen er allerede ved at hente billeder. Prøv igen om lidt.", "advarsel")
    return RedirectResponse(f"/webshop/uden-billeder?lev={nr}", 303)


@router.get("/klar")
def klar(request: Request):
    """Billeder, der er lagt i appen, og som en person skal lægge på varekortet i SUMOshop."""
    linjer = _varer(request).klar()
    return vis(request, "webshop/klar.html", linjer=linjer, forloeb=_forloeb(request, klar=len(linjer)), **_faelles(request, ""))


@router.post("/klar/{sumo_id}/tjek")
def klar_tjek(request: Request, sumo_id: int):
    b = request.app.state.produktbilleder
    try:
        if b.tjek(sumo_id):
            besked(request, "Billedet er kommet i webshoppen, og varen er væk fra listen.")
        else:
            besked(request, "Billedet er ikke i webshoppen endnu.", "advarsel")
    except SumoFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse("/webshop/klar", 303)


def _forside(adresse: str) -> str:
    """Stedet uden en bestemt vare."""
    d = urlsplit(adresse)
    return f"{d.scheme}://{d.netloc}/" if "{" in adresse else adresse


# ---------- billedsteder ----------
@router.get("/billedsteder")
def billedsteder(request: Request):
    f = _faelles(request, "")
    steder = request.app.state.egne_billeder.billedsteder(f["navne"])
    antal = Counter(v["levnr"] for v in _varer(request).uden_billeder())
    alle = [{"nr": nr, "navn": navn, "antal": antal[nr], "steder": steder.get(nr, [])} for nr, navn in f["leverandoerer"]]
    return vis(request, "webshop/billedsteder.html", alle=sorted(alle, key=lambda x: (not x["steder"], -x["antal"])))


@router.get("/billedsteder/{nr}")
def billedsted(request: Request, nr: int):
    navne, e = levnavne(request), request.app.state.egne_billeder
    varer = e.produkter.liste(nr, lager="ja", maks=1) or e.produkter.liste(nr, maks=1)
    if not varer:
        raise HTTPException(404, "Leverandøren har ingen varer.")
    p = varer[0]
    steder = [{**s, "proev": e.sted_adresse(s["adresse"], p, next(iter(farver(p)), "")), "direkte": "{" in s["adresse"]}
              for s in e.billedsteder({nr: navne.get(nr, "")}).get(nr, [])]
    return vis(request, "webshop/billedsted.html", antal=len(_varer(request).uden_billeder(nr)), nr=nr, levnavn=_navn(navne, nr), steder=steder, p=p)


@router.post("/billedsteder/{nr}/{handling}")
async def billedsted_gem(request: Request, nr: int, handling: Literal["tilfoej", "fjern"]):
    form, e = await request.form(), request.app.state.egne_billeder
    navn, felt = levnavne(request).get(nr, ""), lambda n: str(form.get(n) or "")
    if handling == "fjern":
        ok = felt("sted").isdigit() and e.fjern_sted(nr, navn, int(felt("sted")))
        besked(request, "Billedstedet er fjernet." if ok else "Billedstedet findes ikke længere.", "ok" if ok else "fejl")
    else:
        try:
            direkte = e.tilfoej_sted(nr, navn, felt("navn"), felt("adresse")[:500], felt("note"))
            besked(request, e.sted_besked(direkte))
            threading.Thread(target=request.app.state.leverandoerbilleder.tik, daemon=True).start()  # læs stedet med det samme
        except BilledFejl as x:
            besked(request, str(x), "fejl")
    return RedirectResponse(f"/webshop/billedsteder/{nr}", 303)


@router.get("/nye")
def nye(request: Request, lev: str = "", fra: str = "", til: str = "", status: str = ""):
    idag = nu().astimezone(DK).date()
    valg = [("I dag", idag), ("Sidste 7 dage", idag - timedelta(days=6)), ("Sidste 14 dage", idag - timedelta(days=13)),
            ("Sidste måned", plus_maaneder(nu().astimezone(DK), -1).date())]
    f, t = _dato(fra) or valg[1][1], _dato(til) or idag
    if f > t:
        f, t = t, f
    v = _varer(request)
    alle = v.nye(f.isoformat(), t.isoformat(), int(lev) if lev.isdigit() else None)
    return vis(request, "webshop/nye.html", varer=[x for x in alle if v.passer(x, status)], antal={s: sum(v.passer(x, s) for x in alle) for s in STATUS},
               valg=[(n, d.isoformat()) for n, d in valg], fra=f.isoformat(), til=t.isoformat(), idag=idag.isoformat(), status=status,
               status_tekst=STATUS, log=v.edb_log(), **_faelles(request, lev))


@router.get("/vedligehold")
def vedligehold(request: Request):
    """Morgenens liste: hvad er nyt, og hvad mangler, før varen er klar i webshoppen."""
    v, idag = _varer(request), nu().astimezone(DK).date()
    alle = v.aabne(idag)
    varer = _til_webshoppen(alle)
    igaar = (idag - timedelta(days=1)).isoformat()
    # Tekstforslagene (produkttekster_web) findes, når appen har sat dem op. app.routes viser ikke de inkluderede ruter
    tekster = getattr(request.app.state, "produkttekster", None) is not None
    return vis(request, "webshop/vedligehold.html", nye=[x for x in varer if x["oprettet"] >= igaar], aeldre=[x for x in varer if x["oprettet"] < igaar],
               uden_flueben=len(alle) - len(varer), faerdige=v.faerdige(), tekster=tekster, forloeb=_forloeb(request, nye=len(varer)), **_faelles(request, ""))


@router.post("/vedligehold/{pid}/{handling}")
def vedligehold_gem(request: Request, pid: int, handling: Literal["faerdig", "tilbage"]):
    v = _varer(request)
    if not (v.saet_faerdig(pid) if handling == "faerdig" else v.laeg_tilbage(pid)):
        raise HTTPException(404, "Varen findes ikke.")
    besked(request, "Varen er færdig. Du kan lægge den tilbage nederst på siden." if handling == "faerdig" else "Varen er tilbage på listen.")
    return RedirectResponse("/webshop/vedligehold", 303)


@router.post("/laes")
async def laes(request: Request):
    """Læser varerne i SUMOshop igen med det samme. Ændrer intet derovre."""
    form = await request.form()
    b = request.app.state.produktbilleder
    if not b.sumo.klar:
        besked(request, "Adgangen til SUMOshop mangler på denne computer.", "fejl")
    elif b.start(tving=True):
        besked(request, "Varerne læses i SUMOshop. Det tager nogle minutter. Opdatér siden bagefter.")
    else:
        besked(request, "Varerne er allerede ved at blive læst.")
    return RedirectResponse(SIDER.get(form.get("side"), "/webshop/uden-billeder"), 303)
