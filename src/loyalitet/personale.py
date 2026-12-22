"""Loyalitet: sider for personalet (kræver login). Bruges fra en genvej ved kassen."""
import io

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .klub import KLIP_TIL_GAVEKORT, KlubFejl, kr_til_oere, navne_fra_form, normaliser_mobil, vis_mobil

router = APIRouter(prefix="/loyalitet", dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])


def klub(request: Request):
    return request.app.state.klub


def navn(request: Request) -> str:
    return request.state.bruger["navn"]


def hent_medlem(request: Request, medlem_id: int):
    m = klub(request).hent(medlem_id)
    if not m:
        raise HTTPException(404, "Kunden findes ikke (måske slettet).")
    return m


def _resultater(request: Request, q: str):
    k = klub(request)
    return [(m, k.status(m["id"])) for m in k.soeg(q)]


@router.get("")
def forside(request: Request, q: str = ""):
    return vis(request, "loyalitet/forside.html", q=q, resultater=_resultater(request, q), vis_mobil=vis_mobil,
               min_soeg=klub(request).MIN_SOEG)


@router.get("/soeg")
def soeg(request: Request, q: str = ""):
    """Bruges af søgefeltet, mens man skriver: kun resultatlisten."""
    return vis(request, "loyalitet/_resultater.html", q=q, resultater=_resultater(request, q), vis_mobil=vis_mobil,
               min_soeg=klub(request).MIN_SOEG)


@router.post("/kunde")
async def opret(request: Request):
    f = await request.form()
    k = klub(request)
    try:
        mid = k.opret_medlem(**navne_fra_form(f), mobil=str(f.get("mobil", "")), email=str(f.get("email", "")),
                             status="afventer", oprettet_af=f"personale: {navn(request)}")
    except KlubFejl as e:
        try:
            findes = k.hent_via_mobil(normaliser_mobil(str(f.get("mobil", ""))))
        except KlubFejl:
            findes = None
        if findes:
            besked(request, f"{findes['navn']} findes allerede med det nummer. Her er kunden, så du kan rette oplysningerne.", "advarsel")
            return RedirectResponse(f"/loyalitet/kunde/{findes['id']}", 303)
        besked(request, str(e), "fejl")
        return RedirectResponse("/loyalitet", 303)
    kanal = "mail" if f.get("bekraeft_via") == "mail" and str(f.get("email", "")).strip() and k.afsender.mail_klar else "sms"
    k.send_bekraeftelse(k.hent(mid), kanal)
    besked(request, f"Kunden er oprettet og har fået en {'mail' if kanal == 'mail' else 'sms'}, så de selv kan bekræfte. "
                    "Du kan godt give klip med det samme.")
    return RedirectResponse(f"/loyalitet/kunde/{mid}", 303)


@router.get("/kunde/{medlem_id}")
def kunde(request: Request, medlem_id: int):
    k = klub(request)
    m = hent_medlem(request, medlem_id)
    return vis(request, "loyalitet/kunde.html", m=m, status=k.status(medlem_id), koeb=k.koebsliste(medlem_id),
               gavekort=k.gavekort_for(medlem_id), samtykker=k.samtykker(medlem_id),
               samtykkelog=k.samtykkelog(medlem_id), haendelser=k.haendelser(medlem_id),
               vis_mobil=vis_mobil, klip_til_gavekort=KLIP_TIL_GAVEKORT)


@router.post("/kunde/{medlem_id}/koeb")
async def koeb(request: Request, medlem_id: int):
    f = await request.form()
    hent_medlem(request, medlem_id)
    try:
        res = klub(request).registrer_koeb(medlem_id, kr_til_oere(str(f.get("beloeb", ""))), navn(request),
                                         bon_nr=str(f.get("bon_nr", "")))
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)
    s = res["status"]
    tekst = f"{res['klip']} klip givet. Kunden har nu {s.klip} klip og mangler {s.mangler}."
    for g in res["nye_gavekort"]:
        tekst += f" Nyt gavekort {g['kode']} er udstedt og sendt til kunden."
    if not res["nye_gavekort"]:
        tekst += {"mail": " Kunden har fået en mail om købet.", "sms": " Kunden har fået en sms om købet.",
                  "ingen": " Kunden har ikke valgt beskeder (eller mail er ikke sat op endnu), så der er ikke sendt noget."}[res["besked"]]
    besked(request, tekst)
    return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)


@router.post("/koeb/{koeb_id}/retur")
async def retur(request: Request, koeb_id: int):
    f = await request.form()
    medlem_id = int(f.get("medlem_id", 0))
    try:
        res = klub(request).registrer_retur(koeb_id, kr_til_oere(str(f.get("beloeb", ""))), navn(request))
        besked(request, f"Retur registreret. {res['fjernet']} klip fjernet.")
        if res["advarsel"]:
            besked(request, res["advarsel"], "advarsel")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)


@router.post("/kunde/{medlem_id}/rediger")
async def rediger(request: Request, medlem_id: int):
    f = await request.form()
    try:
        klub(request).opdater_kontakt(medlem_id, email=str(f.get("email", "")), bruger=navn(request), **navne_fra_form(f))
        besked(request, "Oplysningerne er gemt.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)


@router.post("/kunde/{medlem_id}/send-bekraeftelse")
async def send_bekraeftelse(request: Request, medlem_id: int):
    f = await request.form()
    m = hent_medlem(request, medlem_id)
    kanal = "mail" if f.get("kanal") == "mail" and m["email"] and klub(request).afsender.mail_klar else "sms"
    klub(request).send_bekraeftelse(m, kanal)
    besked(request, f"Bekræftelsen er sendt igen på {'mail' if kanal == 'mail' else 'sms'}.")
    return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)


@router.get("/kunde/{medlem_id}/eksport")
def eksport(request: Request, medlem_id: int):
    hent_medlem(request, medlem_id)
    return Response(klub(request).eksport(medlem_id), media_type="application/json",
                    headers={"Content-Disposition": f"attachment; filename=kunde-{medlem_id}.json"})


@router.post("/kunde/{medlem_id}/slet")
async def slet(request: Request, medlem_id: int):
    f = await request.form()
    if f.get("bekraeft") != "ja":
        besked(request, "Sæt flueben for at bekræfte sletningen.", "fejl")
        return RedirectResponse(f"/loyalitet/kunde/{medlem_id}", 303)
    klub(request).slet_medlem(medlem_id, f"personale: {navn(request)}")
    besked(request, "Kunden og alle personoplysninger er slettet.")
    return RedirectResponse("/loyalitet", 303)


@router.get("/gavekort")
def gavekortliste(request: Request, q: str = ""):
    return vis(request, "loyalitet/gavekort.html", kort=klub(request).aktive_gavekort(q.strip()), q=q, vis_mobil=vis_mobil)


@router.post("/gavekort/{gid}/indloes")
def indloes(request: Request, gid: int):
    try:
        g = klub(request).indloes(gid, navn(request))
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(request.headers.get("referer") or "/loyalitet/gavekort", 303)
    return RedirectResponse(f"/loyalitet/gavekort/{g['id']}/indloest", 303)


@router.get("/gavekort/{gid}/indloest")
def indloest(request: Request, gid: int):
    g = klub(request).gavekort_via_id(gid)
    if not g:
        raise HTTPException(404)
    return vis(request, "loyalitet/indloest.html", g=g)


@router.post("/gavekort/{gid}/annuller")
async def annuller(request: Request, gid: int):
    if request.state.bruger["rolle"] != "ejer":
        raise HTTPException(403, "Kun ejere kan annullere gavekort.")
    f = await request.form()
    g = klub(request).gavekort_via_id(gid)
    try:
        klub(request).annuller_gavekort(gid, str(f.get("grund", "")).strip() or "Ingen grund angivet", navn(request))
        besked(request, "Gavekortet er annulleret.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/loyalitet/kunde/{g['medlem_id']}" if g and g["medlem_id"] else "/loyalitet/gavekort", 303)


@router.post("/gavekort/{gid}/send-igen")
def send_igen(request: Request, gid: int):
    k = klub(request)
    g = k.gavekort_via_id(gid)
    if not g or not g["medlem_id"]:
        raise HTTPException(404)
    k.send_gavekort(g)
    besked(request, "Gavekortet er sendt igen.")
    return RedirectResponse(f"/loyalitet/kunde/{g['medlem_id']}", 303)


@router.get("/qr")
def qr_side(request: Request):
    return vis(request, "loyalitet/qr.html", url=f"{request.app.state.ind.base_url}/k/tilmeld")


@router.get("/plakat.pdf")
def plakat(request: Request):
    from .plakat_pdf import lav_plakat
    return Response(lav_plakat(f"{request.app.state.ind.base_url}/k/tilmeld"), media_type="application/pdf",
                    headers={"Content-Disposition": "inline; filename=liv-og-stiil-kundeklub-plakat.pdf"})


@router.get("/qr.png")
def qr_png(request: Request):
    img = qrcode.make(f"{request.app.state.ind.base_url}/k/tilmeld", box_size=14, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return Response(buf.getvalue(), media_type="image/png")


@router.get("/opsaetning")
def opsaetning(request: Request):
    """Opsætning af Loyalitet. Flere punkter kommer til senere."""
    undersider = [{"navn": "Udbakke", "href": "/loyalitet/opsaetning/udbakke",
                   "tekst": "Alle sms'er og mails, appen har sendt til kunderne, og om de er kommet frem."}]
    if request.state.bruger["rolle"] == "ejer":
        undersider.append({"navn": "Wallet", "href": "/loyalitet/opsaetning/wallet",
                           "tekst": "Klippekortet i Apple Wallet og Google Wallet, og beskeder til kortene."})
    if request.state.bruger["rolle"] == "ejer" and request.app.state.ind.er_test:
        undersider.append({"navn": "Opret testkunder", "href": "/loyalitet/opsaetning/testkunder",
                           "tekst": "Kun på testsiden: 60 opdigtede kunder med forskellige klip, så søgningen kan prøves."})
    return vis(request, "omraade_forside.html", omraade={"noegle": "loyalitet", "navn": "Opsætning", "undersider": undersider})


@router.get("/opsaetning/testkunder", dependencies=[Depends(kraev_rolle("ejer"))])
def testkunder_side(request: Request):
    if not request.app.state.ind.er_test:
        raise HTTPException(404)
    return vis(request, "loyalitet/testkunder.html")


@router.post("/opsaetning/testkunder", dependencies=[Depends(kraev_rolle("ejer"))])
def testkunder(request: Request):
    try:
        n = klub(request).opret_testkunder()
        besked(request, f"{n} testkunder er oprettet. Prøv at søge efter fx 'ras' eller 'sen'.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet", 303)


@router.get("/udbakke")
@router.get("/wallet")
def gammel_adresse(request: Request):
    """Udbakke og Wallet lå direkte i menuen indtil 22-12-2026. Gamle links virker stadig."""
    return RedirectResponse("/loyalitet/opsaetning" + request.url.path.removeprefix("/loyalitet"), 307)


@router.get("/opsaetning/udbakke")
def udbakke(request: Request):
    return vis(request, "loyalitet/udbakke.html", rækker=klub(request).udbakke(), test=request.app.state.ind.testtilstand)
