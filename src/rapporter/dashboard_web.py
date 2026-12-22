"""Dashboard: dagens salg i realtid fra DDD (robotten læser hvert 5. minut). Kun for ejere."""
from datetime import date, timedelta

from fastapi import APIRouter, Depends, Request

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import vis
from .live import i_dag

router = APIRouter(prefix="/dashboard", dependencies=[Depends(kraev_rolle("ejer"))])

UGEDAGE = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
MAANEDER = ["januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober",
            "november", "december"]


def dansk_dag(d: date) -> str:
    return f"{UGEDAGE[d.weekday()]} den {d.day}. {MAANEDER[d.month - 1]} {d.year}"


def _billeder(request: Request, top: list[dict]) -> None:
    """Billede pr. vare via produkterne (SUMOshop-billeder og dem, der er lagt op i appen)."""
    numre = {int(n) for v in top for n in (v["edbnr"] or "").split(",") if n.strip().isdigit()}
    urler = {}
    p = getattr(request.app.state, "produkter", None)
    if numre and p is not None and hasattr(p, "billed_urler"):
        try:
            urler = p.billed_urler(sorted(numre))
        except Exception:  # et billede må aldrig vælte dashboardet
            urler = {}
    for v in top:
        v["billede"] = next((urler[int(n)] for n in (v["edbnr"] or "").split(",")
                             if n.strip().isdigit() and int(n) in urler), None)


@router.get("")
def dashboard(request: Request, top: str = "10", efter: str = "antal"):
    live = request.app.state.live
    d = i_dag()
    antal = {"20": 20, "alle": 0}.get(top, 10)  # 0 = alle dagens solgte varer
    efter = "beloeb" if efter == "beloeb" else "antal"
    t = live.trafik(d)
    # Samme ugedag sidste år (52 uger tilbage), hele dagen, fra de daglige finansrapporter
    sa_dag = d - timedelta(days=364)
    sa = request.app.state.ddd.bd.rapport(sa_dag)
    liste = live.top(d, antal, efter)
    _billeder(request, liste)
    return vis(request, "rapporter/dashboard.html", t=t, d=d, dag_tekst=dansk_dag(d), sa=sa, sa_dag=sa_dag,
               sa_tekst=dansk_dag(sa_dag), top=liste, antal=antal, efter=efter,
               linjer_tid=live.linjer_hentet(d), forloeb=live.forloeb(d))
