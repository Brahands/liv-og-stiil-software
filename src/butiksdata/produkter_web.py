"""Produktkataloget i appen. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

import asyncio

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .produkter import WEB_TEKST
from .vareliste import IkkeVareliste
from .webshop_oprydning import OprydningFejl
from .webshop_web import levnavne

STI = "/butiksdata/produkter"
MAKS_PDF = 50 * 1024 * 1024
MAKS_VIST = 300
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


@router.get("")
def oversigt(request: Request, lev: str = "", soeg: str = "", lager: str = "", web: str = ""):
    p = request.app.state.produkter
    varer = p.liste(int(lev) if lev.isdigit() else None, soeg[:60], lager, web, MAKS_VIST + 1)
    return vis(request, "butiksdata/produkter.html", varer=varer[:MAKS_VIST], flere=len(varer) > MAKS_VIST, lev=lev,
               soeg=soeg, lager=lager, web=web, web_tekst=WEB_TEKST, leverandoerer=p.leverandoerer(), navne=levnavne(request), seneste=p.seneste())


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
