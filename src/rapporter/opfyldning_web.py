"""Opfyldningsliste: gårsdagens (eller en valgt dags) solgte varer med flueben, når de er fyldt op."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import tjek_csrf, vis
from . import leverandoer as lr
from .dashboard_web import dansk_dag
from .live import i_dag
from .opfyldning import Opfyldning

STI = "/rapporter/opfyldning"
router = APIRouter(prefix=STI, dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])


def _opf(request: Request) -> Opfyldning:
    st = request.app.state
    if not hasattr(st, "opfyldning"):
        def lev_navne():
            with st.ddd.bd.db.forbindelse() as c:
                return lr.navne(c)["lev"]
        st.opfyldning = Opfyldning(st.live, getattr(st, "produkter", None), lev_navne)
    return st.opfyldning


def _billeder(request: Request, varer: list[dict]) -> None:
    """Et billede pr. vare. Adresserne går gennem denne side, så personalet også kan se dem."""
    numre = sorted({n for v in varer for n in v["edbnumre"]})
    p = getattr(request.app.state, "produkter", None)
    urler = {}
    if numre and p is not None and hasattr(p, "billed_urler"):
        try:
            urler = p.billed_urler(numre)
        except Exception:  # et billede må aldrig vælte listen
            urler = {}
    for v in varer:
        u = next((urler[n] for n in v["edbnumre"] if n in urler), None)
        v["billede"] = f"{STI}/billede/{u.rsplit('/', 1)[1]}" if u else None


@router.get("")
def liste(request: Request, dato: str = ""):
    o = _opf(request)
    i_d = i_dag()
    dage = o.dage(i_d)
    try:
        valgt = date.fromisoformat(dato) if dato else None
    except ValueError:
        valgt = None
    if valgt is None or valgt >= i_d:
        # Automatisk: i går, eller den seneste dag med salg før i dag
        valgt = dage[0]["dato"] if dage else i_d - timedelta(days=1)
    varer = o.liste(valgt)
    _billeder(request, varer)
    if valgt not in {d["dato"] for d in dage}:
        dage = sorted(dage + [{"dato": valgt, "linjer": sum(len(v["varianter"]) for v in varer),
                               "fyldt": sum(x["fyldt"] for v in varer for x in v["varianter"])}],
                      key=lambda d: d["dato"], reverse=True)
    return vis(request, "rapporter/opfyldning.html", varer=varer, valgt=valgt, dag_tekst=dansk_dag(valgt),
               dage=dage, dansk_dag=dansk_dag, i_gaar=i_d - timedelta(days=1))


@router.post("/flueben")
async def flueben(request: Request):
    form = await request.form()
    try:
        d = date.fromisoformat(str(form.get("dato", "")))
    except ValueError:
        raise HTTPException(400, "Ugyldig dato.")
    n = str(form.get("noegle", ""))[:200]
    if not n:
        raise HTTPException(400, "Mangler vare.")
    til = form.get("til") == "1"
    _opf(request).saet(d, n, til, request.state.bruger["navn"])
    if request.headers.get("x-requested-with") == "fetch":
        return JSONResponse({"ok": True, "til": til})
    return RedirectResponse(f"{STI}?dato={d.isoformat()}", 303)


@router.get("/billede/{noegle}")
def billede(request: Request, noegle: str):
    """Samme billeder som under Produkter: tallet er en vare i SUMOshop, 'e' foran er et billede lagt op i appen."""
    nr = noegle.removeprefix("e")
    if not (nr.isascii() and nr.isdigit()):
        raise HTTPException(404, "Billedet findes ikke.")
    st = request.app.state
    fil = st.egne_billeder.vis_fil(int(nr)) if noegle[0] == "e" else st.produktbilleder.fil(int(nr))
    if not fil.is_file():
        raise HTTPException(404, "Billedet findes ikke.")
    return FileResponse(fil, media_type="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})
