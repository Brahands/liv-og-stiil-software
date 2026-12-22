"""Finans: sider for ejerne. Første undermodul er el-afregninger fra Verdo."""
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse, Response

from ..integrationer.economic import Economic, EconomicFejl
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
    return vis(request, "finans/economic.html", klar=e.klar, aftale=None, fejl=None)


@router.post("/economic/test")
def economic_test(request: Request):
    e = economic(request)
    aftale, fejl = None, None
    try:
        aftale = e.om_aftalen()
    except EconomicFejl as ex:
        fejl = str(ex)
    return vis(request, "finans/economic.html", klar=e.klar, aftale=aftale, fejl=fejl)
