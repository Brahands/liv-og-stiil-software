"""Siderne til webshop-oprydning. Kun for ejere: her fjernes varer fra webshoppen."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .produkter import STILLE_MAANEDER, WEB_TEKST
from .webshop_oprydning import STATUS_TEKST, VARE_TEKST, OprydningFejl, WebshopOprydning

STI = "/butiksdata/webshop-oprydning"
LAES_ANTAL = 50  # varer pr. tryk på "Læs webshop-status"
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


def wo(request: Request) -> WebshopOprydning:
    return request.app.state.webshop_oprydning


def _navn(request: Request) -> str:
    return request.state.bruger["navn"]


def _proev(request: Request, fn, *args) -> bool:
    try:
        fn(*args)
        return True
    except OprydningFejl as e:
        besked(request, str(e), "fejl")
        return False


def _koersel(request: Request, kid: int) -> dict:
    k = wo(request).koersel(kid)
    if not k:
        raise HTTPException(404, "Kørslen findes ikke.")
    return k


def levnavne(request: Request) -> dict[int, str]:
    return {l["nr"]: l["navn"] for l in request.app.state.varemodtagelse.vm.leverandoerer()}


@router.get("")
def forside(request: Request):
    w = wo(request)
    return vis(request, "butiksdata/wo_oversigt.html", koerer=w.koerer, koersler=w.koersler(), navne=levnavne(request),
               leverandoerer=sorted(w.produkter.leverandoerer(), key=lambda x: levnavne(request).get(x["levnr"], "Leverandør").lower()),
               aktiv=w.aktiv(), loft=w.loft(), status_tekst=STATUS_TEKST, vare_tekst=VARE_TEKST,
               kan_slettes=len(request.app.state.varesletning.varer()),
               billeder=w.produkter.foerste_billeder(),
               nat=request.app.state.natkoersel.status())


@router.post("/natkoersel")
async def natkoersel(request: Request):
    form = await request.form()
    request.app.state.natkoersel.saet(form.get("til") == "1")
    besked(request, "Natkørslen er slået til." if form.get("til") == "1" else "Natkørslen er slået fra.")
    return RedirectResponse(STI, 303)


@router.get("/leverandoer/{levnr}")
def leverandoer(request: Request, levnr: int, lager: str = "nej"):
    """lager: 'nej' = helt udsolgte, 'stille' = udsolgte uden køb eller salg i 13 måneder, 'alle' = også dem på lager."""
    w = wo(request)
    alle = w.varer(levnr, "" if lager == "alle" else "nej")
    return vis(request, "butiksdata/wo_leverandoer.html", levnr=levnr, levnavn=levnavne(request).get(levnr, f"Leverandør {levnr}"),
               varer=[v for v in alle if lager != "stille" or v["stille"]], lager=lager, maaneder=STILLE_MAANEDER,
               mangler_datoer=len(w.produkter.naeste_uden_opslag(levnr, 100_000)), loft=w.loft(), koerer=w.koerer, aktiv=w.aktiv(),
               vare_tekst=VARE_TEKST, web_tekst=WEB_TEKST, laes_antal=LAES_ANTAL, status_besked=w.status_besked)


@router.post("/leverandoer/{levnr}/laes-status")
def laes_status(request: Request, levnr: int):
    w = wo(request)
    if _proev(request, w.laes_status, w.produkter.naeste_uden_web(levnr, LAES_ANTAL)):
        besked(request, "Robotten læser webshop-status. Den ændrer intet i DDD.")
    return RedirectResponse(f"{STI}/leverandoer/{levnr}", 303)


@router.post("/leverandoer/{levnr}/laes-datoer")
def laes_datoer(request: Request, levnr: int):
    w = wo(request)
    if _proev(request, w.laes_datoer, w.produkter.naeste_uden_opslag(levnr, LAES_ANTAL)):
        besked(request, "Robotten læser købs- og salgsdatoer. Den ændrer intet i DDD.")
    return RedirectResponse(f"{STI}/leverandoer/{levnr}", 303)


@router.post("/leverandoer/{levnr}/proev")
async def proev(request: Request, levnr: int):
    """Prøvekørsel, eller den rigtige kørsel, når ejeren har svaret ja i sikkerhedsspørgsmålet."""
    form = await request.form()
    ids = [int(x) for x in form.getlist("vare") if str(x).isdigit()]
    antal, navn = str(form.get("antal", "")), levnavne(request).get(levnr, f"Leverandør {levnr}")
    try:
        if form.get("handling") == "slet":
            kid = wo(request).ryd_op(levnr, navn, ids, int(antal) if antal.isdigit() else -1, _navn(request))
        else:
            kid = wo(request).proev(levnr, navn, ids, _navn(request))
    except OprydningFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(f"{STI}/leverandoer/{levnr}", 303)
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.get("/koersel/{kid}")
def koersel(request: Request, kid: int):
    k = _koersel(request, kid)
    return vis(request, "butiksdata/wo_koersel.html", k=k, faerdige=sum(
        v["status"] == ("fortrudt" if k["status"] == "fortryder" else "fjernet") for v in k["varer"]), koerer=wo(request).koerer, status_tekst=STATUS_TEKST,
               vare_tekst=VARE_TEKST, tjek=wo(request).tjek_liste(kid), kan_tjekkes=wo(request).kan_tjekkes(k),
               billeder=request.app.state.produkter.foerste_billeder())


@router.post("/koersel/{kid}/godkend")
async def godkend(request: Request, kid: int):
    form = await request.form()
    antal = str(form.get("antal", "")).strip()
    _koersel(request, kid)
    _proev(request, wo(request).godkend, kid, int(antal) if antal.isdigit() else -1, _navn(request))
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.post("/koersel/{kid}/fortryd")
async def fortryd(request: Request, kid: int):
    vare = str((await request.form()).get("vare", ""))  # tom = alle varer i jobbet
    _koersel(request, kid)
    _proev(request, wo(request).fortryd, kid, _navn(request), int(vare) if vare.isdigit() else None)
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.post("/koersel/{kid}/tjek")
def tjek(request: Request, kid: int):
    _koersel(request, kid)
    if _proev(request, wo(request).tjek_webshop, kid):
        besked(request, "Varen er slået op i SUMOshop. Se resultatet nedenfor.")
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.post("/koersel/{kid}/hjemmeside-ok")
def hjemmeside_ok(request: Request, kid: int):
    _koersel(request, kid)
    if _proev(request, wo(request).bekraeft_hjemmeside, kid):
        besked(request, f"Tak. En kørsel må nu have op til {wo(request).loft()} varer.")
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.get("/koersel/{kid}/kopi")
def kopi(request: Request, kid: int):
    _koersel(request, kid)
    fil = wo(request).kopifil(kid)
    if not fil.exists():
        raise HTTPException(404, "Der er ingen kopi af denne kørsel.")
    return FileResponse(fil, media_type="application/json", filename=fil.name)
