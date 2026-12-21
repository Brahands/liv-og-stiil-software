import os
import re
import shutil
import time
from datetime import date, datetime
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from src.butiksdata.finansrapport import IkkeFinansrapport, laes_pdf, oere
from src.butiksdata.lager import Butiksdata, arkiv_sti, regnskabsaar
from src.butiksdata.robot import LoginKraevet
from src.butiksdata.tjeneste import DddHentning
from src.config import hent_indstillinger
from src.db import DK

DATA = Path(__file__).parent / "data"
DAG = DATA / "ddd_finans_2026-12-19.pdf"
LUKKET = DATA / "ddd_finans_lukket_2025-06-22.pdf"
GAMMEL = DATA / "ddd_finans_2024-07-01.pdf"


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
        self.sa, self.fejl, self.bestilt = sa, fejl, []

    def bestil_finansrapporter(self, datoer, er_modtaget, vent_sekunder=5):
        if self.fejl:
            raise self.fejl
        for d in datoer:
            self.bestilt.append(d)
            t = time.time()
            lever(self.sa, DAG, f"P{len(self.bestilt)}")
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


def test_tidsplan_og_advarsel(ind, mapper):
    sa, kb = mapper
    robot = FalskRobot(sa, fejl=LoginKraevet("DDD-portalen beder om login."))
    h = DddHentning(ind, robot=robot)
    h.tik(datetime(2026, 12, 21, 7, 0, tzinfo=DK))
    assert robot.bestilt == []  # robotten er slået fra
    h.saet_robot(True)
    h.tik(datetime(2026, 12, 21, 5, 0, tzinfo=DK))
    assert h.bd.indstilling("forsoeg_2026-12-21") == ""  # før klokken 06:15
    h.tik(datetime(2026, 12, 21, 6, 20, tzinfo=DK))
    assert h.status()["login_mangler"] and h.bd.indstilling("forsoeg_2026-12-21") == "1"
    h.tik(datetime(2026, 12, 21, 6, 40, tzinfo=DK))
    assert h.bd.indstilling("forsoeg_2026-12-21") == "1"  # venter en time før næste forsøg
    with h.afsender.db.forbindelse() as c:
        mails = c.execute("SELECT * FROM udbakke").fetchall()
    assert len(mails) == 1 and mails[0]["modtager"] == "ejer@example.com"
    robot.fejl = None
    h.bd.manglende = lambda i_dag: [date(2026, 12, 19)]  # den dag, testfilen har
    h.tik(datetime(2026, 12, 21, 7, 45, tzinfo=DK))
    assert robot.bestilt and h.bd.indstilling("koert_dato") == "2026-12-21" and not h.status()["login_mangler"]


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
        assert p.get("/butiksdata").status_code == 403

    with TestClient(app) as c:
        r = c.get("/butiksdata")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata"})
        assert "DDD-rapporter" in r.text
        r = c.post("/butiksdata/upload", data={"csrf": csrf(r.text)},
                   files={"pdf": ("P1.pdf", DAG.read_bytes(), "application/pdf")})
        assert "finansrapport 19-12-2026 er gemt" in r.text and "26.742,00" in r.text
        r = c.post("/butiksdata/robot", data={"csrf": csrf(r.text), "til": "1"})
        assert "Robotten er slået til" in r.text
