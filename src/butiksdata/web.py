"""Butiksdata: dagsrapporter fra DDD Retail og robotten, der henter dem. Kun for ejere (omsætningstal)."""
import asyncio
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import RedirectResponse

from ..db import DK
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .finansrapport import IkkeFinansrapport

router = APIRouter(prefix="/butiksdata", dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])

MAKS_PDF = 10 * 1024 * 1024


def ddd(request: Request):
    return request.app.state.ddd


@router.get("")
def oversigt(request: Request):
    h = ddd(request)
    i_dag = datetime.now(DK).date()
    dage = h.bd.dage(fra=i_dag - timedelta(days=45))
    return vis(request, "butiksdata/oversigt.html", status=h.status(), dage=dage, koersler=h.bd.koersler(25),
               manglende=h.bd.manglende(i_dag), antal_i_alt=len(h.bd.kendte_datoer()),
               artikel_maaneder=h.bd.artikel_maaneder(), bestillinger=h.bd.bestillinger(15),
               historik_mangler=h.manglende_historik(i_dag))


@router.post("/robot")
async def robot(request: Request):
    form = await request.form()
    ddd(request).saet_robot(form.get("til") == "1")
    besked(request, "Robotten er slået til." if form.get("til") == "1" else "Robotten er slået fra.")
    return RedirectResponse("/butiksdata", 303)


@router.post("/hent")
async def hent(request: Request):
    form = await request.form()
    datoer = None
    if form.get("dato"):
        try:
            d = date.fromisoformat(str(form["dato"]))
        except ValueError:
            besked(request, "Ugyldig dato.", "fejl")
            return RedirectResponse("/butiksdata", 303)
        datoer = [d]
    tekst = await asyncio.to_thread(ddd(request).hent, datoer)
    besked(request, tekst, "fejl" if "kunne ikke" in tekst.lower() or "fejl" in tekst.lower()
           or "login" in tekst.lower() else "ok")
    return RedirectResponse("/butiksdata", 303)


@router.post("/scan")
async def scan(request: Request):
    antal = await asyncio.to_thread(ddd(request).scan)
    besked(request, f"{antal} ny(e) finansrapport(er) fundet i SaClient." if antal else
           "Ingen nye finansrapporter i SaClient-mappen.")
    return RedirectResponse("/butiksdata", 303)


@router.post("/arkiv")
async def arkiv(request: Request):
    antal = await asyncio.to_thread(ddd(request).bd.importer_arkiv)
    besked(request, f"{antal} dagsrapporter er læst fra arkivet i OneDrive.")
    return RedirectResponse("/butiksdata", 303)


@router.post("/upload")
async def upload(request: Request):
    form = await request.form()
    filer = [f for f in form.getlist("pdf") if getattr(f, "filename", "")]
    for fil in filer:
        data = await fil.read()
        if len(data) > MAKS_PDF:
            besked(request, f"{fil.filename}: filen er over 10 MB.", "fejl")
            continue
        try:
            r = await asyncio.to_thread(ddd(request).bd.indlaes, data, "upload")
            besked(request, f"{fil.filename}: finansrapport {r.fra:%d-%m-%Y} er gemt"
                            + (" (lukket dag)." if r.lukket else " og lagt i OneDrive."))
        except IkkeFinansrapport as e:
            besked(request, f"{fil.filename}: {e}", "fejl")
    if not filer:
        besked(request, "Vælg en eller flere PDF'er.", "fejl")
    return RedirectResponse("/butiksdata", 303)
