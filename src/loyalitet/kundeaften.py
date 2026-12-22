"""Loyalitet > Kundeaftener.

Personalet opretter kundeaftener med dato. Kunderne tilmelder sig selv via et link
eller en QR-kode (fx delt på Facebook og Instagram) og vælger, hvilke aftener de vil med til.
Tilmeldinger slettes automatisk 30 dage efter aftenen (GDPR), medmindre kunden også
melder sig ind i kundeklubben (det sker med klubbens egen bekræftelse).
"""
import csv
import io
import re
import secrets
from datetime import datetime, timedelta

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import RedirectResponse, Response
from PIL import Image, ImageDraw

from ..db import DK, iso, nu, nu_iso
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from . import brand
from .klub import Klub, KlubFejl, fornavn, normaliser_mobil, vis_mobil

SKEMA = """
CREATE TABLE IF NOT EXISTS kundeaftener (
    id INTEGER PRIMARY KEY,
    titel TEXT NOT NULL,
    beskrivelse TEXT,
    start TEXT NOT NULL,
    max_pladser INTEGER,
    aktiv INTEGER NOT NULL DEFAULT 1,
    oprettet TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS aftentilmeldinger (
    id INTEGER PRIMARY KEY,
    aften_id INTEGER NOT NULL REFERENCES kundeaftener(id) ON DELETE CASCADE,
    gruppe_token TEXT NOT NULL,
    navn TEXT NOT NULL,
    mobil TEXT NOT NULL,
    email TEXT,
    antal INTEGER NOT NULL DEFAULT 1,
    oprettet TEXT NOT NULL,
    afmeldt TEXT
);
CREATE INDEX IF NOT EXISTS ix_aftentilm_gruppe ON aftentilmeldinger(gruppe_token);
"""

MAX_ANTAL = 4
MAALGRUPPER = {"alle": "Alle kunder", "medlemmer": "Kun medlemmer af kundeklubben"}
VISNINGER = {"aktuelle": "Aktuelle", "tidligere": "Tidligere", "alle": "Alle"}


def dansk_dato_tid(v: str) -> str:
    t = datetime.fromisoformat(v).astimezone(DK)
    dage = ["mandag", "tirsdag", "onsdag", "torsdag", "fredag", "lørdag", "søndag"]
    md = ["januar", "februar", "marts", "april", "maj", "juni", "juli", "august", "september", "oktober", "november", "december"]
    return f"{dage[t.weekday()]} d. {t.day}. {md[t.month - 1]} kl. {t:%H.%M}"


class Kundeaftener:
    def __init__(self, klub: Klub):
        self.klub = klub
        self.db = klub.db
        with self.db.forbindelse() as c:
            c.executescript(SKEMA)
            kolonner = [r[1] for r in c.execute("PRAGMA table_info(kundeaftener)")]
            if "maalgruppe" not in kolonner:
                c.execute("ALTER TABLE kundeaftener ADD COLUMN maalgruppe TEXT NOT NULL DEFAULT 'alle'")
            if "link_token" not in kolonner:
                c.execute("ALTER TABLE kundeaftener ADD COLUMN link_token TEXT")
            for r in c.execute("SELECT id FROM kundeaftener WHERE link_token IS NULL").fetchall():
                c.execute("UPDATE kundeaftener SET link_token=? WHERE id=?", (secrets.token_urlsafe(9), r[0]))

    # ---------------- aftener
    @staticmethod
    def _felter(titel: str, start_lokal: str, beskrivelse: str, max_pladser: str, maalgruppe: str = "alle"):
        titel = (titel or "").strip()
        if len(titel) < 3:
            raise KlubFejl("Skriv en titel.")
        try:
            start = datetime.fromisoformat(start_lokal).replace(tzinfo=DK)
        except ValueError:
            raise KlubFejl("Vælg dato og klokkeslæt.") from None
        maks = int(max_pladser) if str(max_pladser or "").strip().isdigit() else None
        if maalgruppe not in MAALGRUPPER:
            maalgruppe = "alle"
        return titel, (beskrivelse or "").strip() or None, iso(start), maks, maalgruppe

    def opret(self, titel: str, start_lokal: str, beskrivelse: str, max_pladser: str, maalgruppe: str = "alle") -> int:
        felter = self._felter(titel, start_lokal, beskrivelse, max_pladser, maalgruppe)
        with self.db.forbindelse() as c:
            return c.execute("INSERT INTO kundeaftener (titel, beskrivelse, start, max_pladser, maalgruppe, link_token, oprettet) "
                             "VALUES (?,?,?,?,?,?,?)", (*felter, secrets.token_urlsafe(9), nu_iso())).lastrowid

    def ret(self, aid: int, titel: str, start_lokal: str, beskrivelse: str, max_pladser: str, maalgruppe: str = "alle") -> None:
        felter = self._felter(titel, start_lokal, beskrivelse, max_pladser, maalgruppe)
        with self.db.forbindelse() as c:
            c.execute("UPDATE kundeaftener SET titel=?, beskrivelse=?, start=?, max_pladser=?, maalgruppe=? WHERE id=?",
                      (*felter, aid))

    def hent_via_link(self, link: str):
        with self.db.forbindelse() as c:
            r = self._med_antal(c, "WHERE a.link_token=?", (link,))
            return r[0] if r else None

    def slet(self, aid: int, giv_besked: bool) -> int:
        """Sletter aftenen og dens tilmeldinger. Med giv_besked får de tilmeldte at vide, at den er aflyst."""
        a = self.hent(aid)
        if not a:
            return 0
        tilmeldte = [t for t in self.deltagere(aid) if not t["afmeldt"]]
        with self.db.forbindelse() as c:
            c.execute("DELETE FROM kundeaftener WHERE id=?", (aid,))
        if giv_besked and a["start"] > nu_iso():
            for t in tilmeldte:
                tekst = (f"Hej {fornavn(t['navn'])}. Vi må desværre aflyse {a['titel']} {dansk_dato_tid(a['start'])} "
                         f"hos Liv & Stiil. Vi håber at se dig en anden gang. Spørgsmål: {self.klub.ind.mail_svar_til}")
                if t["email"] and self.klub.afsender.mail_klar:
                    self.klub.afsender.mail(t["email"], f"Aflyst: {a['titel']} hos Liv & Stiil", f"<p>{tekst}</p>")
                else:
                    self.klub.afsender.sms(t["mobil"], tekst)
        return len(tilmeldte)

    def saet_aktiv(self, aid: int, aktiv: bool) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE kundeaftener SET aktiv=? WHERE id=?", (1 if aktiv else 0, aid))

    def _med_antal(self, c, where: str, args=()):
        return c.execute(
            "SELECT a.*, COALESCE((SELECT SUM(antal) FROM aftentilmeldinger t WHERE t.aften_id=a.id AND t.afmeldt IS NULL),0) AS tilmeldte "
            f"FROM kundeaftener a {where} ORDER BY a.start", args).fetchall()

    def kommende(self, kun_aktive: bool = True, kun_for_alle: bool = False):
        """kun_for_alle: den fælles tilmeldingsside viser ikke aftener, der kun er for medlemmer."""
        with self.db.forbindelse() as c:
            return self._med_antal(c, "WHERE a.start > ?" + (" AND a.aktiv=1" if kun_aktive else "")
                                   + (" AND a.maalgruppe='alle'" if kun_for_alle else ""), (nu_iso(),))

    def alle(self, vis: str = "aktuelle"):
        """aktuelle: fra i dag og frem (dagens aften bliver stående til i morgen). tidligere: nyeste først. alle: begge."""
        graense = iso(nu().astimezone(DK).replace(hour=0, minute=0, second=0, microsecond=0))
        with self.db.forbindelse() as c:
            if vis == "tidligere":
                return list(reversed(self._med_antal(c, "WHERE a.start < ?", (graense,))))
            if vis == "alle":
                return self._med_antal(c, "")
            return self._med_antal(c, "WHERE a.start >= ?", (graense,))

    def hent(self, aid: int):
        with self.db.forbindelse() as c:
            r = self._med_antal(c, "WHERE a.id=?", (aid,))
            return r[0] if r else None

    def deltagere(self, aid: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT t.*, EXISTS(SELECT 1 FROM medlemmer m WHERE m.mobil=t.mobil AND m.status='aktiv') AS medlem "
                             "FROM aftentilmeldinger t WHERE aften_id=? ORDER BY afmeldt IS NOT NULL, navn", (aid,)).fetchall()

    # ---------------- tilmelding
    def tilmeld(self, navn: str, mobil: str, email: str, antal: int, aften_ids: list[int]) -> str:
        navn = (navn or "").strip()
        if len(navn) < 2:
            raise KlubFejl("Skriv dit navn.")
        mobil = normaliser_mobil(mobil)
        email = (email or "").strip().lower() or None
        if email and not re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email):
            raise KlubFejl("E-mailadressen ser forkert ud.")
        if not 1 <= antal <= MAX_ANTAL:
            raise KlubFejl(f"I kan være 1 til {MAX_ANTAL} personer.")
        if not aften_ids:
            raise KlubFejl("Vælg mindst én kundeaften.")
        token = secrets.token_urlsafe(24)
        with self.db.transaktion() as c:
            for aid in aften_ids:
                a = self._med_antal(c, "WHERE a.id=? AND a.aktiv=1 AND a.start > ?", (aid, nu_iso()))
                if not a:
                    raise KlubFejl("En af aftenerne findes ikke længere.")
                a = a[0]
                if a["maalgruppe"] == "medlemmer" and not c.execute(
                        "SELECT 1 FROM medlemmer WHERE mobil=? AND status='aktiv'", (mobil,)).fetchone():
                    raise KlubFejl(f"{a['titel']} er kun for medlemmer af kundeklubben, og vi kan ikke finde dit mobilnummer "
                                   "i klubben. Meld dig ind først, eller skriv dit nummer, som du er tilmeldt med.")
                if c.execute("SELECT 1 FROM aftentilmeldinger WHERE aften_id=? AND mobil=? AND afmeldt IS NULL", (aid, mobil)).fetchone():
                    raise KlubFejl(f"Du er allerede tilmeldt {a['titel']}.")
                if a["max_pladser"] and a["tilmeldte"] + antal > a["max_pladser"]:
                    raise KlubFejl(f"Der er desværre ikke plads til {antal} mere til {a['titel']}.")
                c.execute("INSERT INTO aftentilmeldinger (aften_id, gruppe_token, navn, mobil, email, antal, oprettet) VALUES (?,?,?,?,?,?,?)",
                          (aid, token, navn, mobil, email, antal, nu_iso()))
        self._send_bekraeftelse(token)
        return token

    def gruppe(self, token: str):
        with self.db.forbindelse() as c:
            return c.execute("SELECT t.*, a.titel, a.start, a.beskrivelse FROM aftentilmeldinger t JOIN kundeaftener a ON a.id=t.aften_id "
                             "WHERE t.gruppe_token=? ORDER BY a.start", (token,)).fetchall()

    def for_mobil(self, mobil: str):
        """Kundens egne kommende tilmeldinger (til kundens side)."""
        with self.db.forbindelse() as c:
            return c.execute("SELECT t.*, a.titel, a.start FROM aftentilmeldinger t JOIN kundeaftener a ON a.id=t.aften_id "
                             "WHERE t.mobil=? AND t.afmeldt IS NULL AND a.start > ? ORDER BY a.start", (mobil, nu_iso())).fetchall()

    def afmeld_for_mobil(self, mobil: str, tilm_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE aftentilmeldinger SET afmeldt=? WHERE id=? AND mobil=? AND afmeldt IS NULL", (nu_iso(), tilm_id, mobil))

    def afmeld(self, token: str, tilm_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE aftentilmeldinger SET afmeldt=? WHERE id=? AND gruppe_token=? AND afmeldt IS NULL", (nu_iso(), tilm_id, token))

    def _send_bekraeftelse(self, token: str) -> None:
        rk = self.gruppe(token)
        t = rk[0]
        link = self.klub._link(f"/k/kundeaften/{token}")
        liste = ", ".join(f"{r['titel']} {dansk_dato_tid(r['start'])}" for r in rk)
        if t["email"] and self.klub.afsender.mail_klar:
            punkter = "".join(f"<li><b>{r['titel']}</b>, {dansk_dato_tid(r['start'])}</li>" for r in rk)
            self.klub.afsender.mail(t["email"], "Du er tilmeldt kundeaften hos Liv & Stiil", (
                f"<p>Hej {fornavn(t['navn'])}</p><p>Tak for din tilmelding ({t['antal']} pers.). Vi glæder os til at se dig:</p>"
                f"<ul>{punkter}</ul><p><a href='{link}'>Se eller afmeld din tilmelding</a></p><p>Kærlig hilsen<br>Liv &amp; Stiil</p>"))
        else:
            self.klub.afsender.sms(t["mobil"], (
                f"Hej {fornavn(t['navn'])}. Du er tilmeldt kundeaften hos Liv & Stiil: {liste}. "
                f"Se eller afmeld: {link}"))

    def ryd_op(self) -> int:
        """Tilmeldinger slettes 30 dage efter aftenen."""
        with self.db.forbindelse() as c:
            return c.execute("DELETE FROM aftentilmeldinger WHERE aften_id IN (SELECT id FROM kundeaftener WHERE start < ?)",
                             (iso(nu() - timedelta(days=30)),)).rowcount


def qr_png(url: str, box: int = 14) -> bytes:
    q = qrcode.QRCode(box_size=box, border=2)
    q.add_data(url)
    q.make(fit=True)
    img = q.make_image(fill_color="#1E1D1C", back_color="#FFFFFF").get_image()
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def delebillede(url: str, aftener, kun_medlemmer: bool = False) -> bytes:
    """Kvadratisk billede (1080x1080) til Instagram og Facebook i brandguidens design."""
    r = brand.RGB
    img = Image.new("RGB", (1080, 1080), r["offwhite"])
    d = ImageDraw.Draw(img)
    d.rectangle((40, 40, 1040, 1040), outline=r["greige"], width=2)
    logo = Image.open(brand.LOGO_SORT).convert("RGBA")
    logo.thumbnail((460, 200))
    img.paste(logo, ((1080 - logo.width) // 2, 95), logo)
    y = 120 + logo.height

    def caps(tekst, y, str_, farve):
        f = brand.pil_font("Jost-Regular.ttf", str_)
        tekst = " ".join(tekst.upper())
        d.text((540, y), tekst, fill=farve, font=f, anchor="mt")

    caps("Kundeaften for klubbens medlemmer" if kun_medlemmer else "Kundeaften", y, 22, r["daempet"])
    d.text((540, y + 45), "Kom og vær med", fill=r["sort"], font=brand.pil_font("CormorantGaramond-Medium.ttf", 76), anchor="mt")
    y += 140
    for a in list(aftener)[:3]:
        d.text((540, y), a["titel"], fill=r["sort"], font=brand.pil_font("CormorantGaramond-Medium.ttf", 40), anchor="mt")
        d.text((540, y + 46), dansk_dato_tid(a["start"]), fill=r["daempet"], font=brand.pil_font("Jost-Light.ttf", 28), anchor="mt")
        y += 86
    d.rectangle((540 - 170, 1080 - 400, 540 + 170, 1080 - 60), fill=r["sandbeige"])
    q = Image.open(io.BytesIO(qr_png(url, 10))).convert("RGB").resize((250, 250))
    img.paste(q, (540 - 125, 1080 - 380))
    caps("Scan og tilmeld dig", 1080 - 115, 20, r["sort"])
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ======================================================================== ruter
offentlig = APIRouter(dependencies=[Depends(tjek_csrf)])
personale = APIRouter(prefix="/loyalitet/kundeaftener",
                      dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])


def ka(request: Request) -> Kundeaftener:
    return request.app.state.kundeaftener


def _side(request: Request, aftener, f, valgte, link: str | None = None):
    return vis(request, "kunde/kundeaften.html", aftener=aftener, f=f, valgte=valgte, dato=dansk_dato_tid,
               max_antal=MAX_ANTAL, handling=f"/k/kundeaften/aften/{link}" if link else "/k/kundeaften",
               kun_medlemmer=any(a["maalgruppe"] == "medlemmer" for a in aftener))


def _enkelt(request: Request, link: str):
    a = ka(request).hent_via_link(link)
    if not a:
        raise HTTPException(404, "Kundeaftenen findes ikke længere.")
    return [a] if a["aktiv"] and a["start"] > nu_iso() else []


@offentlig.get("/k/kundeaften")
def tilmeld_side(request: Request):
    return _side(request, ka(request).kommende(kun_for_alle=True), {}, [])


@offentlig.get("/k/kundeaften/aften/{link}")
def tilmeld_enkelt_side(request: Request, link: str):
    aftener = _enkelt(request, link)
    return _side(request, aftener, {}, [a["id"] for a in aftener], link)


@offentlig.post("/k/kundeaften/aften/{link}")
async def tilmeld_enkelt(request: Request, link: str):
    return await tilmeld(request, link)


@offentlig.post("/k/kundeaften")
async def tilmeld(request: Request, link: str | None = None):
    f = await request.form()
    valgte = [int(v) for v in f.getlist("aften") if str(v).isdigit()]
    aftener = _enkelt(request, link) if link else ka(request).kommende(kun_for_alle=True)
    tilladte = {a["id"] for a in aftener}
    valgte = [v for v in valgte if v in tilladte]
    try:
        if f.get("samtykke") != "ja":
            raise KlubFejl("Sæt flueben for at give lov til, at vi gemmer dine oplysninger til kundeaftenen.")
        token = ka(request).tilmeld(str(f.get("navn", "")), str(f.get("mobil", "")), str(f.get("email", "")),
                                    int(f.get("antal", 1) or 1), valgte)
    except (KlubFejl, ValueError) as e:
        besked(request, str(e), "fejl")
        return _side(request, aftener, f, valgte, link)
    if f.get("klub") == "ja":
        k = request.app.state.klub
        try:
            mid = k.opret_medlem(str(f.get("navn", "")), str(f.get("mobil", "")), str(f.get("email", "")),
                                 status="afventer", oprettet_af="kunde: kundeaften-tilmelding")
            k.send_bekraeftelse(k.hent(mid), "mail" if str(f.get("email", "")).strip() else "sms")
            besked(request, "Du har fået en besked, hvor du bekræfter dit medlemskab af kundeklubben.")
        except KlubFejl:
            pass  # allerede medlem
    besked(request, "Tak! Du er tilmeldt. Du har fået en bekræftelse.")
    return RedirectResponse(f"/k/kundeaften/{token}", 303)


@offentlig.get("/k/kundeaften/{token}")
def min_tilmelding(request: Request, token: str):
    rk = ka(request).gruppe(token)
    if not rk:
        raise HTTPException(404, "Tilmeldingen findes ikke (måske er aftenen overstået).")
    return vis(request, "kunde/kundeaften_min.html", rk=rk, token=token, dato=dansk_dato_tid)


@offentlig.post("/k/kundeaften/{token}/afmeld/{tid}")
def afmeld(request: Request, token: str, tid: int):
    ka(request).afmeld(token, tid)
    besked(request, "Du er afmeldt.")
    return RedirectResponse(f"/k/kundeaften/{token}", 303)


@personale.get("")
def oversigt(request: Request):
    url = f"{request.app.state.ind.base_url}/k/kundeaften"
    valgt = request.query_params.get("vis", "aktuelle")
    if valgt not in VISNINGER:
        valgt = "aktuelle"
    return vis(request, "loyalitet/kundeaftener.html", aftener=ka(request).alle(valgt), dato=dansk_dato_tid, url=url,
               nu=nu_iso(), maalgrupper=MAALGRUPPER, visninger=VISNINGER, valgt=valgt)


@personale.post("")
async def opret(request: Request):
    f = await request.form()
    try:
        aid = ka(request).opret(str(f.get("titel", "")), str(f.get("start", "")), str(f.get("beskrivelse", "")),
                                str(f.get("max_pladser", "")), str(f.get("maalgruppe", "alle")))
        besked(request, "Kundeaftenen er oprettet. Her er dens eget link og QR-kode." if f.get("maalgruppe") == "medlemmer"
               else "Kundeaftenen er oprettet og kan ses på tilmeldingssiden. Den har også sit eget link og QR-kode.")
        return RedirectResponse(f"/loyalitet/kundeaftener/{aid}", 303)
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet/kundeaftener#ny", 303)


@personale.get("/{aid:int}")
def aften(request: Request, aid: int):
    a = ka(request).hent(aid)
    if not a:
        raise HTTPException(404)
    start_lokal = datetime.fromisoformat(a["start"]).astimezone(DK).strftime("%Y-%m-%dT%H:%M")
    return vis(request, "loyalitet/kundeaften.html", a=a, deltagere=ka(request).deltagere(aid), dato=dansk_dato_tid,
               vis_mobil=vis_mobil, start_lokal=start_lokal, kommende=a["start"] > nu_iso(), maalgrupper=MAALGRUPPER,
               url=_aften_url(request, a))


def _aften_url(request: Request, a) -> str:
    return f"{request.app.state.ind.base_url}/k/kundeaften/aften/{a['link_token']}"


@personale.get("/{aid:int}/qr.png")
def aften_qr(request: Request, aid: int):
    a = ka(request).hent(aid)
    if not a:
        raise HTTPException(404)
    return Response(qr_png(_aften_url(request, a)), media_type="image/png")


@personale.get("/{aid:int}/billede.png")
def aften_billede(request: Request, aid: int):
    a = ka(request).hent(aid)
    if not a:
        raise HTTPException(404)
    return Response(delebillede(_aften_url(request, a), [a], a["maalgruppe"] == "medlemmer"), media_type="image/png")


@personale.post("/{aid:int}/ret")
async def ret(request: Request, aid: int):
    f = await request.form()
    try:
        ka(request).ret(aid, str(f.get("titel", "")), str(f.get("start", "")), str(f.get("beskrivelse", "")),
                        str(f.get("max_pladser", "")), str(f.get("maalgruppe", "alle")))
        besked(request, "Kundeaftenen er rettet.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse(f"/loyalitet/kundeaftener/{aid}", 303)


@personale.post("/{aid:int}/slet")
async def slet(request: Request, aid: int):
    f = await request.form()
    if f.get("bekraeft") != "ja":
        besked(request, "Sæt flueben ved 'Ja, slet aftenen' for at slette.", "fejl")
        return RedirectResponse(f"/loyalitet/kundeaftener/{aid}", 303)
    antal = ka(request).slet(aid, f.get("giv_besked") == "ja")
    tekst = "Kundeaftenen er slettet."
    if antal and f.get("giv_besked") == "ja":
        tekst += f" {antal} tilmeldte har fået besked om, at den er aflyst."
    besked(request, tekst)
    return RedirectResponse("/loyalitet/kundeaftener", 303)


@personale.post("/{aid:int}/aktiv")
async def aktiv(request: Request, aid: int):
    f = await request.form()
    ka(request).saet_aktiv(aid, f.get("aktiv") == "1")
    return RedirectResponse(f"/loyalitet/kundeaftener/{aid}", 303)


@personale.get("/{aid:int}/deltagere.csv")
def deltagere_csv(request: Request, aid: int):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Navn", "Mobil", "E-mail", "Antal", "Medlem", "Tilmeldt", "Afmeldt"])
    for t in ka(request).deltagere(aid):
        w.writerow([t["navn"], vis_mobil(t["mobil"]), t["email"] or "", t["antal"], "ja" if t["medlem"] else "nej",
                    t["oprettet"][:10], (t["afmeldt"] or "")[:10]])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=kundeaften-{aid}.csv"})


@personale.get("/del/qr.png")
def del_qr(request: Request):
    return Response(qr_png(f"{request.app.state.ind.base_url}/k/kundeaften"), media_type="image/png")


@personale.get("/del/billede.png")
def del_billede(request: Request):
    return Response(delebillede(f"{request.app.state.ind.base_url}/k/kundeaften", ka(request).kommende(kun_for_alle=True)),
                    media_type="image/png", headers={"Content-Disposition": "inline; filename=kundeaften.png"})
