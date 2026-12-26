"""Rapporter (7. hovedpunkt): rapporter bygget på data fra DDD Retail. Kun for ejere (omsætningstal)."""
import csv
import io
from urllib.parse import urlencode
from datetime import date, datetime, timedelta

from fastapi import APIRouter, Depends, Request
from fastapi.responses import Response

from ..db import DK
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import vis
from . import leverandoer as lr

router = APIRouter(prefix="/rapporter", dependencies=[Depends(kraev_rolle("ejer"))])

# De tre rapporter fra DDD's Lagerstatistikker (udskrift 44, 45 og 46), bygget på de samme artikeldata.
RAPPORTER = {
    "leverandoer": {"titel": "Leverandørrapport", "niveauer": ("lev", "vgr", "artikel"), "fil": "leverandoerrapport"},
    "varegruppe": {"titel": "Varegrupperapport", "niveauer": ("vgr", "artikel"), "fil": "varegrupperapport"},
    "lev-vgr": {"titel": "Leverandør-varegrupperapport", "niveauer": ("levvgr", "vgrlev"),
                "fil": "leverandoer-varegrupperapport"},
}


def _db(request: Request):
    return request.app.state.ddd.bd.db


def _dato(tekst: str, standard: date) -> date:
    try:
        return date.fromisoformat(tekst) if tekst else standard
    except ValueError:
        return standard


def _tal(tekst: str) -> int | None:
    return int(tekst) if tekst and tekst.strip().lstrip("-").isdigit() else None


def genveje(i_dag: date) -> list[tuple[str, date, date]]:
    """Faste perioder. Regnskabsåret går fra 1/7 til 30/6."""
    i_gaar = i_dag - timedelta(days=1)
    m_start = i_gaar.replace(day=1)
    forrige_slut = m_start - timedelta(days=1)
    fy = date(i_gaar.year if i_gaar.month >= 7 else i_gaar.year - 1, 7, 1)
    kv_maaned = ((i_gaar.month - 7) % 12) // 3 * 3  # måneder efter juli, hvor kvartalet starter
    kv_start = date(fy.year + (fy.month + kv_maaned - 1) // 12, (fy.month + kv_maaned - 1) % 12 + 1, 1)
    return [
        ("Måned til dato", m_start, i_gaar),
        ("Sidste måned", forrige_slut.replace(day=1), forrige_slut),
        ("Kvartal til dato", kv_start, i_gaar),
        ("Regnskabsår til dato", fy, i_gaar),
        ("Sidste regnskabsår", date(fy.year - 1, 7, 1), fy - timedelta(days=1)),
    ]


def _rapport(request: Request, q: dict, navn: str = "leverandoer"):
    i_dag = datetime.now(DK).date()
    g = genveje(i_dag)
    fra = _dato(q.get("fra", ""), g[3][1])
    til = _dato(q.get("til", ""), g[3][2])
    valg = {
        "fra": fra, "til": til,
        "niveau": q.get("niveau") if q.get("niveau") in RAPPORTER[navn]["niveauer"] else RAPPORTER[navn]["niveauer"][0],
        "lev": _tal(q.get("lev", "")), "vgr": _tal(q.get("vgr", "")),
        "soeg": q.get("soeg", "")[:60], "webshop": q.get("webshop") == "1",
        "sorter": q.get("sorter") if q.get("sorter") in lr.KOLONNER else "netto",
        "faldende": q.get("ret", "ned") != "op",
    }
    r = lr.lav(_db(request), fra, til, valg["niveau"], valg["lev"], valg["vgr"], valg["soeg"],
               valg["webshop"], valg["sorter"], valg["faldende"])
    return r, valg, g


@router.get("")
def forside(request: Request):
    from ..omraader import OMRAADER
    return vis(request, "omraade_forside.html", omraade=next(o for o in OMRAADER if o["noegle"] == "rapporter"))


def _side(request: Request, navn: str):
    q = dict(request.query_params)
    r, valg, g = _rapport(request, q, navn)
    db = _db(request)
    sti = f"/rapporter/{navn}"

    def url(sti: str = sti, **aendr) -> str:
        ny = {k: v for k, v in q.items() if v not in ("", None)}
        ny.update({k: v for k, v in aendr.items()})
        ny = {k: v for k, v in ny.items() if v not in ("", None)}
        return sti + ("?" + urlencode(ny) if ny else "")

    rap = RAPPORTER[navn]
    return vis(request, "rapporter/leverandoer.html", r=r, valg=valg, genveje=g, kolonner=lr.KOLONNER,
               niveauer={k: lr.NIVEAUER[k] for k in rap["niveauer"]}, titel=rap["titel"], sti=sti,
               leverandoerer=lr.leverandoerer(db), varegrupper=lr.varegrupper(db),
               hentet=lr.hentede_perioder(db), q=q, url=url)


def _csv(request: Request, navn: str):
    r, valg, _ = _rapport(request, dict(request.query_params), navn)
    ud = io.StringIO()
    w = csv.writer(ud, delimiter=";")
    kryds = r.niveau in lr.KRYDS
    if r.niveau == "artikel":
        hoved = ["Artikel", "Varenr", "Leverandør nr", "Varegruppe nr", "Webshop"]
    elif kryds:
        hoved = ["Leverandør", "Varegruppe", "Leverandør nr", "Varegruppe nr"]
    else:
        hoved = [lr.NIVEAUER[r.niveau], "Nr"]
    felter = [k for k in lr.KOLONNER if k != "navn"]
    w.writerow(hoved + [lr.KOLONNER[k][0] for k in felter] + ["Lager stk. sidste år", "Lagerværdi sidste år"])

    def tal(v):
        return "" if v is None else str(v).replace(".", ",")

    def raekke(li, start):
        w.writerow(start + [tal(li.tal.get(k)) for k in felter] + [li.tal["ulag_ant_sa"], li.tal["ulag_bel_sa"]])

    if kryds:
        for o, under in r.grupper:
            for li in under:
                lev_navn, vgr_navn = (o.navn, li.navn) if r.niveau == "levvgr" else (li.navn, o.navn)
                raekke(li, [lev_navn, vgr_navn, li.lev, li.vgr])
            raekke(o, [o.navn if r.niveau == "levvgr" else "", "" if r.niveau == "levvgr" else o.navn,
                       "I alt", ""])
        raekke(r.i_alt, ["I alt", "", "", ""])
    else:
        for li in r.linjer + [r.i_alt]:
            start = [li.navn] + ([li.varenr, li.lev or "", li.vgr or "", "ja" if li.webshop else ""]
                                 if r.niveau == "artikel" else [li.noegle[0] if li is not r.i_alt else ""])
            raekke(li, start)
    fil = f"{RAPPORTER[navn]['fil']}_{r.niveau}_{valg['fra']:%Y-%m-%d}_{valg['til']:%Y-%m-%d}.csv"
    return Response("\ufeff" + ud.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="{fil}"'})


@router.get("/leverandoer")
def leverandoer(request: Request):
    return _side(request, "leverandoer")


@router.get("/leverandoer.csv")
def leverandoer_csv(request: Request):
    return _csv(request, "leverandoer")


@router.get("/varegruppe")
def varegruppe(request: Request):
    return _side(request, "varegruppe")


@router.get("/varegruppe.csv")
def varegruppe_csv(request: Request):
    return _csv(request, "varegruppe")


@router.get("/lev-vgr")
def lev_vgr(request: Request):
    return _side(request, "lev-vgr")


@router.get("/lev-vgr.csv")
def lev_vgr_csv(request: Request):
    return _csv(request, "lev-vgr")


@router.get("/omsaetning")
def omsaetning(request: Request, dato: str = "", maal: str = "netto2"):
    from . import omsaetning as om
    from .dashboard_web import dansk_dag
    db = _db(request)
    i_dag = datetime.now(DK).date()
    seneste = om.seneste_dato(db, i_dag)
    d = _dato(dato, seneste or i_dag - timedelta(days=1))
    if d >= i_dag:
        d = seneste or i_dag - timedelta(days=1)
    maal = maal if maal in om.FELTER else "netto2"
    return vis(request, "rapporter/omsaetning.html", perioder=om.beregn(db, d, maal),
               maaneder=om.maaned_for_maaned(db, d, maal), d=d, dag_tekst=dansk_dag(d), maal=maal,
               seneste=seneste, fy=om.fy_start(d))
