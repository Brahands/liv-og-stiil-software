"""Siderne, hvor ejeren sletter varer uden transaktioner i DDD."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .varesletning import JOB_TEKST, VARE_TEKST, VareSletning
from .webshop_oprydning import OprydningFejl, loft_visning
from .webshop_web import levnavne

OPRYDNING = "/butiksdata/oprydning"
STI = OPRYDNING + "/produkter"
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


forside = APIRouter(dependencies=[Depends(kraev_rolle("ejer"))])


@forside.get(OPRYDNING)
def valg(request: Request):
    """De to slags oprydning: webshop-flueben, der kan sættes igen, og produkter, der slettes for altid."""
    n = len(vs(request).varer())
    return vis(request, "omraade_forside.html", omraade={"noegle": "butiksdata", "navn": "Oprydning i DDD", "undersider": [
        {"navn": "Oprydning i webshop", "href": OPRYDNING + "/webshop",
         "tekst": "Fjern webshop-fluebenene, så varen ikke længere sendes til webshoppen. Varen bliver i DDD, og du kan fortryde."},
        {"navn": "Sletning af produkter i DDD", "href": STI,
         "tekst": "Slet varer, der aldrig er købt, solgt eller lagerført. De forsvinder for altid. "
                  + (f"{n} {'vare' if n == 1 else 'varer'} kan slettes." if n else "Der er ingen lige nu.")}]})


@forside.get("/butiksdata/webshop-oprydning")
@forside.get("/butiksdata/webshop-oprydning/{rest:path}")
def gammel_adresse(rest: str = ""):
    """Siden hed Webshop-oprydning indtil 22-12-2026. Gamle links virker stadig."""
    ny = STI + rest.removeprefix("slet-varer") if rest.startswith("slet-varer") else f"{OPRYDNING}/webshop/{rest}".rstrip("/")
    return RedirectResponse(ny, 307)


def vs(request: Request) -> VareSletning:
    return request.app.state.varesletning


def _job(request: Request, jid: int) -> dict:
    j = vs(request).job(jid)
    if not j:
        raise HTTPException(404, "Jobbet findes ikke.")
    return j


@router.get("")
def liste(request: Request, lev: str = ""):
    s, navne = vs(request), levnavne(request)
    alle = s.varer()
    antal: dict[int, int] = {}
    for v in alle:
        v["levnavn"] = navne.get(v["levnr"], f"Leverandør {v['levnr']}")
        antal[v["levnr"]] = antal.get(v["levnr"], 0) + 1
    leverandoerer = sorted(((nr, navne.get(nr, f"Leverandør {nr}"), n) for nr, n in antal.items()), key=lambda x: x[1].lower())
    varer = sorted((v for v in alle if not lev or str(v["levnr"]) == lev), key=lambda v: v["levnavn"].lower())
    return vis(request, "butiksdata/wo_slet.html", varer=varer, ialt=len(alle), leverandoerer=leverandoerer, lev=lev, **loft_visning(s.loft()),
               koerer=s.o.koerer, aktiv=s.o.aktiv(), sletter=s.aktiv(), jobs=s.jobs(), navne=navne, job_tekst=JOB_TEKST, vare_tekst=VARE_TEKST)


@router.post("")
async def slet(request: Request):
    form = await request.form()
    antal = str(form.get("antal", ""))
    try:
        jid = vs(request).slet([str(x) for x in form.getlist("vare")], int(antal) if antal.isdigit() else -1, request.state.bruger["navn"])
    except OprydningFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(STI, 303)
    return RedirectResponse(f"{STI}/{jid}", 303)


@router.get("/{jid}")
def job(request: Request, jid: int):
    return vis(request, "butiksdata/wo_slet_job.html", j=_job(request, jid), navne=levnavne(request), job_tekst=JOB_TEKST,
               vare_tekst=VARE_TEKST)


@router.get("/{jid}/kopi/{vid}")
def kopi(request: Request, jid: int, vid: int):
    _job(request, jid)
    fil = vs(request).kopifil(jid, vid)
    if not fil.is_file():
        raise HTTPException(404, "Der er ingen kopi af den vare.")
    return FileResponse(fil, media_type="application/json", filename=fil.name)
