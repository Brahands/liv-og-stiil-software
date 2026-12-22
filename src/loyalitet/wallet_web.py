"""Loyalitet: ruter til Wallet-kortet.

/k/<token>/wallet/apple.pkpass   kunden henter kortet til iPhone
/k/<token>/wallet/google         kunden sendes til Google Wallet
/wallet/apple/v1/...             Apples web service (telefonen tilmelder sig og henter nye udgaver)
/wallet/billeder/...             billeder, som Google henter (logo og stempler)
/loyalitet/scan/<serial>         personalet scanner QR-koden på kortet og lander på kunden
/loyalitet/wallet                opsætning (kun ejere)
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse, Response

from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .klub import KLIP_TIL_GAVEKORT
from .wallet import MAKS_BESKED, WalletFejl, http_dato, ikon, stempelbillede

log = logging.getLogger("liv-og-stiil.wallet")
PKPASS = "application/vnd.apple.pkpass"
MAKS_FIL = 200_000


def wallet(request: Request):
    return request.app.state.wallet


# ---------------------------------------------------------------------- kunden
kunde = APIRouter()


def _medlem(request: Request, token: str):
    m = request.app.state.klub.hent_via_token(token)
    if not m or m["status"] != "aktiv":
        raise HTTPException(404, "Siden findes ikke. Måske er du slettet fra kundeklubben.")
    return m


@kunde.get("/k/{token}/wallet/apple.pkpass")
def apple_kort(request: Request, token: str):
    w = wallet(request)
    pas = w.pas_for(_medlem(request, token)["id"])
    try:
        data = w.apple_pkpass(pas)
    except WalletFejl as e:
        raise HTTPException(503, str(e)) from e
    return Response(data, media_type=PKPASS,
                    headers={"Content-Disposition": 'attachment; filename="liv-og-stiil-klippekort.pkpass"',
                             "Cache-Control": "no-store"})


@kunde.get("/k/{token}/wallet/google")
def google_kort(request: Request, token: str):
    w = wallet(request)
    pas = w.pas_for(_medlem(request, token)["id"])
    try:
        return RedirectResponse(w.google_link(pas), 303)
    except WalletFejl as e:
        raise HTTPException(503, str(e)) from e


# ---------------------------------------------------------------------- billeder til Google
billeder = APIRouter(prefix="/wallet/billeder")


@billeder.get("/ikon-660.png")
def google_ikon():
    return Response(ikon(660, "sandbeige"), media_type="image/png", headers={"Cache-Control": "public, max-age=86400"})


@billeder.get("/stempler-{klip}.png")
def google_stempler(klip: int):
    if not 0 <= klip <= KLIP_TIL_GAVEKORT:
        raise HTTPException(404)
    return Response(stempelbillede(klip, 1032, 336), media_type="image/png",
                    headers={"Cache-Control": "public, max-age=86400"})


# ---------------------------------------------------------------------- Apples web service
apple = APIRouter(prefix="/wallet/apple/v1")


def _tjek_type(request: Request, pass_type: str) -> None:
    info = wallet(request).ops.apple_info()
    if not info or pass_type != info["pass_type_id"]:
        raise HTTPException(404)


@apple.post("/devices/{enhed}/registrations/{pass_type}/{serial}")
async def apple_registrer(request: Request, enhed: str, pass_type: str, serial: str):
    _tjek_type(request, pass_type)
    w = wallet(request)
    if not w.tjek_auth(serial, request.headers.get("authorization")):
        return Response(status_code=401)
    try:
        push = (await request.json())["pushToken"]
    except Exception:  # noqa: BLE001
        return Response(status_code=400)
    return Response(status_code=201 if w.registrer_enhed(enhed, serial, str(push)) else 200)


@apple.delete("/devices/{enhed}/registrations/{pass_type}/{serial}")
def apple_afregistrer(request: Request, enhed: str, pass_type: str, serial: str):
    _tjek_type(request, pass_type)
    w = wallet(request)
    if not w.tjek_auth(serial, request.headers.get("authorization")):
        return Response(status_code=401)
    w.afregistrer_enhed(enhed, serial)
    return Response(status_code=200)


@apple.get("/devices/{enhed}/registrations/{pass_type}")
def apple_opdaterede(request: Request, enhed: str, pass_type: str, passesUpdatedSince: str | None = None):  # noqa: N803
    _tjek_type(request, pass_type)
    serials, sidst = wallet(request).opdaterede(enhed, passesUpdatedSince)
    if not serials:
        return Response(status_code=204)
    return JSONResponse({"serialNumbers": serials, "lastUpdated": str(sidst)})


@apple.get("/passes/{pass_type}/{serial}")
def apple_hent_kort(request: Request, pass_type: str, serial: str):
    _tjek_type(request, pass_type)
    w = wallet(request)
    pas = w.tjek_auth(serial, request.headers.get("authorization"))
    if not pas:
        return Response(status_code=401)
    return Response(w.apple_pkpass(pas), media_type=PKPASS,
                    headers={"Last-Modified": http_dato(pas["opdateret"]), "Cache-Control": "no-cache"})


@apple.post("/log")
async def apple_log(request: Request):
    try:
        for linje in (await request.json()).get("logs", [])[:20]:
            log.info("Apple Wallet: %s", str(linje)[:300])
    except Exception:  # noqa: BLE001
        pass
    return Response(status_code=200)


# ---------------------------------------------------------------------- personalet
personale = APIRouter(prefix="/loyalitet", dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])


@personale.get("/scan/{serial}")
def scan(request: Request, serial: str):
    pas = wallet(request).pas_via_serial(serial)
    if not pas or not pas["medlem_id"]:
        raise HTTPException(404, "Kortet hører ikke til en kunde længere (måske slettet).")
    return RedirectResponse(f"/loyalitet/kunde/{pas['medlem_id']}", 303)


@personale.get("/opsaetning/wallet", dependencies=[Depends(kraev_rolle("ejer"))])
def opsaetning(request: Request):
    w = wallet(request)
    ops = w.ops
    konto = ops.google_konto_data()
    return vis(request, "loyalitet/wallet.html", apple=ops.apple_info(), apple_klar=ops.apple_klar,
               har_noegle=ops.apple_noegle.exists(), har_wwdr=ops.apple_wwdr.exists(),
               issuer=ops.google_issuer, google_email=(konto or {}).get("client_email", ""),
               google_klar=ops.google_klar, tal=w.status_tekst(), modtagere=w.modtagere(), beskeder=w.beskeder(),
               maks_besked=MAKS_BESKED,
               https=request.app.state.ind.base_url.startswith("https://"))


@personale.post("/wallet/apple/anmodning", dependencies=[Depends(kraev_rolle("ejer"))])
def apple_anmodning(request: Request):
    return Response(wallet(request).ops.apple_anmodning(), media_type="application/pkcs10",
                    headers={"Content-Disposition": 'attachment; filename="liv-og-stiil-anmodning.certSigningRequest"'})


async def _fil(request: Request, felt: str) -> bytes | None:
    f = (await request.form()).get(felt)
    if not getattr(f, "filename", ""):
        besked(request, "Vælg en fil først.", "fejl")
        return None
    data = await f.read()
    if len(data) > MAKS_FIL:
        besked(request, "Filen er for stor til at være den rigtige.", "fejl")
        return None
    return data


@personale.post("/wallet/apple/certifikat", dependencies=[Depends(kraev_rolle("ejer"))])
async def apple_certifikat(request: Request):
    data = await _fil(request, "certifikat")
    if data is not None:
        ops = wallet(request).ops
        try:
            info = ops.gem_apple_certifikat(data)
            besked(request, f"Certifikatet er gemt ({info['pass_type_id']}).")
            try:
                ops.hent_wwdr()
            except Exception:  # noqa: BLE001
                besked(request, "Apples mellemcertifikat kunne ikke hentes automatisk. Upload det nederst på siden.", "advarsel")
        except WalletFejl as e:
            besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet/opsaetning/wallet", 303)


@personale.post("/wallet/apple/wwdr", dependencies=[Depends(kraev_rolle("ejer"))])
async def apple_wwdr(request: Request):
    data = await _fil(request, "wwdr")
    if data is not None:
        try:
            wallet(request).ops.gem_wwdr(data)
            besked(request, "Apples mellemcertifikat er gemt.")
        except WalletFejl as e:
            besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet/opsaetning/wallet", 303)


@personale.post("/wallet/google", dependencies=[Depends(kraev_rolle("ejer"))])
async def google(request: Request):
    form = await request.form()
    ops = wallet(request).ops
    issuer = "".join(ch for ch in str(form.get("issuer", "")) if ch.isdigit())
    if issuer:
        ops.saet("google_issuer_id", issuer)
        besked(request, "Udsteder-id er gemt.")
    if getattr(form.get("noeglefil"), "filename", ""):
        data = await _fil(request, "noeglefil")
        if data is not None:
            try:
                email = ops.gem_google_konto(data)
                besked(request, f"Nøglefilen er gemt. Husk at give {email} adgang i Google Pay & Wallet Console.")
            except WalletFejl as e:
                besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet/opsaetning/wallet", 303)


@personale.get("/wallet-beskeder")
def wallet_beskeder(request: Request):
    """Send en besked til Wallet-kortene uden adgang til resten af Wallet-opsætningen."""
    w = wallet(request)
    return vis(request, "loyalitet/wallet_beskeder.html", apple_klar=w.ops.apple_klar, google_klar=w.ops.google_klar,
               modtagere=w.modtagere(), beskeder=w.beskeder(), maks_besked=MAKS_BESKED)


@personale.post("/wallet/besked")
async def send_besked(request: Request):
    f = await request.form()
    tilbage = ("/loyalitet/opsaetning/wallet" if f.get("tilbage") == "/loyalitet/opsaetning/wallet" and request.state.admin
               else "/loyalitet/wallet-beskeder") + "#besked"
    if f.get("bekraeft") != "ja":
        besked(request, "Sæt flueben for at bekræfte, at beskeden skal sendes.", "fejl")
        return RedirectResponse(tilbage, 303)
    try:
        antal = wallet(request).send_besked(str(f.get("tekst", "")), request.state.bruger["navn"])
        besked(request, f"Beskeden er sendt til {antal} Wallet-kort.")
    except WalletFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(tilbage, 303)
