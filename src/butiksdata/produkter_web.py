"""Produktkataloget i appen. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .produkter import WEB_TEKST, bevaegelser, sorter as sorter_varianter
from .vareliste import IkkeVareliste
from .webshop_oprydning import OprydningFejl
from .webshop_web import levnavne

STI = "/butiksdata/produkter"
MAKS_PDF = 50 * 1024 * 1024
MAKS_VIST = 300
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


@router.get("")
def oversigt(request: Request, lev: str = "", soeg: str = "", lager: str = "", web: str = "", sorter: str = ""):
    p = request.app.state.produkter
    navne = levnavne(request)
    leverandoerer = sorted(p.leverandoerer(), key=lambda x: navne.get(x["levnr"], "Leverandør").lower())
    varer = p.liste(int(lev) if lev.isdigit() else None, soeg[:60], lager, web, MAKS_VIST + 1)
    vist = [sorter_varianter(v, sorter) for v in varer[:MAKS_VIST]]
    return vis(request, "butiksdata/produkter.html", varer=vist, sorter=sorter, flere=len(varer) > MAKS_VIST, lev=lev,
               soeg=soeg, lager=lager, web=web, web_tekst=WEB_TEKST, leverandoerer=leverandoerer, navne=navne, seneste=p.seneste(),
               billeder=request.app.state.produktbilleder)


@router.post("/indlaes")
async def indlaes(request: Request):
    form = await request.form()
    fil = form.get("pdf")
    data = await fil.read() if getattr(fil, "filename", "") else b""
    if not data or len(data) > MAKS_PDF:
        besked(request, "Vælg varelisten som PDF (højst 50 MB).", "fejl")
        return RedirectResponse(STI, 303)
    try:
        r = await asyncio.to_thread(request.app.state.produkter.indlaes_pdf, data)
        besked(request, f"{r['varer']} varer med {r['varianter']} farver og størrelser er læst. {r['nye']} er nye.")
    except IkkeVareliste as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(STI, 303)


@router.post("/hent-billeder")
def hent_billeder(request: Request):
    b = request.app.state.produktbilleder
    if not b.sumo.klar:
        besked(request, "SUMOSHOP_BRUGER og SUMOSHOP_NOEGLE mangler i .env.", "fejl")
    elif b.start():
        besked(request, "Billederne hentes fra webshoppen. Det tager nogle minutter.")
    else:
        besked(request, "Billederne er allerede ved at blive hentet.")
    return RedirectResponse(STI, 303)


def _opslag(request: Request, pid: int, sorter: str, fejl: str = ""):
    p, w = request.app.state.produkter.hent(pid), request.app.state.webshop_oprydning
    if not p:
        raise HTTPException(404, "Varen findes ikke.")
    grupper = {g["nr"]: g["navn"] for g in request.app.state.varemodtagelse.vm.varegrupper()}
    return vis(request, "butiksdata/_opslag.html", v=sorter_varianter(p, sorter), bev=bevaegelser(p["tal"]) if p["tal"] else [], sorter=sorter, koerer=w.koerer, fejl=fejl, status=w.status_besked,
               levnavn=levnavne(request).get(p["levnr"], f"Leverandør {p['levnr']}"), vgr=grupper.get(p["vgr"], p["vgr"]), web_tekst=WEB_TEKST)


@router.get("/{pid}/opslag")
def opslag(request: Request, pid: int, sorter: str = ""):
    """Indholdet i vinduet Vareopslag: det samme som Vare staminformationer i DDD, som det sidst blev læst."""
    return _opslag(request, pid, sorter)


@router.post("/{pid}/opslag")
def opdater_opslag(request: Request, pid: int, sorter: str = ""):
    """Opdatér nu: robotten slår netop den vare op i DDD. Den ændrer intet."""
    p, fejl = request.app.state.produkter.hent(pid), ""
    if p and p["ens"] > 1:
        fejl = "Varen findes flere gange i DDD med samme navn, så robotten kan ikke slå den op."
    elif p:
        try:
            request.app.state.webshop_oprydning.laes_datoer([p])
        except OprydningFejl as e:
            fejl = str(e)
    return _opslag(request, pid, sorter, fejl)


@router.get("/billede/{sumo_id}")
def billede(request: Request, sumo_id: int):
    fil = request.app.state.produktbilleder.fil(sumo_id)
    if not fil.is_file():
        raise HTTPException(404, "Billedet findes ikke.")
    return FileResponse(fil, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


@router.get("/{pid}")
def produkt(request: Request, pid: int):
    p = request.app.state.produkter.hent(pid)
    if not p:
        raise HTTPException(404, "Varen findes ikke.")
    return vis(request, "butiksdata/produkt.html", p=p, web_tekst=WEB_TEKST, koerer=request.app.state.webshop_oprydning.koerer, navne=levnavne(request))


@router.post("/{pid}/laes-status")
def laes_status(request: Request, pid: int):
    p = request.app.state.produkter.hent(pid)
    if not p:
        raise HTTPException(404, "Varen findes ikke.")
    try:
        request.app.state.webshop_oprydning.laes_status([p])
        besked(request, "Robotten læser varens webshop-status. Den ændrer intet i DDD.")
    except OprydningFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"{STI}/{pid}", 303)
