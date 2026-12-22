"""Finans: sider for ejerne. Første undermodul er el-afregninger fra Verdo."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

import io
import re
import zipfile

from ..integrationer.economic import Economic, EconomicFejl, IkkeFundet
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .el import Dublet
from .verdo import STANDARD_KONTI, VerdoFejl, csv_kassekladde, posteringer

router = APIRouter(prefix="/finans", dependencies=[Depends(kraev_rolle("ejer")), Depends(tjek_csrf)])

MAKS_PDF = 10 * 1024 * 1024


def el(request: Request):
    return request.app.state.el


@router.get("")
def forside():
    return RedirectResponse("/finans/el", 303)


@router.get("/el")
def oversigt(request: Request):
    e = el(request)
    return vis(request, "finans/el.html", fakturaer=e.alle(), forbrug=e.forbrug()[:16], navne=e.maalernavne())


@router.post("/el/upload")
async def upload(request: Request):
    form = await request.form()
    filer = [f for f in form.getlist("pdf") if getattr(f, "filename", "")]
    if not filer:
        besked(request, "Vælg en eller flere PDF-fakturaer fra Verdo.", "fejl")
        return RedirectResponse("/finans/el", 303)
    sidste = None
    for fil in filer:
        data = await fil.read()
        if len(data) > MAKS_PDF or not data.startswith(b"%PDF"):
            besked(request, f"{fil.filename}: er ikke en PDF (eller er over 10 MB).", "fejl")
            continue
        try:
            sidste, f = el(request).indlaes(data, request.state.bruger["navn"])
            besked(request, f"{fil.filename}: faktura {f.fakturanr} er indlæst, og tallene går op.")
        except Dublet as e_:
            besked(request, f"{fil.filename}: {e_}", "advarsel")
        except VerdoFejl as e_:
            besked(request, f"{fil.filename}: {e_}", "fejl")
    if len(filer) == 1 and sidste:
        return RedirectResponse(f"/finans/el/{sidste}", 303)
    return RedirectResponse("/finans/el", 303)


def _hent(request: Request, fid: int):
    r = el(request).hent(fid)
    if not r:
        raise HTTPException(404, "Fakturaen findes ikke.")
    return r


@router.get("/el/{fid}")
def faktura(request: Request, fid: int):
    r = _hent(request, fid)
    e = el(request)
    f = e.faktura(fid)
    konti = e.konti()
    return vis(request, "finans/el_faktura.html", r=r, f=f, poster=posteringer(f, konti), konti=konti,
               navne=e.maalernavne())


@router.get("/el/{fid}/kassekladde.csv")
def csv(request: Request, fid: int):
    _hent(request, fid)
    e = el(request)
    f = e.faktura(fid)
    indhold = csv_kassekladde(posteringer(f, e.konti()))
    return Response(indhold.encode("utf-8-sig"), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f'attachment; filename="verdo-{f.fakturanr}-kassekladde.csv"'})


@router.get("/el/{fid}/pdf")
def pdf(request: Request, fid: int):
    r = _hent(request, fid)
    return FileResponse(el(request).bilag / r["pdf_fil"], media_type="application/pdf",
                        filename=f"Verdo {r['fakturanr']}.pdf")


@router.post("/el/{fid}/bogfoert")
async def bogfoert(request: Request, fid: int):
    form = await request.form()
    _hent(request, fid)
    el(request).marker_bogfoert(fid, form.get("bogfoert") == "1")
    return RedirectResponse(f"/finans/el/{fid}", 303)


@router.post("/el/{fid}/slet")
def slet(request: Request, fid: int):
    r = _hent(request, fid)
    el(request).slet(fid)
    besked(request, f"Faktura {r['fakturanr']} er slettet.")
    return RedirectResponse("/finans/el", 303)


@router.get("/el-indstillinger")
def indstillinger(request: Request):
    e = el(request)
    return vis(request, "finans/el_indstillinger.html", konti=e.konti(), navne=e.maalernavne())


@router.post("/el-indstillinger")
async def gem_indstillinger(request: Request):
    form = await request.form()
    e = el(request)
    e.gem_konti({k: form.get(k, "") for k in STANDARD_KONTI if k in form})
    if "refunder_minimumsafgift" not in form:
        e.gem_konti({"refunder_minimumsafgift": "0"})
    for k, v in form.items():
        if k.startswith("maaler_") and str(v).strip():
            e.gem_maalernavn(k.removeprefix("maaler_"), str(v))
    besked(request, "Indstillingerne er gemt.")
    return RedirectResponse("/finans/el-indstillinger", 303)


# ---------- e-conomic ----------

def economic(request: Request) -> Economic:
    ind = request.app.state.ind
    return Economic(ind.economic_app_token, ind.economic_aftale_token)


@router.get("/economic")
def economic_side(request: Request):
    e = economic(request)
    kladder, fejl = [], None
    if e.klar:
        try:
            kladder = e.kladder()
            for k in kladder:
                k["linjer"] = len(e.kladde_linjer(k["nummer"]))
        except EconomicFejl as ex:
            fejl = str(ex)
    return vis(request, "finans/economic.html", klar=e.klar, aftale=None, fejl=fejl, kladder=kladder)


@router.post("/economic/test")
def economic_test(request: Request):
    e = economic(request)
    aftale, fejl = None, None
    try:
        aftale = e.om_aftalen()
    except EconomicFejl as ex:
        fejl = str(ex)
    return vis(request, "finans/economic.html", klar=e.klar, aftale=aftale, fejl=fejl, kladder=[])


def _kladde(e: Economic, nummer: int) -> dict:
    k = next((k for k in e.kladder() if k["nummer"] == nummer), None)
    if not k:
        raise HTTPException(404, "Kladden findes ikke i e-conomic.")
    return k


def _filnavn(tekst: str) -> str:
    return re.sub(r"[^\w .,()&-]+", "-", tekst).strip(" .-")[:80] or "bilag"


@router.get("/economic/kladde/{nummer}")
def economic_kladde(request: Request, nummer: int):
    e = economic(request)
    try:
        k = _kladde(e, nummer)
        linjer = e.kladde_linjer(nummer)
        lev = e.leverandoernavne() if any(l["leverandoer"] for l in linjer) else {}
        konti = e.kontonavne()
    except EconomicFejl as ex:
        raise HTTPException(502, str(ex))
    for l in linjer:
        l["leverandoer_navn"] = lev.get(l["leverandoer"], "")
        l["konto_navn"] = konti.get(l["konto"], "")
        l["modkonto_navn"] = konti.get(l["modkonto"], "")
        l["advarsel"] = "fejl" in l["modkonto_navn"].lower() or "fejl" in l["konto_navn"].lower()
    bilag = list(dict.fromkeys(l["bilag"] for l in linjer if l["bilag"]))
    return vis(request, "finans/economic_kladde.html", k=k, linjer=linjer, bilag=bilag,
               i_alt=sum(l["beloeb"] or 0 for l in linjer),
               fakturaer=sum(-(l["beloeb"] or 0) for l in linjer if (l["beloeb"] or 0) < 0),
               kreditnotaer=sum(l["beloeb"] or 0 for l in linjer if (l["beloeb"] or 0) > 0),
               advarsler=sum(1 for l in linjer if l["advarsel"]))


def _bilag(e: Economic, nummer: int, bilag: int) -> tuple[bytes, str]:
    linjer = [l for l in e.kladde_linjer(nummer) if l["bilag"] == bilag]
    if not linjer or not linjer[0]["bilag_link"]:
        raise HTTPException(404, "Bilaget findes ikke i kladden.")
    navn = linjer[0]["tekst"] or linjer[0]["fakturanr"] or ""
    return e.bilag_pdf(linjer[0]["bilag_link"]), _filnavn(f"{bilag} {navn}") + ".pdf"


@router.get("/economic/kladde/{nummer}/bilag/{bilag}.pdf")
def economic_bilag(request: Request, nummer: int, bilag: int, hent: int = 0):
    e = economic(request)
    try:
        pdf, navn = _bilag(e, nummer, bilag)
    except IkkeFundet:
        raise HTTPException(404, f"Bilag {bilag} har ingen vedhæftet PDF i e-conomic.")
    except EconomicFejl as ex:
        raise HTTPException(502, str(ex))
    art = "attachment" if hent else "inline"
    return Response(pdf, media_type="application/pdf", headers={"Content-Disposition": f'{art}; filename="{navn}"'})


@router.get("/economic/kladde/{nummer}/bilag.zip")
def economic_bilag_zip(request: Request, nummer: int):
    e = economic(request)
    try:
        k = _kladde(e, nummer)
        linjer = e.kladde_linjer(nummer)
    except EconomicFejl as ex:
        raise HTTPException(502, str(ex))
    buf, mangler = io.BytesIO(), []
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        set_ = set()
        for l in linjer:
            if not l["bilag"] or l["bilag"] in set_ or not l["bilag_link"]:
                continue
            set_.add(l["bilag"])
            try:
                z.writestr(_filnavn(f"{l['bilag']} {l['tekst'] or l['fakturanr']}") + ".pdf", e.bilag_pdf(l["bilag_link"]))
            except IkkeFundet:
                mangler.append(str(l["bilag"]))
            except EconomicFejl as ex:
                raise HTTPException(502, str(ex))
        if mangler:
            z.writestr("bilag uden PDF.txt", "Disse bilag har ingen vedhæftet PDF i e-conomic: " + ", ".join(mangler))
    navn = _filnavn(f"e-conomic kladde {nummer} {k['navn']}") + ".zip"
    return Response(buf.getvalue(), media_type="application/zip", headers={"Content-Disposition": f'attachment; filename="{navn}"'})
