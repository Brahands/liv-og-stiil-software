"""Siderne til webshop-oprydning. Kun for ejere: her fjernes varer fra webshoppen."""
from __future__ import annotations

from collections import Counter

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .produkter import STILLE_MAANEDER, WEB_TEKST, sorter
from .webshop_oprydning import SEK_FJERN, SEK_LAES, STATUS_TEKST, VARE_TEKST, OprydningFejl, WebshopOprydning, loft_visning

STI = "/butiksdata/oprydning/webshop"
LAES_ANTAL = 50  # varer pr. tryk på "Læs flueben"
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
    w, navne = wo(request), levnavne(request)
    antal: dict[int, dict] = {}
    for v in w.produkter.til_oprydning():
        a = antal.setdefault(v["levnr"], {"levnr": v["levnr"], "navn": navne.get(v["levnr"], f"Leverandør {v['levnr']}"), "kendte": 0, "ulaeste": 0})
        a["kendte" if v["kendt"] else "ulaeste"] += 1
    return vis(request, "butiksdata/wo_oversigt.html", koerer=w.koerer, koersler=w.koersler(), navne=navne,
               leverandoerer=sorted(antal.values(), key=lambda x: x["navn"].lower()), kendte=sum(a["kendte"] for a in antal.values()),
               maaneder=STILLE_MAANEDER, har_varer=bool(antal or w.produkter.leverandoerer()), sek=(SEK_FJERN, SEK_LAES),
               aktiv=w.aktiv(), **loft_visning(w.loft()), status_tekst=STATUS_TEKST, vare_tekst=VARE_TEKST,
               billeder=w.produkter.foerste_billeder(),
               nat=request.app.state.natkoersel.status(), bestilling=request.app.state.oprydning_bestilling.seneste())


def _numre(vaerdier) -> list[int]:
    return list(dict.fromkeys(int(x) for x in vaerdier if str(x).isdigit()))


def _jobnavn(request: Request, levnre: list[int]) -> str:
    navne = levnavne(request)
    n = [navne.get(x, f"Leverandør {x}") for x in levnre]
    return n[0] if len(n) == 1 else f"{len(n)} leverandører: {', '.join(n[:4])}" + (" med flere" if len(n) > 4 else "")


def _ryd_op(request: Request, ids: list[int], antal: str, proev: bool, tilbage: str) -> RedirectResponse:
    w = wo(request)
    levnre = list(dict.fromkeys(v["levnr"] for v in w.produkter.liste(ider=ids))) if ids else []
    arg = (levnre[0] if len(levnre) == 1 else 0, _jobnavn(request, levnre) if levnre else "", ids)
    try:
        kid = w.proev(*arg, _navn(request)) if proev else w.ryd_op(*arg, int(antal) if antal.isdigit() else -1, _navn(request))
    except OprydningFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(tilbage, 303)
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.post("/leverandoerer")
async def leverandoerer(request: Request):
    """Rydder op hos hele leverandører. Ejeren har sagt ja til leverandørerne og til antallet af varer."""
    form = await request.form()
    levnre = _numre(form.getlist("lev"))
    ids = [v["id"] for v in wo(request).produkter.til_oprydning(levnre)] if levnre else []
    return _ryd_op(request, ids, str(form.get("antal", "")), False, STI)


@router.post("/bestilling/stop")
def bestilling_stop(request: Request):
    request.app.state.oprydning_bestilling.stop()
    besked(request, "Oprydningen er stoppet. Er robotten i gang med en vare, gør den den færdig først.")
    return RedirectResponse(STI, 303)


@router.get("/varer")
def varer(request: Request):
    """Alle udsolgte varer med kendt flueben, på tværs af leverandører."""
    return _varer(request, None, "alle leverandører")


@router.post("/varer/proev")
async def varer_proev(request: Request):
    form = await request.form()
    return _ryd_op(request, _numre(form.getlist("vare")), str(form.get("antal", "")), form.get("handling") != "slet", f"{STI}/varer")


@router.post("/natkoersel")
async def natkoersel(request: Request):
    form = await request.form()
    request.app.state.natkoersel.saet(form.get("til") == "1")
    besked(request, "Natkørslen er slået til." if form.get("til") == "1" else "Natkørslen er slået fra.")
    return RedirectResponse(STI, 303)


@router.get("/leverandoer/{levnr}")
def leverandoer(request: Request, levnr: int):
    return _varer(request, levnr, levnavne(request).get(levnr, f"Leverandør {levnr}"))


def _varer(request: Request, levnr: int | None, navn: str):
    w, levnre = wo(request), None if levnr is None else [levnr]
    return vis(request, "butiksdata/wo_leverandoer.html", levnr=levnr, levnavn=navn, navne=levnavne(request),
               sti=f"{STI}/varer" if levnr is None else f"{STI}/leverandoer/{levnr}",
               varer=[sorter(v) for v in w.valgbare(levnre)], maaneder=STILLE_MAANEDER,
               ulaeste=sum(not v["kendt"] for v in w.produkter.til_oprydning(levnre)), **loft_visning(w.loft()), koerer=w.koerer, aktiv=w.aktiv(),
               vare_tekst=VARE_TEKST, web_tekst=WEB_TEKST, laes_antal=LAES_ANTAL, status_besked=w.status_besked)


@router.post("/leverandoer/{levnr}/laes-status")
def laes_status(request: Request, levnr: int):
    w = wo(request)
    ids = [v["id"] for v in w.produkter.til_oprydning([levnr]) if not v["kendt"]][:LAES_ANTAL]
    if _proev(request, w.laes_status, w.produkter.liste(ider=ids)):
        besked(request, "Robotten læser fluebenene. Den ændrer intet i DDD.")
    return RedirectResponse(f"{STI}/leverandoer/{levnr}", 303)


@router.post("/leverandoer/{levnr}/proev")
async def proev(request: Request, levnr: int):
    """Prøvekørsel, eller den rigtige kørsel, når ejeren har svaret ja i sikkerhedsspørgsmålet."""
    form = await request.form()
    return _ryd_op(request, _numre(form.getlist("vare")), str(form.get("antal", "")), form.get("handling") != "slet", f"{STI}/leverandoer/{levnr}")


@router.get("/koersel/{kid}")
def koersel(request: Request, kid: int, alle: int = 0):
    k = _koersel(request, kid)
    antal = Counter(v["status"] for v in k["varer"])
    return vis(request, "butiksdata/wo_koersel.html", k=k, antal=antal, alle=alle, navne=levnavne(request),
               faerdige=antal["fortrudt"] if k["status"] == "fortryder" else len(k["varer"]) - antal["valgt"] - antal["kopieret"] - antal["i_gang"],
               stopper=wo(request).stop, koerer=wo(request).koerer, status_tekst=STATUS_TEKST,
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


@router.post("/koersel/{kid}/stop")
def stop(request: Request, kid: int):
    _koersel(request, kid)
    if _proev(request, wo(request).bed_om_stop, kid):
        besked(request, "Robotten gør den vare færdig, den er i gang med, og stopper så.")
    return RedirectResponse(f"{STI}/koersel/{kid}", 303)


@router.get("/koersel/{kid}/kopi")
def kopi(request: Request, kid: int):
    _koersel(request, kid)
    fil = wo(request).kopifil(kid)
    if not fil.exists():
        raise HTTPException(404, "Der er ingen kopi af denne kørsel.")
    return FileResponse(fil, media_type="application/json", filename=fil.name)
