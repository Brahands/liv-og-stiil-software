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
from PIL import Image, ImageDraw, ImageFont

from ..db import DK, iso, nu, nu_iso
from ..liv_og_stiil.brugere import kraev_rolle
from ..web import besked, tjek_csrf, vis
from .gavekort_pdf import LOGO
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

    # ---------------- aftener
    def opret(self, titel: str, start_lokal: str, beskrivelse: str, max_pladser: str) -> int:
        titel = (titel or "").strip()
        if len(titel) < 3:
            raise KlubFejl("Skriv en titel.")
        try:
            start = datetime.fromisoformat(start_lokal).replace(tzinfo=DK)
        except ValueError:
            raise KlubFejl("Vælg dato og klokkeslæt.") from None
        maks = int(max_pladser) if str(max_pladser or "").strip().isdigit() else None
        with self.db.forbindelse() as c:
            return c.execute("INSERT INTO kundeaftener (titel, beskrivelse, start, max_pladser, oprettet) VALUES (?,?,?,?,?)",
                             (titel, (beskrivelse or "").strip() or None, iso(start), maks, nu_iso())).lastrowid

    def saet_aktiv(self, aid: int, aktiv: bool) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE kundeaftener SET aktiv=? WHERE id=?", (1 if aktiv else 0, aid))

    def _med_antal(self, c, where: str, args=()):
        return c.execute(
            "SELECT a.*, COALESCE((SELECT SUM(antal) FROM aftentilmeldinger t WHERE t.aften_id=a.id AND t.afmeldt IS NULL),0) AS tilmeldte "
            f"FROM kundeaftener a {where} ORDER BY a.start", args).fetchall()

    def kommende(self, kun_aktive: bool = True):
        with self.db.forbindelse() as c:
            return self._med_antal(c, "WHERE a.start > ?" + (" AND a.aktiv=1" if kun_aktive else ""), (nu_iso(),))

    def alle(self):
        with self.db.forbindelse() as c:
            return self._med_antal(c, "WHERE a.start > ?", (iso(nu() - timedelta(days=60)),))

    def hent(self, aid: int):
        with self.db.forbindelse() as c:
            r = self._med_antal(c, "WHERE a.id=?", (aid,))
            return r[0] if r else None

    def deltagere(self, aid: int):
        with self.db.forbindelse() as c:
            return c.execute("SELECT * FROM aftentilmeldinger WHERE aften_id=? ORDER BY afmeldt IS NOT NULL, navn", (aid,)).fetchall()

    # ---------------- tilmelding
    def tilmeld(self, navn: str, mobil: str, email: str, antal: int, aften_ids: list[int]) -> str:
        navn = (navn or "").strip()
        if len(navn) < 2:
            raise KlubFejl("Skriv dit navn.")
        mobil = normaliser_mobil(mobil)
        email = (email or "").strip() or None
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

    def afmeld(self, token: str, tilm_id: int) -> None:
        with self.db.forbindelse() as c:
            c.execute("UPDATE aftentilmeldinger SET afmeldt=? WHERE id=? AND gruppe_token=? AND afmeldt IS NULL", (nu_iso(), tilm_id, token))

    def _send_bekraeftelse(self, token: str) -> None:
        rk = self.gruppe(token)
        t = rk[0]
        link = self.klub._link(f"/k/kundeaften/{token}")
        liste = ", ".join(f"{r['titel']} {dansk_dato_tid(r['start'])}" for r in rk)
        if t["email"]:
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
    img = qrcode.make(url, box_size=box, border=2)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _font(stoerrelse: int, fed=False):
    navne = (["georgiab.ttf", "timesbd.ttf", "DejaVuSerif-Bold.ttf"] if fed else ["georgia.ttf", "times.ttf", "DejaVuSerif.ttf"])
    for n in navne:
        try:
            return ImageFont.truetype(n, stoerrelse)
        except OSError:
            continue
    return ImageFont.load_default(stoerrelse)


def delebillede(url: str, aftener) -> bytes:
    """Kvadratisk billede (1080x1080) til Instagram og Facebook."""
    navy, sand = (18, 66, 93), (244, 239, 232)
    img = Image.new("RGB", (1080, 1080), sand)
    d = ImageDraw.Draw(img)
    d.rectangle((30, 30, 1050, 1050), outline=navy, width=4)
    logo = Image.open(LOGO).convert("RGBA")
    logo.thumbnail((520, 300))
    img.paste(logo, ((1080 - logo.width) // 2, 70), logo)
    y = 90 + logo.height
    d.text((540, y), "Kom til kundeaften", fill=navy, font=_font(70, True), anchor="mt")
    y += 100
    for a in list(aftener)[:4]:
        d.text((540, y), f"{a['titel']} · {dansk_dato_tid(a['start'])}", fill=navy, font=_font(34), anchor="mt")
        y += 50
    q = Image.open(io.BytesIO(qr_png(url, 10))).convert("RGB")
    q = q.resize((300, 300))
    img.paste(q, ((1080 - 300) // 2, 1080 - 300 - 120))
    d.text((540, 1080 - 95), "Scan og tilmeld dig · link i bio", fill=navy, font=_font(30), anchor="mt")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ======================================================================== ruter
offentlig = APIRouter(dependencies=[Depends(tjek_csrf)])
personale = APIRouter(prefix="/loyalitet/kundeaftener",
                      dependencies=[Depends(kraev_rolle("ejer", "personale")), Depends(tjek_csrf)])


def ka(request: Request) -> Kundeaftener:
    return request.app.state.kundeaftener


@offentlig.get("/k/kundeaften")
def tilmeld_side(request: Request):
    return vis(request, "kunde/kundeaften.html", aftener=ka(request).kommende(), f={}, valgte=[],
               dato=dansk_dato_tid, max_antal=MAX_ANTAL)


@offentlig.post("/k/kundeaften")
async def tilmeld(request: Request):
    f = await request.form()
    valgte = [int(v) for v in f.getlist("aften") if str(v).isdigit()]
    try:
        if f.get("samtykke") != "ja":
            raise KlubFejl("Sæt flueben for at give lov til, at vi gemmer dine oplysninger til kundeaftenen.")
        token = ka(request).tilmeld(str(f.get("navn", "")), str(f.get("mobil", "")), str(f.get("email", "")),
                                    int(f.get("antal", 1) or 1), valgte)
    except (KlubFejl, ValueError) as e:
        besked(request, str(e), "fejl")
        return vis(request, "kunde/kundeaften.html", aftener=ka(request).kommende(), f=f, valgte=valgte,
                   dato=dansk_dato_tid, max_antal=MAX_ANTAL)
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
    return vis(request, "loyalitet/kundeaftener.html", aftener=ka(request).alle(), dato=dansk_dato_tid, url=url,
               nu=nu_iso())


@personale.post("")
async def opret(request: Request):
    f = await request.form()
    try:
        ka(request).opret(str(f.get("titel", "")), str(f.get("start", "")), str(f.get("beskrivelse", "")), str(f.get("max_pladser", "")))
        besked(request, "Kundeaftenen er oprettet og kan ses på tilmeldingssiden.")
    except KlubFejl as e:
        besked(request, str(e), "fejl")
    return RedirectResponse("/loyalitet/kundeaftener", 303)


@personale.get("/{aid}")
def aften(request: Request, aid: int):
    a = ka(request).hent(aid)
    if not a:
        raise HTTPException(404)
    return vis(request, "loyalitet/kundeaften.html", a=a, deltagere=ka(request).deltagere(aid), dato=dansk_dato_tid, vis_mobil=vis_mobil)


@personale.post("/{aid}/aktiv")
async def aktiv(request: Request, aid: int):
    f = await request.form()
    ka(request).saet_aktiv(aid, f.get("aktiv") == "1")
    return RedirectResponse(f"/loyalitet/kundeaftener/{aid}", 303)


@personale.get("/{aid}/deltagere.csv")
def deltagere_csv(request: Request, aid: int):
    buf = io.StringIO()
    w = csv.writer(buf, delimiter=";")
    w.writerow(["Navn", "Mobil", "E-mail", "Antal", "Tilmeldt", "Afmeldt"])
    for t in ka(request).deltagere(aid):
        w.writerow([t["navn"], vis_mobil(t["mobil"]), t["email"] or "", t["antal"], t["oprettet"][:10], (t["afmeldt"] or "")[:10]])
    return Response("\ufeff" + buf.getvalue(), media_type="text/csv; charset=utf-8",
                    headers={"Content-Disposition": f"attachment; filename=kundeaften-{aid}.csv"})


@personale.get("/del/qr.png")
def del_qr(request: Request):
    return Response(qr_png(f"{request.app.state.ind.base_url}/k/kundeaften"), media_type="image/png")


@personale.get("/del/billede.png")
def del_billede(request: Request):
    return Response(delebillede(f"{request.app.state.ind.base_url}/k/kundeaften", ka(request).kommende()),
                    media_type="image/png", headers={"Content-Disposition": "inline; filename=kundeaften.png"})
