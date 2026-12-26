"""Liv og Stiil Software. Start: python -m src.app"""
import asyncio
import logging
import os
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .config import Indstillinger, hent_indstillinger
from .db import Database
from .butiksdata import web as butiksdata_web
from .butiksdata.tjeneste import DddHentning
from .butiksdata import produkter_web, varemodtagelse_web, varesletning_web, webshop_web
from .butiksdata.livesalg import Livesalg
from .butiksdata.natkoersel import Natkoersel
from .butiksdata.billedbank import Billedbank
from .butiksdata.leverandoerbilleder import Leverandoerbilleder
from .butiksdata.egne_billeder import EgneBilleder
from .butiksdata.produktbilleder import Produktbilleder
from .butiksdata.produkter import Produkter
from .butiksdata.varesletning import VareSletning
from .butiksdata.oprydning_bestilling import Bestillinger
from .butiksdata.webshop_oprydning import WebshopOprydning
from .butiksdata.robot import live_robot, url_kilde
from .butiksdata.webshop_robot import WebshopRobot
from .integrationer.sumoshop import SumoShop
from .rapporter import dashboard_web, opfyldning_web
from .rapporter import web as rapporter_web
from .rapporter.live import LiveSalg
from .finans import web as finans_web
from .sociale_medier import web as sociale_medier_web
from .finans.el import ElAfregninger
from .webshop import web as webshop_omraade
from .webshop import produkttekster_web
from .webshop.produkttekster import Produkttekster, SumoSkriv, ddd_opslag
from .liv_og_stiil import adgangsnoegler, appikon, billeder, brugere
from .loyalitet import kunde, personale
from .loyalitet import kundeaften, wallet_web
from .loyalitet.wallet import Wallet
from .loyalitet.klub import Klub
from .web import skabeloner

log = logging.getLogger("liv-og-stiil")


async def daglig_oprydning(app: FastAPI):
    while True:
        try:
            antal = await asyncio.to_thread(app.state.klub.ryd_op)
            await asyncio.to_thread(app.state.kundeaftener.ryd_op)
            await asyncio.to_thread(app.state.wallet.daglig)  # udløbne klip vises også i Wallet
            if antal:
                log.info("GDPR-oprydning: %s inaktive kunder slettet", antal)
        except Exception:  # noqa: BLE001
            log.exception("Oprydning fejlede")
        await asyncio.sleep(24 * 3600)


async def ddd_hentning(app: FastAPI):
    """Hvert 10. minut: læs nye DDD-rapporter fra SaClient, og hent de manglende om morgenen."""
    h = app.state.ddd
    if not h.bd.kendte_datoer() and h.ind.ddd_kassebilag:
        await asyncio.to_thread(h.bd.importer_arkiv)  # første start: læs Brians eksisterende bilag
    while True:
        try:
            await asyncio.to_thread(h.tik)
        except Exception:  # noqa: BLE001
            log.exception("DDD-hentning fejlede")
        await asyncio.sleep(600)


async def faktura_indbakke(app: FastAPI):
    """Hvert 10. minut: hent nye leverandørfakturaer fra postkassen (kun hvis Microsoft 365 er sat op)."""
    t = app.state.varemodtagelse
    while True:
        if t.indbakke.postkasse.klar:
            try:
                await asyncio.to_thread(t.tjek_indbakke)
            except Exception:  # noqa: BLE001
                log.exception("Faktura-indbakken fejlede")
        await asyncio.sleep(600)


async def produktbilleder(app: FastAPI):
    """Læs varerne i SUMOshop én gang i døgnet, og hent de billeder, der mangler."""
    while True:
        try:
            await asyncio.to_thread(app.state.produktbilleder.tik)
        except Exception:  # noqa: BLE001
            log.exception("Produktbilleder fejlede")
        await asyncio.sleep(600)


async def leverandoerbilleder(app: FastAPI):
    """Hvert minut: læs næste side af leverandørernes produktlister. Hver liste læses én gang om ugen."""
    await asyncio.sleep(60)
    while True:
        try:
            await asyncio.to_thread(app.state.leverandoerbilleder.tik)
        except Exception:  # noqa: BLE001
            log.exception("Leverandørernes billeder fejlede")
        await asyncio.sleep(60)


async def natkoersel(app: FastAPI):
    """Hvert andet minut: læs nye varelister, og lad om natten robotten læse varerne i DDD."""
    while True:
        await asyncio.sleep(120)
        try:
            await asyncio.to_thread(app.state.oprydning_bestilling.tik)  # først, så en bestilt oprydning ikke venter på nattens læsning
        except Exception:  # noqa: BLE001
            log.exception("Den bestilte oprydning fejlede")
        try:
            await asyncio.to_thread(app.state.natkoersel.tik)
        except Exception:  # noqa: BLE001
            log.exception("Natkørslen fejlede")


async def livesalg(app: FastAPI):
    """Hvert minut: er det tid til at hente dagens tal i DDD til dashboardet?"""
    while True:
        await asyncio.sleep(60)
        try:
            await asyncio.to_thread(app.state.livesalg.tik)
        except Exception:  # noqa: BLE001
            log.exception("Dagens tal fejlede")


def lav_app(ind: Indstillinger | None = None) -> FastAPI:
    ind = ind or hent_indstillinger()

    @asynccontextmanager
    async def livsforloeb(app: FastAPI):
        opgaver = [asyncio.create_task(daglig_oprydning(app)), asyncio.create_task(ddd_hentning(app)),
                   asyncio.create_task(faktura_indbakke(app)), asyncio.create_task(produktbilleder(app)),
                   asyncio.create_task(leverandoerbilleder(app)),
                   asyncio.create_task(natkoersel(app)), asyncio.create_task(livesalg(app))]
        yield
        for o in opgaver:
            o.cancel()

    app = FastAPI(title="Liv & Stiil", docs_url=None, redoc_url=None, openapi_url=None, lifespan=livsforloeb)
    app.state.ind = ind
    app.state.brugere = brugere.Brugere(Database(ind.data_dir / "fundament.db", brugere.SKEMA))
    app.state.adgangsnoegler = adgangsnoegler.Adgangsnoegler(app.state.brugere.db, ind.base_url)
    app.state.klub = Klub(ind)
    app.state.kundeaftener = kundeaften.Kundeaftener(app.state.klub)
    app.state.wallet = Wallet(app.state.klub)
    app.state.el = ElAfregninger(ind.data_dir)
    app.state.ddd = DddHentning(ind)
    app.state.live = LiveSalg(ind.data_dir)
    app.state.varemodtagelse = varemodtagelse_web.VaremodtagelseTjeneste(ind)
    app.state.produkter = Produkter(ind.data_dir)
    app.state.varemodtagelse.saet_produkter(app.state.produkter)
    app.state.egne_billeder = EgneBilleder(ind.data_dir, app.state.produkter)
    app.state.billedbank = Billedbank(ind.data_dir, app.state.egne_billeder)
    app.state.leverandoerbilleder = Leverandoerbilleder(app.state.egne_billeder)
    app.state.produktbilleder = Produktbilleder(ind.data_dir, app.state.produkter,
                                                SumoShop(ind.sumoshop_bruger, ind.sumoshop_noegle))
    # Teksterne på varerne. Testmiljøet ændrer aldrig noget i SUMOshop, medmindre SUMOSHOP_SKRIV_I_TEST=1
    skriv = ind.sumoshop_bruger and ind.sumoshop_noegle and (not ind.er_test or ind.sumoshop_skriv_i_test)
    app.state.produkttekster = Produkttekster(ind.data_dir, app.state.produktbilleder.sumo,
                                              SumoSkriv(ind.sumoshop_bruger, ind.sumoshop_noegle) if skriv else None,
                                              ind.anthropic_noegle, ddd=ddd_opslag(app.state.produkter, lambda: {
                                                  l["nr"]: l["navn"] for l in app.state.varemodtagelse.vm.leverandoerer()}))
    app.state.webshop_oprydning = WebshopOprydning(ind.data_dir, WebshopRobot(
        ind.ddd_chrome_profil, ind.ddd_butik_id, bruger=ind.ddd_bruger, kode=ind.ddd_kode,
        tilladt=not ind.er_test or ind.ddd_i_test, url=url_kilde(ind)), app.state.produkter, app.state.produktbilleder.sumo)
    app.state.webshop_oprydning.robot.sidemappe = ind.data_dir / "ddd-sider"
    app.state.varemodtagelse.webshop = app.state.webshop_oprydning.robot
    app.state.varesletning = VareSletning(ind.data_dir, app.state.webshop_oprydning, app.state.varemodtagelse.vm.varer_paa_vej)
    app.state.natkoersel = Natkoersel(app.state.produkter, app.state.webshop_oprydning, app.state.ddd)
    app.state.oprydning_bestilling = Bestillinger(ind.data_dir, app.state.produkter, app.state.webshop_oprydning,
                                                  lambda: not ind.er_test and app.state.ddd.maa_arbejde())
    app.state.livesalg = Livesalg(app.state.ddd, app.state.produkter, lambda: getattr(app.state, "live", None))
    app.state.webshop_oprydning.natrobot = live_robot(ind, klasse=WebshopRobot, laas=app.state.livesalg.robot.laas)
    app.state.webshop_oprydning.natrobot_klar = app.state.livesalg.ledig
    billeder.registrer(app)
    appikon.registrer(app)

    app.add_middleware(SessionMiddleware, secret_key=ind.secret_key, session_cookie="ls_session",
                       max_age=12 * 3600, same_site="lax", https_only=ind.base_url.startswith("https"))

    @app.middleware("http")
    async def sikkerhed(request: Request, call_next):
        svar = await call_next(request)
        svar.headers["Referrer-Policy"] = "no-referrer"  # tokens i links må ikke lække videre
        svar.headers["X-Content-Type-Options"] = "nosniff"
        svar.headers["X-Frame-Options"] = "DENY"
        svar.headers["X-Robots-Tag"] = "noindex, nofollow"
        return svar

    @app.exception_handler(HTTPException)
    async def fejlside(request: Request, exc: HTTPException):
        if exc.status_code in (301, 302, 303) and exc.headers and "Location" in exc.headers:
            return RedirectResponse(exc.headers["Location"], exc.status_code)
        return HTMLResponse(skabeloner.get_template("fejl.html").render(besked=exc.detail, kode=exc.status_code),
                            status_code=exc.status_code)

    app.mount("/static", StaticFiles(directory=str(Path(__file__).parent / "static")), name="static")
    app.include_router(adgangsnoegler.router)
    app.include_router(brugere.router)
    app.include_router(appikon.router)  # før billeder, så /indstillinger/billeder/app-ikon ikke er et billede-slot
    app.include_router(billeder.router)
    app.include_router(personale.router)
    app.include_router(kundeaften.personale)
    app.include_router(wallet_web.personale)
    app.include_router(wallet_web.kunde)
    app.include_router(wallet_web.apple)
    app.include_router(wallet_web.billeder)
    app.include_router(kundeaften.offentlig)  # før kunde.router, så /k/kundeaften ikke opfattes som et token
    app.include_router(kunde.router)
    app.include_router(finans_web.router)
    app.include_router(sociale_medier_web.router)
    app.include_router(varemodtagelse_web.router)  # før /butiksdata, så stierne ikke blandes
    app.include_router(varesletning_web.forside)
    app.include_router(varesletning_web.router)
    app.include_router(webshop_web.router)
    app.include_router(produkter_web.router)
    app.include_router(produkttekster_web.router)  # før webshop-området, så /webshop/tekster ikke blandes
    app.include_router(webshop_omraade.router)
    app.include_router(butiksdata_web.router)
    app.include_router(rapporter_web.router)
    app.include_router(dashboard_web.router)
    app.include_router(opfyldning_web.router)
    return app


def main():
    import uvicorn
    logging.basicConfig(level=logging.INFO)
    ind = hent_indstillinger()
    if ind.secret_key in ("skift-mig", "udvikling-ikke-hemmelig") and not ind.testtilstand:
        raise SystemExit("Sæt SECRET_KEY i .env, før appen kører uden testtilstand.")
    ind.data_dir.mkdir(parents=True, exist_ok=True)
    (ind.data_dir / "app.pid").write_text(str(os.getpid()))  # så Udgiv.bat kan stoppe netop denne app
    if ind.er_test:
        log.warning("TESTMILJØ på port %s: intet sendes til kunder, og robotten arbejder ikke i DDD.", ind.port)
    uvicorn.run(lav_app(ind), host="127.0.0.1", port=ind.port, proxy_headers=True, forwarded_allow_ips="127.0.0.1")


if __name__ == "__main__":
    main()
