"""Området Webshop. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from .. import omraader
from ..butiksdata.produkter import WEB_TEKST
from ..butiksdata.webshop_web import levnavne
from ..db import DK, nu, plus_maaneder
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .varer import STATUS, WebshopVarer

MAKS_VIST = 100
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
    return RedirectResponse("/webshop/nye" if form.get("side") == "nye" else "/webshop/uden-billeder", 303)
