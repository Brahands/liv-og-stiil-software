"""Produktkataloget i appen. Kun for ejere, fordi kostpriserne vises."""
from __future__ import annotations

import asyncio
import re
import threading

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, maa, tjek_csrf, vis
from .egne_billeder import WEBSHOP_SIDE, BilledFejl
from .produkter import WEB_TEKST, bevaegelser, sorter as sorter_varianter
from .vareliste import IkkeVareliste
from .webshop_oprydning import OprydningFejl
from .webshop_web import levnavne

STI = "/butiksdata/produkter"
MAKS_PDF = 50 * 1024 * 1024
MAKS_VIST = 300
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


@router.get("")
def oversigt(request: Request, lev: str = "", soeg: str = "", lager: str = "", web: str = "", sorter: str = "", billede: str = ""):
    p = request.app.state.produkter
    navne = levnavne(request)
    leverandoerer = sorted(p.leverandoerer(), key=lambda x: navne.get(x["levnr"], "Leverandør").lower())
    varer = p.liste(int(lev) if lev.isdigit() else None, soeg[:60], lager, web, MAKS_VIST + 1, billede)
    vist = [sorter_varianter(v, sorter) for v in varer[:MAKS_VIST]]
    return vis(request, "butiksdata/produkter.html", varer=vist, sorter=sorter, billede=billede, flere=len(varer) > MAKS_VIST, lev=lev,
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


@router.get("/billedsider")
def billedsider():
    return RedirectResponse("/webshop/billedsteder", 303)  # siden er flyttet


def _bank(request: Request):
    return request.app.state.billedbank


@router.get("/billedbank")
def billedbank(request: Request, lev: str = ""):
    """Billeder fra DK Company: link til de varer, der mangler, ZIP-filen ind, og valg af farve. lev: kun én leverandør."""
    b, navne, nr = _bank(request), levnavne(request), int(lev) if lev.isdigit() else None
    mangler = b.mangler(navne, nr)
    return vis(request, "butiksdata/billedbank.html", lev=nr or "", levnavn=navne.get(nr, ""), mangler=mangler, links=b.links(mangler), forslag=b.forslag(mangler))


@router.post("/billedbank/upload")
async def billedbank_upload(request: Request):
    form = await request.form()
    b, fil_id, stykke = _bank(request), str(form.get("id", "")), form.get("stykke")
    try:
        if not hasattr(stykke, "read") or not str(form.get("start", "")).isdigit():
            raise BilledFejl("Filen kunne ikke modtages. Prøv igen.")
        await asyncio.to_thread(b.modtag, fil_id, int(form["start"]), await stykke.read())
        if form.get("sidste") != "1":
            return JSONResponse({"ok": True})
        r = await asyncio.to_thread(b.indlaes, fil_id, levnavne(request))
    except BilledFejl as e:
        return JSONResponse({"ok": False, "fejl": str(e)})
    tekst = f"{r['billeder']} billeder til {r['varer']} varer ligger klar. Vælg farverne herunder."
    if r["ukendte"]:
        tekst += f" {r['ukendte']} billeder hører til varer, der ikke mangler et billede, og er sprunget over."
    if r["fejl"]:
        tekst += f" {r['fejl']} billeder kunne ikke læses."
    besked(request, tekst, "ok" if r["billeder"] else "advarsel")
    return JSONResponse({"ok": True, "faerdig": True})


@router.post("/billedbank/gem")
async def billedbank_gem(request: Request):
    form = await request.form()
    valg = []
    for k, kode in form.items():
        m = re.fullmatch(r"valg_(\d+)_(.*)", k, re.S)
        if m and kode:
            valg.append((int(m[1]), m[2], str(kode)))
    lev = str(form.get("lev") or "")
    try:
        n = await asyncio.to_thread(_bank(request).gem_valg, valg, levnavne(request))
        besked(request, f"{n} {'farve har' if n == 1 else 'farver har'} fået billede." if n else "Klik på mindst ét billede først.",
               "ok" if n else "advarsel")
    except BilledFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"{STI}/billedbank" + (f"?lev={int(lev)}" if lev.isdigit() else ""), 303)


@router.post("/billedbank/{pid}/ryd")
async def billedbank_ryd(request: Request, pid: int):
    lev = str((await request.form()).get("lev") or "")
    await asyncio.to_thread(_bank(request).ryd, pid)
    besked(request, "De ventende billeder til varen er fjernet.")
    return RedirectResponse(f"{STI}/billedbank" + (f"?lev={int(lev)}" if lev.isdigit() else ""), 303)


@router.get("/billedbank/{pid}/{kode}")
def billedbank_billede(request: Request, pid: int, kode: str):
    fil = _bank(request).vis_fil(pid, kode)
    if not fil or not fil.is_file():
        raise HTTPException(404, "Billedet findes ikke.")
    return FileResponse(fil, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=3600"})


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


def _billeder(request: Request, pid: int, fejl: str = "", fjernet: int = 0, gemt: str = ""):
    p = request.app.state.produkter.hent(pid)
    if not p:
        raise HTTPException(404, "Varen findes ikke.")
    e, navn = request.app.state.egne_billeder, levnavne(request).get(p["levnr"], "")
    steder = e.billedsteder({p["levnr"]: navn}).get(p["levnr"], [])
    lb = request.app.state.leverandoerbilleder
    farver = [{**f, "soeg": e.soeg(p, f["farve"], navn, steder),
               "forslag": [] if f["egne"] or f["webshop"] else lb.forslag(p, f["farve"], steder)} for f in e.pr_farve(p)]
    return vis(request, "butiksdata/_billeder.html", p=p, farver=farver, fejl=fejl, fjernet=fjernet,
               gemt=gemt, steder=steder, kilder=lb.status(steder), webshop_side=WEBSHOP_SIDE, levnavn=navn or f"Leverandør {p['levnr']}")


@router.get("/{pid}/billeder")
def billeder(request: Request, pid: int):
    """Varens billeder pr. farve med et felt til at lægge nye ind."""
    return _billeder(request, pid)


@router.post("/{pid}/billeder")
async def laeg_billede_op(request: Request, pid: int):
    form = await request.form()
    fil = form.get("billede")
    if not hasattr(fil, "read"):
        return await asyncio.to_thread(_billeder, request, pid, "Vælg et billede først.")
    data, fejl = await fil.read(), ""
    try:
        await asyncio.to_thread(request.app.state.egne_billeder.gem, pid, str(form.get("farve", "")), data)
    except BilledFejl as e:
        fejl = f"{fil.filename or 'Billedet'} blev ikke gemt. {e}"
    return await asyncio.to_thread(_billeder, request, pid, fejl)


@router.post("/{pid}/billeder/sted")
async def gem_billedsted(request: Request, pid: int):
    """Leverandørens billedsted, skrevet direkte på varen. Gælder alle leverandørens varer. Kun for dem, der må rette leverandører."""
    if not maa(request, "/webshop/billedsteder"):
        raise HTTPException(403, "Kun en administrator kan rette billedstederne.")
    p, form = request.app.state.produkter.hent(pid), await request.form()
    if not p:
        raise HTTPException(404, "Varen findes ikke.")
    e, navn = request.app.state.egne_billeder, levnavne(request).get(p["levnr"], "")
    gammelt = str(form.get("erstat") or "")  # udfyldt, når man retter et sted i stedet for at tilføje
    try:
        direkte = e.tilfoej_sted(p["levnr"], navn, str(form.get("navn") or ""), str(form.get("adresse") or "")[:500],
                                  erstat=int(gammelt) if gammelt.isdigit() else None)
    except BilledFejl as x:
        return _billeder(request, pid, str(x))
    threading.Thread(target=request.app.state.leverandoerbilleder.tik, daemon=True).start()  # læs stedet med det samme
    return _billeder(request, pid, gemt=e.sted_besked(direkte))


@router.post("/{pid}/billeder/forslag/{fid}/{nr}")
async def brug_forslag(request: Request, pid: int, fid: int, nr: str):
    """Henter de billeder, appen har fundet hos leverandøren, og lægger dem på farven. nr: 'alle' eller ét billede."""
    p, farve, fejl, gemt = request.app.state.produkter.hent(pid), str((await request.form()).get("farve") or ""), "", ""
    if not p or not (nr == "alle" or nr.isdigit()):
        raise HTTPException(404, "Varen findes ikke.")
    steder = request.app.state.egne_billeder.billedsteder({p["levnr"]: levnavne(request).get(p["levnr"], "")}).get(p["levnr"], [])
    try:
        n = await asyncio.to_thread(request.app.state.leverandoerbilleder.brug, pid, farve, fid, None if nr == "alle" else int(nr), steder)
        gemt = f"{n} {'billede er' if n == 1 else 'billeder er'} lagt på {farve or 'varen'}."
    except BilledFejl as x:
        fejl = str(x)
    return _billeder(request, pid, fejl, gemt=gemt)


@router.post("/{pid}/billeder/{bid}/{handling}")
def ret_billede(request: Request, pid: int, bid: int, handling: str):
    e, fejl = request.app.state.egne_billeder, ""
    goer = {"fjern": lambda: e.fjern(pid, bid), "fortryd": lambda: e.fjern(pid, bid, fortryd=True),
            "hovedbillede": lambda: e.hovedbillede(pid, bid)}.get(handling)
    if not goer:
        raise HTTPException(404)
    try:
        goer()
    except BilledFejl as x:
        fejl = str(x)
    return _billeder(request, pid, fejl, bid if handling == "fjern" and not fejl else 0)


@router.get("/original/{bid}")
def original(request: Request, bid: int):
    fil = request.app.state.egne_billeder.original(bid)
    if not fil or not fil.is_file():
        raise HTTPException(404, "Billedet findes ikke.")
    return FileResponse(fil, filename=fil.name)


@router.get("/billede/{noegle}")
def billede(request: Request, noegle: str):
    """Tallet er en vare i SUMOshop. Med 'e' foran er det et billede, der er lagt op i appen."""
    nr = noegle.removeprefix("e")
    if not (nr.isascii() and nr.isdigit()):
        raise HTTPException(404, "Billedet findes ikke.")
    fil = request.app.state.egne_billeder.vis_fil(int(nr)) if noegle[0] == "e" else request.app.state.produktbilleder.fil(int(nr))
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
