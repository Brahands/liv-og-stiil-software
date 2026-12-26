"""Adgang pr. punkt: profiler, tilpasning pr. bruger og at hver beskyttet side hører til et punkt."""
import json
import re
import sqlite3

import pytest
from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.liv_og_stiil import adgang

KODE = "hemmeligt-kodeord"


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    a = lav_app(hent_indstillinger())
    a.state.brugere.opret("brian", "Brian", "ejer", KODE)
    return a


def log_ind(app, brugernavn):
    c = TestClient(app)
    r = c.get("/login")
    csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
    r = c.post("/login", data={"csrf": csrf, "brugernavn": brugernavn, "kodeord": KODE, "videre": "/"})
    # sessionen nulstilles ved login, så CSRF-nøglen skifter
    return c, re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)


def profil_id(app, navn):
    return next(p["id"] for p in app.state.brugere.profiler() if p["navn"] == navn)


def _ruter(routes):
    for r in routes:
        if hasattr(r, "original_router"):
            yield from _ruter(r.original_router.routes)
        elif hasattr(r, "routes") and not hasattr(r, "dependant"):
            yield from _ruter(r.routes)
        else:
            yield r


def _roller(dependant):
    """Rollerne fra kraev_rolle(...) i rutens afhængigheder, eller None hvis siden ikke kræver login."""
    fundet, roller = False, set()
    stak = list(dependant.dependencies)
    while stak:
        d = stak.pop()
        f = d.call
        if getattr(f, "__name__", "") == "tjek" and f.__closure__:
            for celle in f.__closure__:
                if isinstance(celle.cell_contents, tuple):
                    fundet = True
                    roller.update(celle.cell_contents)
        stak.extend(d.dependencies)
    return roller if fundet else None


def test_hver_beskyttet_side_har_et_punkt(app):
    """En side, som personale kunne åbne før, skal høre til et punkt. Ellers kræver den administrator."""
    mangler = []
    for r in _ruter(app.routes):
        if not hasattr(r, "dependant"):
            continue
        roller = _roller(r.dependant)
        if not roller or "personale" not in roller:
            continue
        eksempel = re.sub(r"\{[^}]+\}", "1", r.path)
        if adgang.punkt_for(eksempel) is None:
            mangler.append(r.path)
    assert not mangler, mangler


def test_ejer_sider_har_et_punkt(app):
    """Sider, der før kun var for ejere, skal også høre til et punkt, så profilen Ejer kan bruge dem."""
    mangler = []
    for r in _ruter(app.routes):
        if not hasattr(r, "dependant"):
            continue
        roller = _roller(r.dependant)
        if roller and adgang.punkt_for(re.sub(r"\{[^}]+\}", "1", r.path)) is None:
            mangler.append(r.path)
    assert not mangler, mangler


def test_punkt_for():
    assert adgang.punkt_for("/butiksdata") == "omraade:butiksdata"
    assert adgang.punkt_for("/butiksdata/varemodtagelse/5/slet") == "butiksdata.varemodtagelse"
    assert adgang.punkt_for("/butiksdata/varemodtagelse/indbakke/opsaetning") == "butiksdata.opsaetning"
    assert adgang.punkt_for("/loyalitet") == "loyalitet.kunder"
    assert adgang.punkt_for("/loyalitet/kunde/7/slet") == "loyalitet.slet_kunde"
    assert adgang.punkt_for("/loyalitet/gavekort/3/annuller") == "loyalitet.gavekort_annuller"
    assert adgang.punkt_for("/loyalitet/wallet-beskeder") == "loyalitet.wallet_besked"
    assert adgang.punkt_for("/loyalitet/wallet/apple/certifikat") == "loyalitet.opsaetning"
    assert adgang.punkt_for("/finans/el/4/slet") == "finans.opsaetning"
    assert adgang.punkt_for("/brugere/profiler") == "liv-og-stiil.admin"
    assert adgang.punkt_for("/brugere/4") == "liv-og-stiil.brugere"
    assert adgang.punkt_for("/indstillinger/billeder") == "liv-og-stiil.admin"
    assert adgang.punkt_for("/dashboard") == "dashboard.alt"
    assert adgang.punkt_for("/webshop/klar/12/tjek") == "webshop.klar"
    assert adgang.punkt_for("/webshop/tekster/12/side") == "webshop.tekster"
    assert adgang.punkt_for("/webshop/billedsteder/3/fjern") == "webshop.billedsteder"
    assert adgang.punkt_for("/noget-helt-andet") is None


def test_butikspersonale(app):
    app.state.brugere.opret("helle", "Helle", "personale", KODE)
    c, _ = log_ind(app, "helle")
    assert c.get("/loyalitet").status_code == 200
    assert c.get("/butiksdata/varemodtagelse").status_code == 200
    r = c.get("/butiksdata")
    assert r.status_code == 200 and 'href="/butiksdata/varemodtagelse"' in r.text and "/butiksdata/salg" not in r.text
    r = c.get("/rapporter")  # kun opfyldningslisten
    assert r.status_code == 200 and 'href="/rapporter/opfyldning"' in r.text and 'href="/rapporter/leverandoer"' not in r.text
    for sti in ("/butiksdata/salg", "/rapporter/leverandoer", "/rapporter/varegruppe", "/rapporter/lev-vgr", "/loyalitet/opsaetning",
                "/loyalitet/opsaetning/udbakke", "/loyalitet/wallet-beskeder", "/brugere", "/finans/el", "/webshop",
                "/dashboard"):
        assert c.get(sti, follow_redirects=False).status_code == 403, sti
    forside = c.get("/").text
    assert "Loyalitet" in forside and "DDD Retail" in forside and "Finans" not in forside and "Webshop" not in forside
    menu = c.get("/loyalitet").text
    assert 'href="/loyalitet/opsaetning"' not in menu and 'href="/loyalitet/wallet-beskeder"' not in menu


def test_ekstra_punkt_til_en_bruger(app):
    b = app.state.brugere
    hid = b.opret("helle", "Helle", "personale", KODE)
    butik = profil_id(app, "Butikspersonale")
    b.saet_adgang(hid, str(butik), [*b.profil(butik)["punkter"], "butiksdata.salg", "loyalitet.wallet_besked"])
    gemt = b.hent(hid)
    assert json.loads(gemt["ekstra"]) == ["butiksdata.salg", "loyalitet.wallet_besked"]
    c, _ = log_ind(app, "helle")
    assert c.get("/butiksdata/salg").status_code == 200
    assert c.get("/loyalitet/wallet-beskeder").status_code == 200
    # et punkt taget fra
    b.saet_adgang(hid, str(butik), ["butiksdata.varemodtagelse"])
    assert json.loads(b.hent(hid)["fjernet"]) == ["rapporter.opfyldning", "loyalitet.kunder", "loyalitet.gavekort",
                                                   "loyalitet.kundeaftener", "loyalitet.qr"]
    assert c.get("/loyalitet").status_code == 403
    # punkter, der kun er for administratorer, kan ikke gives
    b.saet_adgang(hid, str(butik), ["liv-og-stiil.admin", "loyalitet.opsaetning"])
    assert c.get("/brugere").status_code == 403


def test_ejerprofil_kan_alt_undtagen_opsaetning(app):
    b = app.state.brugere
    aid = b.opret("anette", "Anette", "personale", KODE, profil_id(app, "Ejer"))
    brian = next(x["id"] for x in b.alle() if x["brugernavn"] == "brian")
    c, csrf = log_ind(app, "anette")
    for sti in ("/butiksdata/salg", "/butiksdata/varemodtagelse", "/loyalitet", "/loyalitet/wallet-beskeder",
                "/finans/el", "/webshop/vedligehold", "/webshop/klar", "/dashboard", "/brugere", "/liv-og-stiil"):
        assert c.get(sti).status_code == 200, sti
    for sti in ("/brugere/profiler", "/indstillinger/billeder", "/loyalitet/opsaetning", "/webshop/billedsteder",
                "/loyalitet/opsaetning/wallet", "/butiksdata/oprydning", "/finans/el-indstillinger",
                f"/brugere/{brian}", f"/brugere/{aid}"):
        assert c.get(sti, follow_redirects=False).status_code == 403, sti
    sted = {"csrf": csrf, "adresse": "https://billeder.dk/"}
    assert c.post("/butiksdata/produkter/1/billeder/sted", data=sted).status_code == 403
    # Anette kan oprette brugere, men ikke administratorer, og kan ikke ændre sig selv eller Brian
    liste = c.get("/brugere").text
    assert "Administrator (alt)" not in liste and 'href="/brugere/profiler"' not in liste
    assert c.post("/brugere", data={"csrf": csrf, "navn": "X", "brugernavn": "x", "kodeord": KODE,
                                    "profil": "admin"}).status_code == 403
    r = c.post("/brugere", data={"csrf": csrf, "navn": "Helle", "brugernavn": "helle", "kodeord": KODE,
                                 "profil": str(profil_id(app, "Butikspersonale"))})
    assert r.status_code == 200 and "Helle" in r.text
    hid = next(x["id"] for x in b.alle() if x["brugernavn"] == "helle")
    # kun administratoren kan rette eller deaktivere brugere
    assert 'href="/brugere/' not in r.text.replace('href="/brugere/profiler"', "")
    assert c.get(f"/brugere/{hid}").status_code == 403
    assert c.post(f"/brugere/{hid}", data={"csrf": csrf, "profil": str(profil_id(app, "Ejer"))}).status_code == 403
    assert c.post(f"/brugere/{hid}/deaktiver", data={"csrf": csrf}).status_code == 403
    assert c.post(f"/brugere/{hid}", data={"csrf": csrf, "profil": "admin"}).status_code == 403
    assert c.post(f"/brugere/{aid}", data={"csrf": csrf, "profil": str(profil_id(app, "Ejer")),
                                           "punkt": ["liv-og-stiil.brugere"]}).status_code == 403
    assert c.post(f"/brugere/{brian}/deaktiver", data={"csrf": csrf}).status_code == 403
    assert b.er_admin(b.hent(brian))


def test_administrator_og_sider(app):
    b = app.state.brugere
    c, csrf = log_ind(app, "brian")
    r = c.get("/brugere")
    assert r.status_code == 200 and "Administrator" in r.text and "Butikspersonale" in r.text
    r = c.post("/brugere", data={"csrf": csrf, "navn": "Helle Hansen", "brugernavn": "helle", "kodeord": KODE,
                                 "profil": str(profil_id(app, "Butikspersonale"))})
    assert r.status_code == 200 and "Helle Hansen" in r.text and 'value="butiksdata.salg"' in r.text
    hid = next(x["id"] for x in b.alle() if x["brugernavn"] == "helle")
    # ny profil og tildeling
    r = c.post("/brugere/profiler", data={"csrf": csrf, "navn": "Butikspersonale plus",
                                          "punkt": ["loyalitet.kunder", "butiksdata.salg", "liv-og-stiil.admin"]})
    plus = profil_id(app, "Butikspersonale plus")
    assert b.profil(plus)["punkter"] == ["butiksdata.salg", "loyalitet.kunder"]
    c.post(f"/brugere/{hid}", data={"csrf": csrf, "profil": str(plus), "punkt": ["butiksdata.salg", "loyalitet.kunder"]})
    assert b.punkter(b.hent(hid)) == {"butiksdata.salg", "loyalitet.kunder"}
    assert "Butikspersonale plus" in c.get("/brugere").text
    # en profil i brug kan ikke slettes
    c.post(f"/brugere/profiler/{plus}/slet", data={"csrf": csrf})
    assert b.profil(plus)
    # gør Helle til administrator og tilbage
    c.post(f"/brugere/{hid}", data={"csrf": csrf, "profil": "admin"})
    assert b.er_admin(b.hent(hid))


def test_altid_en_administrator(app):
    b = app.state.brugere
    brian = b.alle()[0]["id"]
    with pytest.raises(ValueError):
        b.saet_adgang(brian, str(profil_id(app, "Ejer")), [])
    assert b.er_admin(b.hent(brian))


def test_opgradering_af_gammel_database(tmp_path):
    from src.db import Database
    from src.liv_og_stiil.brugere import Brugere, hash_kodeord
    sti = tmp_path / "fundament.db"
    c = sqlite3.connect(sti)
    c.executescript("""CREATE TABLE brugere (id INTEGER PRIMARY KEY, brugernavn TEXT NOT NULL UNIQUE COLLATE NOCASE,
        navn TEXT NOT NULL, rolle TEXT NOT NULL CHECK (rolle IN ('ejer','personale')), kodeord_hash TEXT NOT NULL,
        aktiv INTEGER NOT NULL DEFAULT 1, oprettet TEXT NOT NULL, sidst_logget_ind TEXT);""")
    c.execute("INSERT INTO brugere (brugernavn, navn, rolle, kodeord_hash, oprettet) VALUES ('a','A','ejer',?,'x')",
              (hash_kodeord(KODE),))
    c.execute("INSERT INTO brugere (brugernavn, navn, rolle, kodeord_hash, oprettet) VALUES ('p','P','personale',?,'x')",
              (hash_kodeord(KODE),))
    c.commit()
    c.close()
    from src.liv_og_stiil.brugere import SKEMA
    b = Brugere(Database(sti, SKEMA))
    a, p = sorted(b.alle(), key=lambda r: r["brugernavn"])
    assert b.er_admin(a) and p["profil_navn"] == "Butikspersonale"
    assert "loyalitet.kunder" in b.punkter(p) and "butiksdata.salg" not in b.punkter(p)
    Brugere(Database(sti, SKEMA))  # anden gang ændrer intet
    assert len(b.profiler()) == len(adgang.STANDARDPROFILER)


def test_en_deaktiveret_bruger_kan_aktiveres_igen_med_samme_adgang(app):
    b = app.state.brugere
    aid = b.opret("anette", "Anette", "personale", KODE, profil_id(app, "Ejer"))
    b.saet_adgang(aid, str(profil_id(app, "Ejer")), ["finans.el", "webshop.nye"])
    anette, _ = log_ind(app, "anette")
    foer = dict(b.hent_inkl_inaktive(aid))
    c, csrf = log_ind(app, "brian")
    assert "Aktivér igen" not in c.get("/brugere").text
    assert "Aktivér igen" in c.post(f"/brugere/{aid}/deaktiver", data={"csrf": csrf}).text
    assert anette.get("/webshop/nye", follow_redirects=False).status_code == 303 and b.log_ind("anette", KODE) is None
    side = c.post(f"/brugere/{aid}/aktiver", data={"csrf": csrf}).text
    assert "Anette er aktiv igen" in side and "/aktiver" not in side
    assert dict(b.hent_inkl_inaktive(aid)) == foer  # samme profil, flueben og kodeord
    anette, csrf2 = log_ind(app, "anette")
    assert anette.get("/webshop/nye").status_code == 200
    b.deaktiver(aid)
    with pytest.raises(ValueError, match="Anette, som er deaktiveret"):
        b.slet_profil(profil_id(app, "Ejer"))
    hid = b.opret("hjaelper", "Hjælper", "personale", KODE, profil_id(app, "Ejer"))
    h, csrf3 = log_ind(app, "hjaelper")
    assert h.post(f"/brugere/{aid}/aktiver", data={"csrf": csrf3}).status_code == 403  # kun administratorer
    assert hid and not b.hent(aid)
