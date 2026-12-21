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
def forside(request: Request):
    from ..omraader import OMRAADER
    omr = next(o for o in OMRAADER if o["noegle"] == "butiksdata")
    return vis(request, "omraade_forside.html", omraade=omr)


@router.get("/salg")
def salg(request: Request, maaned: str = ""):
    h = ddd(request)
    i_dag = datetime.now(DK).date()
    try:
        start = date.fromisoformat(maaned + "-01") if maaned else i_dag.replace(day=1)
    except ValueError:
        start = i_dag.replace(day=1)
    slut = (start.replace(day=28) + timedelta(days=4)).replace(day=1)
    rækker = [r for r in h.bd.dage(fra=start) if r["dato"] < slut.isoformat()]
    sidste_aar = {r["dato"]: r for r in h.bd.dage(fra=start.replace(year=start.year - 1))
                  if r["dato"] < slut.replace(year=slut.year - 1).isoformat()}
    dage = []
    for r in sorted(rækker, key=lambda r: r["dato"]):
        d = date.fromisoformat(r["dato"])
        try:
            sa = sidste_aar.get(d.replace(year=d.year - 1).isoformat())
        except ValueError:  # 29. februar
            sa = None
        dage.append({"r": r, "d": d, "sa": sa})
    aabne = [x for x in dage if not x["r"]["lukket"]]
    sum_i_aar = sum(x["r"]["netto2_oere"] for x in aabne)
    sidste_dag = max((x["d"] for x in dage), default=None)
    sum_sa = sum(r["netto2_oere"] for k, r in sidste_aar.items()
                 if sidste_dag and k <= sidste_dag.replace(year=sidste_dag.year - 1).isoformat())
    maaneder = sorted({r["dato"][:7] for r in h.bd.dage()}, reverse=True)
    return vis(request, "butiksdata/salg.html", dage=dage, start=start, maaneder=maaneder,
               sum_i_aar=sum_i_aar, sum_sa=sum_sa, sum_ba=sum(x["r"]["bruttoavance_oere"] for x in aabne),
               sum_netto1=sum(x["r"]["netto1_oere"] for x in aabne), sidste_dag=sidste_dag)


@router.get("/rapporter")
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
    return RedirectResponse("/butiksdata/rapporter", 303)


@router.post("/hent")
async def hent(request: Request):
    form = await request.form()
    datoer = None
    if form.get("dato"):
        try:
            d = date.fromisoformat(str(form["dato"]))
        except ValueError:
            besked(request, "Ugyldig dato.", "fejl")
            return RedirectResponse("/butiksdata/rapporter", 303)
        datoer = [d]
    tekst = await asyncio.to_thread(ddd(request).hent, datoer)
    besked(request, tekst, "fejl" if "kunne ikke" in tekst.lower() or "fejl" in tekst.lower()
           or "login" in tekst.lower() else "ok")
    return RedirectResponse("/butiksdata/rapporter", 303)


@router.post("/scan")
async def scan(request: Request):
    antal = await asyncio.to_thread(ddd(request).scan)
    besked(request, f"{antal} ny(e) finansrapport(er) fundet i SaClient." if antal else
           "Ingen nye finansrapporter i SaClient-mappen.")
    return RedirectResponse("/butiksdata/rapporter", 303)


@router.post("/arkiv")
async def arkiv(request: Request):
    antal = await asyncio.to_thread(ddd(request).bd.importer_arkiv)
    besked(request, f"{antal} dagsrapporter er læst fra arkivet i OneDrive.")
    return RedirectResponse("/butiksdata/rapporter", 303)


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
    return RedirectResponse("/butiksdata/rapporter", 303)
