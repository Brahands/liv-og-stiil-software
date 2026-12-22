"""Tekstforslag på /webshop/tekster. Kun for ejere.

GET  /webshop/tekster/{sumo_id}  svarer med et HTML-stykke uden base.html. Vedligehold webshop henter det ind under
     varen, når den foldes ud.
POST /webshop/tekster/{sumo_id}  med knappen "handling" = forslag | accepter | fortryd-{id}. Svarer altid med det nye
     HTML-stykke og status 200, også når noget gik galt (fejlen står i stykket). Siden sender selv formularerne.
GET  /webshop/tekster/{sumo_id}/side  viser stykket som en hel side. Dens formularer har side=1 og sendes tilbage dertil.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, RedirectResponse

from ..integrationer.sumoshop import SumoFejl
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, csrf_token, skabeloner, tjek_csrf, vis
from .produkttekster import FELTER, NAVNE, Produkttekster, TeksterFejl, advarsler

router = APIRouter(prefix="/webshop/tekster", dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])


def _t(request: Request) -> Produkttekster:
    return request.app.state.produkttekster


def _kontekst(request: Request, sumo_id: int, paa_side: bool, meddelelse: tuple[str, str] | None = None) -> dict:
    t = _t(request)
    nu, fejl = None, ""
    try:
        nu = t.nuvaerende(t.vare(sumo_id))
    except (TeksterFejl, SumoFejl) as e:
        fejl = str(e)
    f = t.forslag(sumo_id)
    return {"sumo_id": sumo_id, "nu": nu, "fejl": fejl, "forslag": f, "aendringer": t.aendringer(sumo_id),
            "advarsler": advarsler(f) if f else [], "felter": FELTER, "navne": NAVNE, "kan_skrive": t.kan_skrive,
            "paa_side": paa_side, "meddelelse": meddelelse}


def _stykke(request: Request, sumo_id: int, meddelelse=None) -> HTMLResponse:
    k = _kontekst(request, sumo_id, False, meddelelse)
    return HTMLResponse(skabeloner.get_template("webshop/_tekster.html").render(csrf=csrf_token(request), **k))


def udfoer(request: Request, sumo_id: int, handling: str, felter: dict) -> tuple[str, str]:
    """Udfører knappen og returnerer (tekst, "ok" | "fejl")."""
    t, bruger = _t(request), request.state.bruger["navn"]
    try:
        if handling == "forslag":
            t.lav_forslag(sumo_id)
            return "Der er et nyt tekstforslag. Læs det igennem, før du accepterer.", "ok"
        if handling == "accepter":
            aendret = t.accepter(sumo_id, felter, bruger)
            return (("Sendt til SUMOshop: " + ", ".join(aendret).lower() + ".") if aendret
                    else "Teksterne var allerede de samme i SUMOshop. Forslaget er markeret som godkendt."), "ok"
        if handling.startswith("fortryd-") and handling[8:].isdigit():
            t.fortryd(int(handling[8:]), bruger, sumo_id)
            return "De gamle tekster er lagt tilbage i SUMOshop.", "ok"
        return "Ukendt knap. Opdatér siden og prøv igen.", "fejl"
    except (TeksterFejl, SumoFejl) as e:
        return str(e), "fejl"


@router.get("/{sumo_id}")
def stykke(request: Request, sumo_id: int):
    return _stykke(request, sumo_id)


@router.post("/{sumo_id}")
async def handling(request: Request, sumo_id: int):
    form = await request.form()
    # AI og SUMOshop svarer langsomt. I en tråd, så resten af appen ikke venter imens
    m = await run_in_threadpool(udfoer, request, sumo_id, str(form.get("handling") or ""), {f: str(form.get(f) or "") for f in FELTER})
    if form.get("side") == "1":
        besked(request, m[0], m[1])
        return RedirectResponse(f"/webshop/tekster/{sumo_id}/side", 303)
    return await run_in_threadpool(_stykke, request, sumo_id, m)


@router.get("/{sumo_id}/side")
def side(request: Request, sumo_id: int):
    return vis(request, "webshop/_tekster_side.html", **_kontekst(request, sumo_id, True))
