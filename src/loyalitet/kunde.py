"""Loyalitet: offentlige sider for kunderne.

/k/tilmeld        tilmelding via QR-kode i butikken (bekræftes med sms-kode)
/k/login          kunden finder sin side igen med en sms-kode
/k/<token>        kundens egen side: klip, gavekort, samtykke, slet
/k/<token>/afmeld afmeld sms (link i hver sms)
/g/<token>        gavekortet (side og PDF)
Linkene indeholder lange tilfældige tokens, så de ikke kan gættes.
"""
import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from markupsafe import Markup

from ..db import nu_iso
from ..web import besked, tjek_csrf, vis
from .gavekort_pdf import lav_pdf
from .kundeaften import MAX_ANTAL, dansk_dato_tid
from .klub import KLIP_TIL_GAVEKORT, SAMTYKKE_TYPER, KlubFejl, navne, navne_fra_form, normaliser_mobil, vis_mobil

log = logging.getLogger(__name__)
router = APIRouter(dependencies=[Depends(tjek_csrf)])


def klub(request: Request):
    return request.app.state.klub


def medlem_via_token(request: Request, token: str):
    m = klub(request).hent_via_token(token)
    if not m:
        raise HTTPException(404, "Siden findes ikke. Måske er du slettet fra kundeklubben.")
    return m


def valgte_samtykker(form) -> dict[str, bool]:
    return {t: form.get(t) == "ja" for t in SAMTYKKE_TYPER}


@router.get("/k/privatliv")
def privatliv(request: Request):
    return vis(request, "kunde/privatliv.html", svar_til=request.app.state.ind.mail_svar_til,
               maaneder=request.app.state.ind.slet_inaktive_efter_maaneder)


def data_navne(data: dict) -> dict:
    return {k: data.get(k) for k in ("navn", "fornavn", "efternavn") if k in data}


# ---------------------------------------------------------------- tilmelding
@router.get("/k/tilmeld")
def tilmeld_side(request: Request):
    return vis(request, "kunde/tilmeld.html", typer=SAMTYKKE_TYPER, f={})


@router.post("/k/tilmeld")
async def tilmeld(request: Request):
    f = await request.form()
    k = klub(request)
    data = {**navne_fra_form(f), "mobil": str(f.get("mobil", "")),
            "email": str(f.get("email", "")).strip(), "samtykker": valgte_samtykker(f),
            "kanal": "mail" if f.get("kode_via") == "mail" and k.afsender.mail_klar else "sms"}
    try:
        data["navn"] = navne(**data_navne(data))[0]  # tjekker for- og efternavn og samler det fulde navn
        if not data["samtykker"]["medlem"]:
            raise KlubFejl("Sæt flueben ved medlemskab for at melde dig ind.")
        data["mobil"] = normaliser_mobil(data["mobil"])
        if data["kanal"] == "mail":
            if not data["email"]:
                raise KlubFejl("Skriv din e-mail, hvis du vil have koden på mail.")
            eksisterende = k.hent_via_mobil(data["mobil"])
            # Et nummer, der allerede er medlem, kan kun bekræftes via medlemmets egen e-mail
            if eksisterende and (eksisterende["email"] or "").lower() != data["email"].lower():
                raise KlubFejl("Nummeret er allerede tilmeldt. Vælg at få koden på sms.")
        k.send_kode(data["mobil"], "tilmeld", data["email"] if data["kanal"] == "mail" else None)
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return vis(request, "kunde/tilmeld.html", typer=SAMTYKKE_TYPER, f=f)
    request.session["tilmelding"] = data
    return RedirectResponse("/k/kode?formaal=tilmeld", 303)


def _afslut_tilmelding(request: Request, mid: int, tekst: str):
    k = klub(request)
    request.session.pop("tilmelding", None)
    m = k.hent(mid)
    for g in k.status(mid).gavekort:
        k.send_gavekort(g, m)
    besked(request, tekst)
    return RedirectResponse(f"/k/{m['side_token']}", 303)


@router.get("/k/tilmeld/findes")
def findes_side(request: Request):
    data = request.session.get("tilmelding") or {}
    m = klub(request).hent_via_mobil(data.get("mobil", "")) if data.get("bekraeftet_mobil") else None
    if not m:
        return RedirectResponse("/k/tilmeld", 303)
    return vis(request, "kunde/findes.html", m=m, ny=data, mobil=vis_mobil(m["mobil"]))


@router.post("/k/tilmeld/findes")
async def findes(request: Request):
    f = await request.form()
    k = klub(request)
    data = request.session.get("tilmelding") or {}
    m = k.hent_via_mobil(data.get("mobil", "")) if data.get("bekraeftet_mobil") else None
    if not m:
        return RedirectResponse("/k/tilmeld", 303)
    if f.get("valg") == "ikke_mig":
        request.session.pop("tilmelding", None)
        besked(request, f"Nummeret er registreret på en anden. Kontakt butikken på {request.app.state.ind.mail_svar_til}, så hjælper vi.", "fejl")
        return RedirectResponse("/k/tilmeld", 303)
    if f.get("accepter") != "ja":
        besked(request, "Sæt flueben for at godkende vilkårene.", "fejl")
        return RedirectResponse("/k/tilmeld/findes", 303)
    try:
        if f.get("valg") == "opdater":
            k.opdater_kontakt(m["id"], email=data["email"] or m["email"], bruger="kunde (ny tilmelding)", **data_navne(data))
        k.aktiver(m["id"], data["samtykker"], "tilmelding igen, kunden bekræftede sin profil")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse("/k/tilmeld/findes", 303)
    tekst = ("Tak. Du har godkendt vilkårene, og dit medlemskab er aktivt." if m["status"] == "afventer"
             else "Tak. Din profil er opdateret, og dine klip er de samme som før.")
    return _afslut_tilmelding(request, m["id"], tekst)


@router.get("/k/login")
def login_side(request: Request):
    return vis(request, "kunde/login.html")


@router.post("/k/login")
async def login(request: Request):
    f = await request.form()
    k = klub(request)
    try:
        indtastet = str(f.get("mobil", "")).strip()
        if "@" in indtastet:
            m = k.hent_via_email(indtastet)
            mobil = m["mobil"] if m else "ukendt"
            if m:
                k.send_kode(mobil, "login", m["email"])
            # Indtil mail er sat op, kommer koden på sms
            request.session["login_via"] = indtastet if k.afsender.mail_klar or not m else vis_mobil(mobil)
        else:
            mobil = normaliser_mobil(indtastet)
            if k.hent_via_mobil(mobil):
                k.send_kode(mobil, "login")
            request.session["login_via"] = vis_mobil(mobil)
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse("/k/login", 303)
    # Samme svar, uanset om nummeret findes, så ingen kan se hvem der er medlem
    request.session["login_mobil"] = mobil
    return RedirectResponse("/k/kode?formaal=login", 303)


@router.post("/k/login/kodeord")
async def login_kodeord(request: Request):
    f = await request.form()
    try:
        m = klub(request).log_ind_kodeord(str(f.get("login", "")), str(f.get("kodeord", "")))
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse("/k/login", 303)
    if not m:
        besked(request, "Forkert mobilnummer/e-mail eller kodeord. Har du ikke lavet et kodeord endnu, så få en kode herunder.", "fejl")
        return RedirectResponse("/k/login", 303)
    return RedirectResponse(f"/k/{m['side_token']}", 303)


@router.get("/k/kode")
def kode_side(request: Request, formaal: str = "tilmeld"):
    if formaal == "tilmeld":
        t = request.session.get("tilmelding") or {}
        if not t:
            return RedirectResponse("/k/tilmeld", 303)
        modtager = f"din e-mail {t['email']}" if t.get("kanal") == "mail" else f"{vis_mobil(t['mobil'])} på sms"
    else:
        if not request.session.get("login_mobil"):
            return RedirectResponse("/k/login", 303)
        modtager = request.session.get("login_via", "")
    return vis(request, "kunde/kode.html", formaal=formaal, mobil=modtager, via_mail="@" in modtager)


@router.post("/k/kode")
async def kode(request: Request):
    f = await request.form()
    k = klub(request)
    formaal = str(f.get("formaal", ""))
    if formaal == "tilmeld":
        data = request.session.get("tilmelding")
        if not data or not k.tjek_kode(data["mobil"], str(f.get("kode", "")), "tilmeld"):
            besked(request, "Koden er forkert eller udløbet.", "fejl")
            return RedirectResponse("/k/kode?formaal=tilmeld", 303)
        # Først når koden er bekræftet, ved vi at det er kundens eget nummer. Derfor fortæller vi
        # først her, at nummeret allerede er medlem, og så opdateres profilen i stedet for en dublet.
        m = k.hent_via_mobil(data["mobil"])
        if m:
            # Nummeret findes: spørg "Er det dig?" og lad kunden vælge at opdatere eller beholde
            data["bekraeftet_mobil"] = True
            request.session["tilmelding"] = data
            return RedirectResponse("/k/tilmeld/findes", 303)
        try:
            mid = k.opret_medlem(mobil=data["mobil"], email=data["email"], status="afventer", oprettet_af="kunde: QR-tilmelding",
                                 **data_navne(data))
            k.aktiver(mid, data["samtykker"], f"tilmelding (QR) med {'mail' if data.get('kanal') == 'mail' else 'sms'}-kode")
        except KlubFejl as e:
            besked(request, str(e), "fejl")
            return RedirectResponse("/k/tilmeld", 303)
        return _afslut_tilmelding(request, mid, "Velkommen i Liv & Stiils kundeklub!")
    mobil = request.session.get("login_mobil")
    if not mobil or not k.tjek_kode(mobil, str(f.get("kode", "")), "login"):
        besked(request, "Koden er forkert eller udløbet.", "fejl")
        return RedirectResponse("/k/kode?formaal=login", 303)
    request.session.pop("login_mobil", None)
    m = k.hent_via_mobil(mobil)
    if not m:
        return RedirectResponse("/k/tilmeld", 303)
    return RedirectResponse(f"/k/{m['side_token']}", 303)


# ---------------------------------------------------------------- glemt kodeord (kun på e-mail)
@router.get("/k/glemt")
def glemt_side(request: Request):
    return vis(request, "kunde/glemt.html", sendt=False)


@router.post("/k/glemt")
async def glemt(request: Request):
    f = await request.form()
    klub(request).send_nulstil(str(f.get("login", "")), str(f.get("kanal", "")) or None)
    return vis(request, "kunde/glemt.html", sendt=True)


@router.get("/k/nulstil/{noegle}")
def nulstil_side(request: Request, noegle: str):
    return vis(request, "kunde/nulstil.html", gyldig=bool(klub(request).nulstil_medlem(noegle)), noegle=noegle)


@router.post("/k/nulstil/{noegle}")
async def nulstil(request: Request, noegle: str):
    f = await request.form()
    try:
        if str(f.get("kodeord", "")) != str(f.get("kodeord2", "")):
            raise KlubFejl("De to kodeord er ikke ens.")
        m = klub(request).nulstil_kodeord(noegle, str(f.get("kodeord", "")))
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(f"/k/nulstil/{noegle}", 303)
    besked(request, "Dit nye kodeord er gemt. Næste gang logger du ind med det.")
    return RedirectResponse(f"/k/{m['side_token']}", 303)


# ---------------------------------------------------------------- kundens side
@router.get("/k/{token}")
def min_side(request: Request, token: str):
    m = medlem_via_token(request, token)
    k = klub(request)
    if m["status"] == "afventer":
        return RedirectResponse(f"/k/{token}/bekraeft", 303)
    ka = request.app.state.kundeaftener
    mine = ka.for_mobil(m["mobil"])
    mine_ids = {t["aften_id"] for t in mine}
    aabne_aftener = [a for a in ka.kommende() if a["id"] not in mine_ids]
    return vis(request, "kunde/min_side.html", m=m, status=k.status(m["id"]), samtykker=k.samtykker(m["id"]),
               typer=SAMTYKKE_TYPER, klip_til_gavekort=KLIP_TIL_GAVEKORT, mobil=vis_mobil(m["mobil"]),
               gavekort=k.gavekort_for(m["id"]), apple_klar=request.app.state.wallet.ops.apple_klar,
               google_klar=request.app.state.wallet.ops.google_klar, mine_aftener=mine,
               i_apple_wallet=request.app.state.wallet.i_apple_wallet(m["id"]),
               aabne_aftener=aabne_aftener, max_antal=MAX_ANTAL, dato=dansk_dato_tid, koeb=k.koebsliste(m["id"])[:20],
               sociale_feed=sociale_feed(request))


@router.post("/k/{token}/kundeaften/tilmeld/{aid}")
async def kundeaften_tilmeld(request: Request, token: str, aid: int):
    """Tilmelding direkte fra Min side: navn, mobil og e-mail kendes allerede."""
    m = _aktivt_medlem(request, token)
    f = await request.form()
    ka = request.app.state.kundeaftener
    try:
        if aid not in {a["id"] for a in ka.kommende()}:
            raise KlubFejl("Kundeaftenen er ikke åben for tilmelding længere.")
        ka.tilmeld(m["navn"], m["mobil"], m["email"] or "", int(f.get("antal", 1) or 1), [aid])
        besked(request, "Du er tilmeldt. Du har fået en bekræftelse.")
    except (KlubFejl, ValueError) as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/k/{token}#kundeaftener", 303)


@router.post("/k/{token}/hjemmeskaerm")
def hjemmeskaerm(request: Request, token: str):
    """Siden er åbnet fra genvejen på hjemmeskærmen: boksen "Læg på hjemmeskærmen" flyttes ned i bunden."""
    m = medlem_via_token(request, token)
    with klub(request).db.forbindelse() as c:
        c.execute("UPDATE medlemmer SET hjemmeskaerm=? WHERE id=? AND hjemmeskaerm IS NULL", (nu_iso(), m["id"]))
    return Response(status_code=204)


@router.get("/k/{token}/manifest.webmanifest")
def kunde_manifest(request: Request, token: str):
    """Genvejen på kundens hjemmeskærm åbner kundens egen side direkte."""
    if not klub(request).hent_via_token(token):
        raise HTTPException(404)
    from ..liv_og_stiil.appikon import manifest
    return manifest("Liv & Stiil Loyalty", f"/k/{token}", f"/k/{token}", request.app.state.appikon.version())


def sociale_feed(request: Request):
    """Pladsen nederst på Min side til de seneste Instagram- og Facebook-opslag.
    Sociale medier leverer src/sociale_medier.feed_blok(app) -> færdig HTML (kun læsning, cache, ingen kundedata).
    Findes den ikke endnu, eller fejler den, vises sektionen bare ikke."""
    try:
        from ..sociale_medier import feed_blok
    except ImportError:
        return None
    try:
        html = feed_blok(request.app)
    except Exception:  # feedet må aldrig vælte kundens side
        log.exception("Sociale medier-feedet fejlede på Min side")
        return None
    return Markup(html) if html else None


def _aktivt_medlem(request: Request, token: str):
    m = medlem_via_token(request, token)
    if m["status"] != "aktiv":
        raise HTTPException(303, headers={"Location": f"/k/{token}/bekraeft"})
    return m


@router.post("/k/{token}/profil")
async def profil(request: Request, token: str):
    m = _aktivt_medlem(request, token)
    f = await request.form()
    try:
        klub(request).opdater_kontakt(m["id"], email=str(f.get("email", "")), bruger="kunde", adresse=str(f.get("adresse", "")),
                                      postnr=str(f.get("postnr", "")), bynavn=str(f.get("bynavn", "")), **navne_fra_form(f))
        besked(request, "Dine oplysninger er gemt.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/k/{token}#oplysninger", 303)


@router.post("/k/{token}/mobil")
async def ny_mobil(request: Request, token: str):
    m = _aktivt_medlem(request, token)
    f = await request.form()
    k = klub(request)
    try:
        mobil = normaliser_mobil(str(f.get("mobil", "")))
        if mobil == m["mobil"]:
            raise KlubFejl("Det er det nummer, du allerede har.")
        findes = k.hent_via_mobil(mobil)
        if findes:
            raise KlubFejl("Nummeret bruges allerede af et andet medlem. Kontakt butikken, så hjælper vi.")
        k.send_kode(mobil, "skift_mobil")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(f"/k/{token}#oplysninger", 303)
    request.session["ny_mobil"] = {"token": token, "mobil": mobil}
    return RedirectResponse(f"/k/{token}/mobil", 303)


@router.get("/k/{token}/mobil")
def ny_mobil_kode_side(request: Request, token: str):
    m = _aktivt_medlem(request, token)
    data = request.session.get("ny_mobil") or {}
    if data.get("token") != token:
        return RedirectResponse(f"/k/{token}", 303)
    return vis(request, "kunde/ny_mobil.html", m=m, mobil=vis_mobil(data["mobil"]))


@router.post("/k/{token}/mobil/kode")
async def ny_mobil_kode(request: Request, token: str):
    m = _aktivt_medlem(request, token)
    f = await request.form()
    data = request.session.get("ny_mobil") or {}
    k = klub(request)
    if data.get("token") != token or not k.tjek_kode(data["mobil"], str(f.get("kode", "")), "skift_mobil"):
        besked(request, "Koden er forkert eller udløbet.", "fejl")
        return RedirectResponse(f"/k/{token}/mobil", 303)
    try:
        k.skift_mobil(m["id"], data["mobil"])
        besked(request, f"Dit mobilnummer er nu {vis_mobil(data['mobil'])}.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    request.session.pop("ny_mobil", None)
    return RedirectResponse(f"/k/{token}#oplysninger", 303)


@router.post("/k/{token}/kodeord")
async def kodeord(request: Request, token: str):
    m = _aktivt_medlem(request, token)
    f = await request.form()
    k = klub(request)
    try:
        if f.get("fjern") == "ja":
            k.fjern_kodeord(m["id"])
            besked(request, "Kodeordet er fjernet. Du logger nu ind med en kode.")
        else:
            if str(f.get("kodeord", "")) != str(f.get("kodeord2", "")):
                raise KlubFejl("De to kodeord er ikke ens.")
            k.saet_kodeord(m["id"], str(f.get("kodeord", "")))
            besked(request, "Dit kodeord er gemt. Næste gang kan du logge ind med mobilnummer eller e-mail og kodeord.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/k/{token}#kodeord", 303)


@router.post("/k/{token}/kundeaften/{tid}/afmeld")
def afmeld_aften(request: Request, token: str, tid: int):
    m = _aktivt_medlem(request, token)
    request.app.state.kundeaftener.afmeld_for_mobil(m["mobil"], tid)
    besked(request, "Du er afmeldt kundeaftenen.")
    return RedirectResponse(f"/k/{token}#kundeaftener", 303)


@router.post("/k/{token}/samtykke")
async def samtykke(request: Request, token: str):
    m = medlem_via_token(request, token)
    f = await request.form()
    k = klub(request)
    nu = k.samtykker(m["id"])
    for typ, givet in valgte_samtykker(f).items():
        if typ != "medlem" and givet != nu[typ]:
            k.saet_samtykke(m["id"], typ, givet, "kundens egen side")
    besked(request, "Dine valg er gemt.")
    return RedirectResponse(f"/k/{token}#samtykker", 303)


@router.get("/k/{token}/bekraeft")
def bekraeft_side(request: Request, token: str):
    m = medlem_via_token(request, token)
    return vis(request, "kunde/bekraeft.html", m=m, typer=SAMTYKKE_TYPER)


@router.post("/k/{token}/bekraeft")
async def bekraeft(request: Request, token: str):
    m = medlem_via_token(request, token)
    f = await request.form()
    k = klub(request)
    try:
        k.aktiver(m["id"], valgte_samtykker(f), "bekræftelseslink i sms")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
        return RedirectResponse(f"/k/{token}/bekraeft", 303)
    m = k.hent(m["id"])
    for g in k.status(m["id"]).gavekort:
        k.send_gavekort(g, m)
    besked(request, "Tak! Du er nu medlem af Liv & Stiils kundeklub.")
    return RedirectResponse(f"/k/{token}", 303)


@router.get("/k/{token}/afmeld")
def afmeld_side(request: Request, token: str):
    return vis(request, "kunde/afmeld.html", m=medlem_via_token(request, token))


@router.post("/k/{token}/afmeld")
def afmeld(request: Request, token: str):
    m = medlem_via_token(request, token)
    k = klub(request)
    for typ in ("sms_status", "sms_nyheder"):
        k.saet_samtykke(m["id"], typ, False, "afmeldingslink i sms")
    besked(request, "Du får ikke flere sms'er fra os. Dine klip og gavekort kan du altid se her.")
    return RedirectResponse(f"/k/{token}", 303)


@router.get("/k/{token}/oplysninger")
def mine_oplysninger(request: Request, token: str):
    m = medlem_via_token(request, token)
    return vis(request, "kunde/oplysninger.html", m=m, d=klub(request).oplysninger(m["id"]), typer=SAMTYKKE_TYPER,
               mobil=vis_mobil(m["mobil"]))


@router.get("/k/{token}/data")
def mine_data(request: Request, token: str):
    m = medlem_via_token(request, token)
    return Response(klub(request).eksport(m["id"]), media_type="application/json",
                    headers={"Content-Disposition": "attachment; filename=mine-oplysninger-liv-og-stiil.json"})


@router.post("/k/{token}/slet")
async def slet(request: Request, token: str):
    m = medlem_via_token(request, token)
    f = await request.form()
    if f.get("bekraeft") != "ja":
        besked(request, "Sæt flueben for at bekræfte, at du vil slettes.", "fejl")
        return RedirectResponse(f"/k/{token}", 303)
    klub(request).slet_medlem(m["id"], "kunden selv")
    return vis(request, "kunde/slettet.html")


# ---------------------------------------------------------------- gavekort
def gavekort(request: Request, token: str):
    g = klub(request).gavekort_via_token(token)
    if not g:
        raise HTTPException(404, "Gavekortet findes ikke.")
    return g


@router.get("/g/{token}.pdf")
def gavekort_pdf(request: Request, token: str):
    g = gavekort(request, token)
    return Response(lav_pdf(g), media_type="application/pdf",
                    headers={"Content-Disposition": f"inline; filename=gavekort-{g['kode']}.pdf"})


@router.get("/g/{token}")
def gavekort_side(request: Request, token: str):
    from ..db import nu_iso
    g = gavekort(request, token)
    return vis(request, "kunde/gavekort.html", g=g, udloebet=g["udloeber"] <= nu_iso())
