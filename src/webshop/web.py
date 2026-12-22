"""Området Webshop. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

from datetime import date, timedelta
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from .. import omraader
from ..butiksdata.produkter import WEB_TEKST
from ..butiksdata.webshop_web import levnavne
from ..db import DK, nu, plus_maaneder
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


def _dato(t: str) -> date | None:
    try:
        return date.fromisoformat(t)
    except ValueError:
        return None


@router.get("")
def forside(request: Request):
    return vis(request, "omraade_forside.html", omraade=omraader.aktuelt("/webshop"))


@router.get("/uden-billeder")
def uden_billeder(request: Request, lev: str = "", lager: str = "ja", vises: str = ""):
    varer = _varer(request).uden_billeder(int(lev) if lev.isdigit() else None, lager, vises if vises in ("ja", "nej") else "")
    return vis(request, "webshop/uden_billeder.html", varer=varer, lager=lager, vises=vises, **_faelles(request, lev))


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
    varer = [x for x in alle if x["sumo"] or x["web"] != "nej"]  # uden flueben i DDD skal varen ikke i webshoppen
    igaar = (idag - timedelta(days=1)).isoformat()
    # Tekstforslagene (produkttekster_web) findes, når appen har sat dem op. app.routes viser ikke de inkluderede ruter
    tekster = getattr(request.app.state, "produkttekster", None) is not None
    return vis(request, "webshop/vedligehold.html", nye=[x for x in varer if x["oprettet"] >= igaar], aeldre=[x for x in varer if x["oprettet"] < igaar],
               uden_flueben=len(alle) - len(varer), faerdige=v.faerdige(), tekster=tekster, **_faelles(request, ""))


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
