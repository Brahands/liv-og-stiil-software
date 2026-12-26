import os
import re
import shutil
import time
from datetime import date, datetime, timedelta
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.butiksdata.finansrapport import IkkeFinansrapport, laes_pdf, oere
from src.butiksdata.lager import Butiksdata, arkiv_sti, regnskabsaar
from src.butiksdata.robot import LoginAfvist, LoginKraevet, RobotFejl
from src.butiksdata.tjeneste import DddHentning
from src.config import hent_indstillinger
from src.db import DK

DATA = Path(__file__).parent / "data"
DAG = DATA / "ddd_finans_2026-12-19.pdf"
LUKKET = DATA / "ddd_finans_lukket_2025-06-22.pdf"
GAMMEL = DATA / "ddd_finans_2024-07-01.pdf"
ARTIKLER = DATA / "ddd_leverandoer_katalog_2026-11.pdf"


@pytest.fixture
def mapper(tmp_path):
    sa = tmp_path / "SaClient"
    (sa / "download").mkdir(parents=True)
    (sa / "script").mkdir()
    kb = tmp_path / "DdD Kasse bilag"
    kb.mkdir()
    return sa, kb


@pytest.fixture
def ind(tmp_path, monkeypatch, mapper):
    sa, kb = mapper
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    monkeypatch.setenv("SACLIENT_MAPPE", str(sa))
    monkeypatch.setenv("DDD_KASSEBILAG", str(kb))
    monkeypatch.setenv("ADVARSEL_MAIL", "ejer@example.com")
    return hent_indstillinger()


def lever(sa: Path, kilde: Path, navn: str, titel: str = "Finansrapport - 21/12/2026-09:32)"):
    """Gør som SaClient: PDF i download og styrefil i script."""
    shutil.copy(kilde, sa / "download" / f"{navn}.pdf")
    gammel = time.time() - 60  # SaClient er færdig med at skrive filen
    os.utime(sa / "download" / f"{navn}.pdf", (gammel, gammel))
    (sa / "script" / f"{navn}.SCR").write_text(
        f"1,{navn}.pdf, #\n2,udskrift, #\n3,{titel}, #\n4,delete, #\n", encoding="latin-1")


def test_tal():
    assert oere("26242,00") == 2624200 and oere("-1.908,00") == -190800


def test_laes_dagsrapport():
    r = laes_pdf(DAG.read_bytes())
    assert r.fra == r.til == date(2026, 12, 19) and r.en_dag and not r.lukket
    assert r.lager == "Liv & Stiil Randers"
    assert r.netto1 == 2624200 and r.netto2 == 2674200 and r.antal == 77
    assert r.vareforbrug == 1067582 and r.bruttoavance == 1031778
    assert r.gavekort_udstedt == 50000 and r.gavekort_indloest == 0


def test_laes_gammel_og_lukket():
    r = laes_pdf(GAMMEL.read_bytes())
    assert r.fra == date(2024, 7, 1) and r.netto1 == 1058200 and r.antal == 33
    luk = laes_pdf(LUKKET.read_bytes())
    assert luk.fra == date(2025, 6, 22) and luk.lukket and luk.netto2 == 0
    with pytest.raises(IkkeFinansrapport):
        laes_pdf((DATA / "verdo_2026-10.pdf").read_bytes())


def test_arkiv_sti():
    rod = Path("/x")
    assert regnskabsaar(date(2026, 6, 30)) == 2025 and regnskabsaar(date(2026, 7, 1)) == 2026
    assert arkiv_sti(rod, date(2026, 12, 19)) == rod / "regnskabsår 2026-2027" / "2026-12" / "19-12-2026.pdf"
    assert arkiv_sti(rod, date(2027, 1, 2)) == rod / "regnskabsår 2026-2027" / "2027-01" / "02-01-2027.pdf"


def test_saclient_kopieres_til_onedrive(tmp_path, mapper):
    sa, kb = mapper
    bd = Butiksdata(tmp_path / "data", kb, sa)
    lever(sa, DAG, "P750727")
    lever(sa, GAMMEL, "P750728", titel="Lagerstatistik - 21/12/2026-09:40)")  # ikke en finansrapport
    fundet = bd.scan_saclient()
    assert [r.fra for r in fundet] == [date(2026, 12, 19)]
    maal = kb / "regnskabsår 2026-2027" / "2026-12" / "19-12-2026.pdf"
    assert maal.read_bytes() == DAG.read_bytes()
    assert (sa / "download" / "P750727.pdf").exists() and (sa / "script" / "P750727.SCR").exists()  # SaClients filer røres ikke
    assert bd.rapport(date(2026, 12, 19))["netto2_oere"] == 2674200
    assert bd.scan_saclient() == []  # samme fil læses kun én gang
    # En eksisterende fil i arkivet overskrives aldrig
    maal.write_bytes(b"%PDF Brians egen")
    bd.indlaes(DAG.read_bytes(), "upload")
    assert maal.read_bytes() == b"%PDF Brians egen"


def test_lukket_dag_arkiveres_ikke(tmp_path, mapper):
    sa, kb = mapper
    bd = Butiksdata(tmp_path / "data", kb, sa)
    lever(sa, LUKKET, "P1")
    bd.scan_saclient()
    assert bd.rapport(date(2025, 6, 22))["lukket"] == 1
    assert not list(kb.rglob("*.pdf"))


def test_importer_arkiv(tmp_path, mapper):
    sa, kb = mapper
    for kilde, sti in ((GAMMEL, "regnskabsår 2024-2025/2024-07/24-07-01.pdf"),
                       (LUKKET, "regnskabsår 2024-2025/2025-06/2025-06-22.pdf"),
                       (DAG, "regnskabsår 2026-2027/2026-12/19-12-2026.pdf")):
        (kb / sti).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(kilde, kb / sti)
    bd = Butiksdata(tmp_path / "data", kb, sa)
    assert bd.importer_arkiv() == 3
    assert len(list(kb.rglob("*.pdf"))) == 3  # intet kopieret eller flyttet
    assert bd.rapport(date(2024, 7, 1))["kilde"] == "arkiv"
    assert bd.manglende(date(2026, 12, 21)) == [date(2026, 12, d) for d in range(7, 21) if d != 19]


class FalskRobot:
    """Opfører sig som DDD + SaClient: 'bestiller' og lægger PDF'en i download-mappen."""

    def __init__(self, sa, fejl=None):
        self.sa, self.fejl, self.bestilt, self.artikler, self.sessioner = sa, fejl, [], [], 0

    def session(self, handlinger, faerdig, max_sekunder):
        if self.fejl:
            raise self.fejl
        self.sessioner += 1
        for h in handlinger:
            h(self, None)
        faerdig()

    def bestil_artikelrapport(self, page, fra, til, udskrift="44"):
        self.artikler.append((fra, til))
        return {"lev": {62: "Continue"}, "vgr": {212: "Strik"}}

    def bestil_finansrapporter(self, datoer, er_modtaget, vent_sekunder=5):
        if self.fejl:
            raise self.fejl
        for d in datoer:
            self.bestilt.append(d)
            t = time.time()
            lever(self.sa, DAG, f"P{len(self.bestilt)}",
                  titel=f"Finansrapport - {datetime.now(DK):%d/%m/%Y-%H:%M})")
            os.utime(self.sa / "download" / f"P{len(self.bestilt)}.pdf", (t + 1, t + 1))
            assert er_modtaget(d, t)
        return datoer


def test_robot_henter_manglende(ind, mapper):
    sa, kb = mapper
    robot = FalskRobot(sa)
    h = DddHentning(ind, robot=robot)
    tekst = h.hent(datoer=[date(2026, 12, 19)])
    assert tekst == "Hentet: 19-12-2026." and robot.bestilt == [date(2026, 12, 19)]
    assert (kb / "regnskabsår 2026-2027" / "2026-12" / "19-12-2026.pdf").exists()


def test_robottens_egne_rapporter_slettes_i_saclient(ind, mapper):
    sa, kb = mapper
    lever(sa, DAG, "P100", titel=f"Finansrapport - {datetime.now(DK) - timedelta(hours=2):%d/%m/%Y-%H:%M})")  # Brians egen
    h = DddHentning(ind, robot=FalskRobot(sa))
    assert h.hent(datoer=[date(2026, 12, 19)]).startswith("Hentet")
    assert not (sa / "download" / "P1.pdf").exists() and not (sa / "script" / "P1.SCR").exists()  # robottens
    assert (sa / "download" / "P100.pdf").exists() and (sa / "script" / "P100.SCR").exists()  # Brians bliver
    assert (kb / "regnskabsår 2026-2027" / "2026-12" / "19-12-2026.pdf").exists()
    # Artikelrapport: robottens bestilling for perioden kl. 06:15; to leverancer af samme periode
    bd = h.bd
    bd.ny_bestilling("artikel", date(2026, 11, 1), date(2026, 11, 30),
                     bestilt=datetime(2026, 12, 22, 6, 15, tzinfo=DK).timestamp())
    lever(sa, ARTIKLER, "P200", titel="Overbliksrapport (22/12/2026-06:16)")  # robottens
    lever(sa, ARTIKLER, "P201", titel="Overbliksrapport (22/12/2026-09:40)")  # Brian bestilte den samme senere
    bd.scan_saclient()
    assert not (sa / "download" / "P200.pdf").exists() and not (sa / "script" / "P200.SCR").exists()
    assert (sa / "download" / "P201.pdf").exists() and (sa / "script" / "P201.SCR").exists()
    assert bd.artikel_maaneder()  # data er gemt


def test_gamle_rapporter_ryddes_kun_hvis_robotten_bestilte_dem(tmp_path, mapper):
    sa, kb = mapper
    bd = Butiksdata(tmp_path / "data", kb, sa)
    lever(sa, DAG, "P300", titel="Finansrapport - 21/12/2026-14:47)")
    lever(sa, DAG, "P301", titel="Finansrapport - 21/12/2026-09:32)")
    bd.gem_indstilling("saclient_ryddet", "1")
    bd.scan_saclient()  # set før denne version: ingen bestillinger noteret
    assert (sa / "download" / "P300.pdf").exists() and (sa / "download" / "P301.pdf").exists()
    bd.gem_indstilling("saclient_ryddet", "")
    with bd.db.forbindelse() as c:  # robottens log fra dengang (UTC)
        c.execute("INSERT INTO koersel (tid, type, status, besked) VALUES "
                  "('2026-12-21T13:47:56+00:00', 'robot', 'ok', 'Hentet: 19-12-2026.')")
    bd.scan_saclient()
    assert not (sa / "download" / "P300.pdf").exists() and not (sa / "script" / "P300.SCR").exists()
    assert (sa / "download" / "P301.pdf").exists() and (sa / "script" / "P301.SCR").exists()


def test_tidsplan_og_advarsel(ind, mapper):
    sa, kb = mapper
    robot = FalskRobot(sa, fejl=LoginKraevet("DDD-portalen beder om login."))
    h = DddHentning(ind, robot=robot)
    h.tik(datetime(2026, 12, 21, 7, 0, tzinfo=DK))
    assert robot.bestilt == []  # robotten er slået fra
    h.saet_robot(True)
    h.bd.gem_indstilling("sidste_historik", datetime(2026, 12, 21, 4, 0, tzinfo=DK).isoformat())
    h.tik(datetime(2026, 12, 21, 5, 0, tzinfo=DK))
    assert h.bd.indstilling("forsoeg_2026-12-21") == ""  # før klokken 06:15
    h.tik(datetime(2026, 12, 21, 6, 20, tzinfo=DK))
    assert h.status()["login_mangler"] and h.bd.indstilling("forsoeg_2026-12-21") == "1"
    h.tik(datetime(2026, 12, 21, 7, 40, tzinfo=DK))
    h.tik(datetime(2026, 12, 21, 9, 40, tzinfo=DK))
    assert h.bd.indstilling("forsoeg_2026-12-21") == "1"  # ingen nye automatiske loginforsøg efter login-fejl
    assert h.bd.indstilling("sidste_historik").startswith("2026-12-21T04")  # heller ikke historik
    with h.afsender.db.forbindelse() as c:
        mails = c.execute("SELECT * FROM udbakke").fetchall()
    assert len(mails) == 1 and mails[0]["modtager"] == "ejer@example.com"
    robot.fejl = None
    h.bd.manglende = lambda i_dag: [date(2026, 12, 19)]  # den dag, testfilen har
    assert h.hent().startswith("Hentet")  # Brian trykker "Hent manglende nu"; så må robotten igen selv
    h.bd.gem_indstilling("koert_dato", "")
    h.bd.gem_indstilling("sidste_forsoeg", "")
    h.tik(datetime(2026, 12, 21, 7, 45, tzinfo=DK))
    assert robot.bestilt and h.bd.indstilling("koert_dato") == "2026-12-21" and not h.status()["login_mangler"]
    assert robot.artikler == [(date(2026, 12, 1), date(2026, 12, 20))]  # måned til og med i går
    assert [b["fra"] for b in h.bd.ventende("artikel")] == ["2026-12-01"]
    # Mens rapporten venter, åbnes DDD ved hvert tik, så SaClient kan levere
    h.tik(datetime(2026, 12, 21, 7, 55, tzinfo=DK))
    assert robot.sessioner == 2 and len(robot.artikler) == 1


def test_artikelrapport(tmp_path, mapper):
    from src.butiksdata.artikelrapport import laes_pdf as laes_artikler
    r = laes_artikler(ARTIKLER.read_bytes())
    assert (r.fra, r.til, len(r.artikler)) == (date(2026, 11, 1), date(2026, 11, 30), 2009)
    a = r.artikler[0]
    assert (a.lev, a.vgr, a.varenr, a.beskrivelse, a.webshop) == (62, 212, "ch26i146", "ch26i146 aura cashmer", True)
    assert a.tal["afsaetning"] == 32 and a.tal["netto"] == 9508 and a.tal["ulag_bel"] == 3286
    assert r.i_alt["netto"] == 331478 and r.i_alt["ulag_ant"] == 6669
    with pytest.raises(IkkeFinansrapport):
        laes_pdf(ARTIKLER.read_bytes())

    sa, kb = mapper
    bd = Butiksdata(tmp_path / "data", kb, sa)
    bd.ny_bestilling("artikel", date(2026, 11, 1), date(2026, 11, 30))
    lever(sa, ARTIKLER, "P750900", titel="Overbliksrapport (21/12/2026-10:35)")
    bd.scan_saclient()
    m = bd.artikel_maaneder()
    assert [(x["maaned"], x["til"], x["linjer"], x["netto_kr"]) for x in m] == [("2026-11", "2026-11-30", 2009, 331478)]
    assert bd.ventende("artikel") == []
    assert not list(kb.rglob("*.pdf"))  # artikelrapporter lægges ikke i OneDrive


def test_historik_12_maaneder(ind, mapper):
    sa, kb = mapper
    robot = FalskRobot(sa)
    h = DddHentning(ind, robot=robot)
    mangler = h.manglende_historik(date(2026, 12, 21))
    assert mangler[0] == date(2026, 11, 1) and mangler[-1] == date(2025, 12, 1) and len(mangler) == 12
    h.saet_robot(True)
    h.bd.gem_indstilling("koert_dato", "2026-12-21")  # morgenkørslen er klaret
    h.tik(datetime(2026, 12, 21, 12, 0, tzinfo=DK))
    assert robot.artikler == [(date(2026, 11, 1), date(2026, 11, 30))]
    h.bd.marker_modtaget("artikel", date(2026, 11, 1), date(2026, 11, 30))
    with h.bd.db.forbindelse() as c:  # som om november er læst ind
        c.execute("INSERT INTO artikel_rapport VALUES ('2026-11','2026-11-01','2026-11-30',1,1,'x')")
    h.tik(datetime(2026, 12, 21, 13, 0, tzinfo=DK))
    assert len(robot.artikler) == 1  # højst én måned hver anden time
    h.tik(datetime(2026, 12, 21, 14, 5, tzinfo=DK))
    assert robot.artikler[-1] == (date(2026, 10, 1), date(2026, 10, 31))


def test_siden(ind, mapper):
    from src.app import lav_app
    app = lav_app(ind)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    with TestClient(app) as p:
        r = p.get("/butiksdata")
        p.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        # personale (Butikspersonale) ser kun Varemodtagelse i DDD Retail, ikke salgstal
        forside = p.get("/butiksdata").text
        assert "/butiksdata/varemodtagelse" in forside and "/butiksdata/salg" not in forside
        assert p.get("/butiksdata/salg").status_code == 403
        assert p.get("/butiksdata/rapporter").status_code == 403

    with TestClient(app) as c:
        r = c.get("/butiksdata")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata"})
        assert "DDD Retail" in r.text and 'href="/rapporter"' in r.text and "Varemodtagelse" in r.text
        assert 'href="/butiksdata/salg"' in c.get("/rapporter").text
        r = c.get("/butiksdata/rapporter")
        assert "DDD-rapporter" in r.text
        r = c.post("/butiksdata/upload", data={"csrf": csrf(r.text)},
                   files={"pdf": ("P1.pdf", DAG.read_bytes(), "application/pdf")})
        assert "finansrapport 19-12-2026 er gemt" in r.text and "26.742,00" in r.text
        r = c.post("/butiksdata/robot", data={"csrf": csrf(r.text), "til": "1"})
        assert "Robotten er slået til" in r.text
        app.state.ddd.bd.ny_bestilling("artikel", date(2026, 12, 1), date(2026, 12, 20))
        with app.state.ddd.bd.db.forbindelse() as db:
            db.execute("INSERT INTO artikel_rapport VALUES ('2026-11','2026-11-01','2026-11-30',2009,331478,'2026-12-21T09:00:00+00:00')")
        r = c.get("/butiksdata")
        r2 = c.get("/butiksdata/salg?maaned=2026-12")
        assert "Daglige salgstal" in r2.text and "26.742,00" in r2.text and "lør 19-12-2026" in r2.text
        r = c.get("/butiksdata/rapporter")
        assert "331.478 kr" in r.text and "venter" in r.text and "Mangler endnu (" in r.text


def test_login_mangler_foelger_login_og_ikke_rapporten(ind, mapper):
    robot = FalskRobot(mapper[0], fejl=RobotFejl("Rapporten kom ikke frem"))
    h = DddHentning(ind, robot=robot)
    h.bd.gem_indstilling("login_mangler", "1")
    h.hent(datoer=[date(2026, 12, 19)])
    assert h.bd.indstilling("login_mangler") == "1"  # fejlen kom før login
    robot.logget_ind = True
    h.hent(datoer=[date(2026, 12, 19)])
    assert h.bd.indstilling("login_mangler") == "0"
    h.efter_session(FalskRobot(mapper[0]), LoginKraevet("afvist"))
    assert h.bd.indstilling("login_mangler") == "1"


def test_pause_naar_log_af_fejler(ind, mapper):
    sa, kb = mapper
    robot = FalskRobot(sa)
    robot.logget_af = False
    h = DddHentning(ind, robot=robot)
    assert h.hent(datoer=[date(2026, 12, 19)]).startswith("Hentet")
    assert any("logge af" in k["besked"] for k in h.bd.koersler(3))
    assert "pause" in h.hent(datoer=[date(2026, 12, 19)])  # ingen nyt login, mens DDD-brugeren kan være låst
    assert robot.bestilt == [date(2026, 12, 19)]


def test_afvist_login_proeves_igen_af_sig_selv(ind, mapper):
    robot = FalskRobot(mapper[0], fejl=LoginAfvist("DDD afviste brugerloginet."))
    h = DddHentning(ind, robot=robot)
    h.saet_robot(True)
    assert "prøver selv igen kl." in h.hent(datoer=[date(2026, 12, 19)])
    nu = datetime.now(DK)
    assert h.login_spaerrer() and not h.maa_arbejde()
    assert h.login_spaerrer(nu + timedelta(minutes=20))  # DDD-brugeren kan være låst i 15 minutter
    assert not h.login_spaerrer(nu + timedelta(minutes=31))
    with h.afsender.db.forbindelse() as c:
        assert c.execute("SELECT COUNT(*) FROM udbakke").fetchone()[0] == 0  # ingen mail, så længe den selv prøver
    robot.fejl = None
    assert h.hent(datoer=[date(2026, 12, 19)]).startswith("Hentet")
    assert h.maa_arbejde() and h.bd.indstilling("login_afvist") == ""
    # Bliver den ved med at blive afvist, stopper den og siger til
    robot.fejl = LoginAfvist("DDD afviste brugerloginet.")
    h.bd.gem_indstilling("login_afvist", f"{datetime.now(DK).date().isoformat()}|7")
    assert "8 gange" in h.hent(datoer=[date(2026, 12, 19)])
    assert h.login_spaerrer(nu + timedelta(days=2))
    # Master-login kræver et menneske og prøves aldrig igen af sig selv
    h._login_ok()
    h.efter_session(FalskRobot(mapper[0]), LoginKraevet("master-login"))
    assert h.login_spaerrer(nu + timedelta(days=2))


def test_ddd_adresse_kan_skiftes(ind, mapper):
    from src.butiksdata.robot import normaliser_url
    assert normaliser_url("no5") == "https://no5.dddbackoffice.com"
    assert normaliser_url("https://no5.dddbackoffice.com/main_home.htm") == "https://no5.dddbackoffice.com"
    with pytest.raises(ValueError):
        normaliser_url("https://dddbackoffice.com.example.org")
    h = DddHentning(ind)
    assert h.robot.login == "https://dddbackoffice.com/" and h.status()["ddd_url"] == "https://dddbackoffice.com"
    h.bd.gem_indstilling("ddd_url", "https://no5.dddbackoffice.com")  # sættes af ddd_test.bat, når testen lykkes
    assert h.robot.portal == "https://no5.dddbackoffice.com/main_home.htm"


def test_artikelrapport_med_stjerner_i_indeks():
    """DDD skriver ***** i Indx, når tallet er for stort til kolonnen (december 2025). I andre felter mangler der et tal."""
    from src.butiksdata.artikelrapport import IkkeArtikelrapport, laes_tekst
    tekst = ("Liv & Stiil leverandør-report Katalogvarer vises\nPeriode 01/12/2025 - 31/12/2025\n"
             "15 94 14581526 deko kugle a ja 1 70 0 {} 8 -96 0 {} 0 48\n15 94 14581533 deko kugle a ja 1 70 0 0 4 -52 1 2 52 104\n"
             "I alt 01/12/2025 - 31/12/2025 2 140 0 ***** 12 -148 1 3 52 152\n")
    r = laes_tekst(tekst.format("*****", 1))
    assert len(r.artikler) == 2 and r.artikler[0].tal["indx"] == 0 and r.artikler[0].tal["ba_sa"] == -96 and r.artikler[0].webshop
    with pytest.raises(IkkeArtikelrapport):
        laes_tekst(tekst.format("0", "**"))
