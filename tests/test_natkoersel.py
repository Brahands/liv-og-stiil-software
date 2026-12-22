from datetime import date, datetime
from types import SimpleNamespace

import pytest

from src.butiksdata.natkoersel import Natkoersel
from src.butiksdata.produkter import Produkter
from src.butiksdata.robot import LoginAfvist, LoginKraevet, RobotFejl
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.butiksdata.webshop_oprydning import WebshopOprydning
from src.butiksdata.webshop_robot import Bevaegelser, Flueben
from src.db import DK
from tests.test_webshop_oprydning import vent

NAT = datetime(2026, 12, 22, 1, 0, tzinfo=DK)


class Robot:
    def __init__(self):
        self.kald, self.fejl = [], None

    def _koer(self, art, varer, modtag, svar, fejl):
        self.kald.append((art, [v.varenr for v in varer]))
        if self.fejl:
            raise self.fejl
        for v in varer:
            fejl(v, "nej") if v.varenr == "3" else modtag(v, svar)

    def laes_flueben(self, varer, modtag, fejl=None, modtag_ean=None):
        self._koer("status", varer, modtag, Flueben(True, varianter=[["RØD", "", True]]), fejl)

    def slaa_op(self, varer, modtag, fejl):
        self._koer("datoer", varer, modtag, Bevaegelser(0, date(2020, 1, 1), date(2020, 1, 1), None, date(2021, 1, 1)), fejl)


@pytest.fixture
def n(tmp_path):
    p = Produkter(tmp_path)
    liste = Vareliste(date(2026, 12, 22), [ListeVare(1, 2, str(i), "bluse", "ja", [
        ListeVariant(100 + i, "RØD", 1, 2, 1 if i == 1 else 0)]) for i in range(1, 5)])
    p.indlaes(liste)
    ddd = SimpleNamespace(ind=SimpleNamespace(er_test=False, saclient_mappe=tmp_path / "sa"), sessioner=[], ok=True, robot_til=True)
    ddd.bd = SimpleNamespace(maerket=[], marker_indlaest=lambda pdf, *a: ddd.bd.maerket.append((pdf.name, *a)))
    ddd.maa_arbejde = lambda: ddd.ok
    ddd.login_spaerrer = lambda: not ddd.ok
    ddd.koer_session = lambda h, f, s: ddd.sessioner.append(s)
    ddd.efter_session = lambda r, f: setattr(ddd, "ok", not isinstance(f, LoginKraevet))
    n = Natkoersel(p, WebshopOprydning(tmp_path, Robot(), p), ddd)
    n._gem(hel_liste="2026-12-22")
    return n


def tik(n, nu=NAT):
    n.tik(nu)
    vent(n.oprydning)


def test_raekkefoelgen(n):
    with n.db.forbindelse() as c:
        c.execute("INSERT INTO sumo_vare (id, titel, aktiv) VALUES (9, 'x', 1)")
        c.execute("INSERT INTO sumo_variant VALUES (104, 9)")
    for _ in range(7):
        tik(n)
    assert n.oprydning.robot.kald == [("status", ["1"]), ("datoer", ["1"]), ("datoer", ["4"]), ("status", ["4"]), ("datoer", ["2", "3"]), ("status", ["2"])]
    s = n.status()
    assert (s["varer"], s["status"], s["datoer"]) == (4, 3, 3)


def test_kun_om_natten_og_kun_naar_robotten_maa(n):
    tik(n, NAT.replace(hour=12))
    n.ddd.ind.er_test = True
    tik(n)
    n.ddd.ind.er_test = False
    n.saet(False)
    tik(n)
    n.saet(True)
    n.ddd.ok = False
    tik(n)
    assert n.oprydning.robot.kald == []


def test_stopper_ved_fejl(n):
    n.oprydning.robot.fejl = RobotFejl("DDD er nede")
    for _ in range(5):
        tik(n)
    assert len(n.oprydning.robot.kald) == 3 and n.produkter.hent(1)["web"] == ""
    tik(n, NAT.replace(hour=12))  # dagen efter prøves igen
    n.oprydning.robot.fejl = LoginKraevet("log ind")
    tik(n), tik(n)
    assert len(n.oprydning.robot.kald) == 4  # ét mislykket login, så ingen flere forsøg


def test_varelisten_bestilles_og_laeses(n, monkeypatch):
    n._gem(hel_liste="2026-12-21")
    tik(n)
    assert len(n.ddd.sessioner) == 1 and n.oprydning.robot.kald == []
    tik(n)
    assert len(n.ddd.sessioner) == 1 and n.oprydning.robot.kald  # venter på listen og læser varer imens
    d = n.ddd.ind.saclient_mappe / "download"
    d.mkdir(parents=True)
    f = d / "P1.pdf"
    f.write_bytes(b"x")
    import os
    os.utime(f, (1, 1))
    monkeypatch.setattr("src.butiksdata.natkoersel.er_vareliste", lambda data: True)
    monkeypatch.setattr("src.butiksdata.natkoersel.laes_pdf", lambda data: Vareliste(date(2026, 12, 22), [
        ListeVare(i, 2, f"n{i}", "ny", "ja", [ListeVariant(900 + i, "BLÅ", 1, 2, 0)]) for i in range(12)]))
    assert n.scan() == 1 and n.scan() == 0 and n._hent("hel_liste") == "2026-12-22" and len(n.produkter.liste()) == 16
    assert n.ddd.bd.maerket == [("P1.pdf", "vareliste", date(2026, 12, 22), date(2026, 12, 22))]


def test_kun_robottens_egen_vareliste_slettes_i_saclient(n, monkeypatch, tmp_path):
    import os
    import time
    from datetime import timedelta
    from src.butiksdata.lager import Butiksdata
    sa = n.ddd.ind.saclient_mappe
    for m in ("download", "script"):
        (sa / m).mkdir(parents=True)
    n.ddd.bd = bd = Butiksdata(tmp_path / "bd", None, sa)
    nu = datetime.now(DK)
    skrevet = {"P1": (nu, 12), "P2": (nu - timedelta(hours=3), 12), "P3": (nu, 1)}  # robottens, Brians, og Brians for én leverandør
    for navn in skrevet:
        f = sa / "download" / f"{navn}.pdf"
        f.write_bytes(navn.encode())
        (sa / "script" / f"{navn}.SCR").write_text("x")
        os.utime(f, (time.time() - 60,) * 2)
    monkeypatch.setattr(bd, "saclient_udskrevet", lambda pdf: skrevet[pdf.stem][0].replace(tzinfo=None))
    monkeypatch.setattr("src.butiksdata.natkoersel.er_vareliste", lambda data: True)
    monkeypatch.setattr("src.butiksdata.natkoersel.laes_pdf", lambda data: Vareliste(nu.date(), [
        ListeVare(i, 2, f"n{i}", "ny", "ja", [ListeVariant(900 + i, "BLÅ", 1, 2, 0)]) for i in range(skrevet[data.decode()][1])]))
    monkeypatch.setattr(n.produkter, "indlaes", lambda liste: {"varer": 1, "nye": 0, "sprunget_over": 0})
    n.ddd.koer_session = lambda h, f, s: [x(SimpleNamespace(bestil_vareliste=lambda page: None), None) for x in h]
    n._gem(hel_liste="2020-01-01")
    assert n._bestil(nu) and n.scan() == 3
    assert bd.ryd_saclient() == 1
    assert sorted(p.name for p in sa.rglob("P*")) == ["P2.SCR", "P2.pdf", "P3.SCR", "P3.pdf"]


def test_bestil_vareliste_i_browser(tmp_path):
    from playwright.sync_api import sync_playwright
    from src.butiksdata.robot import DddRobot
    from tests.test_webshop_oprydning import CHROMIUM
    if not CHROMIUM:
        pytest.skip("Ingen Chromium på denne maskine")
    form = ("<input name=LEVNRFRA value=1><input name=LEVNRTIL value={til}><input type=checkbox name=NULSKIP checked>"
            "<a id=submitbutton href=# onclick=\"document.title='bestilt';document.body.dataset.ok=!document.querySelector('[name=NULSKIP]').checked\">Bestil</a>")
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path=CHROMIUM, args=["--no-sandbox"])
        for til in (999, 1):
            page = b.new_page()
            page.set_content("<iframe name=Menubar srcdoc='<a href=#>Vareliste</a>'></iframe><iframe name=UPPER></iframe>")
            page.frame("UPPER").set_content(form.format(til=til))
            if til == 999:
                DddRobot(tmp_path).bestil_vareliste(page)
                assert page.frame("UPPER").evaluate("document.body.dataset.ok") == "true"
            else:
                with pytest.raises(RobotFejl, match="ikke til alle"):
                    DddRobot(tmp_path).bestil_vareliste(page)
        b.close()


def test_varer_der_ikke_kan_laeses_spaerrer_ikke(n):
    def laes(varer, modtag, fejl, modtag_ean=None):
        n.oprydning.robot.kald.append([v.varenr for v in varer])
        for v in varer:
            fejl(v, "kan ikke læses")
        raise RobotFejl("fem i træk")
    n.oprydning.robot.laes_flueben = laes
    n.oprydning.robot.logget_ind = True
    tik(n), tik(n), tik(n)
    assert n.oprydning.robot.kald == [["1"], ("datoer", ["1"]), ("datoer", ["2", "3", "4"])]
    assert n.produkter.hent(1)["web"] == "fejl" and n._hent("tomme") == "0"


def test_afvist_login_stopper_ikke_natten(n):
    n.oprydning.robot.fejl = LoginAfvist("afvist")
    for _ in range(5):
        n.ddd.ok = True  # ventetiden er gået
        tik(n)
    assert len(n.oprydning.robot.kald) == 5 and n._hent("tomme") == "0"
    n.oprydning.robot.fejl, n.ddd.ok = None, True
    tik(n)
    assert n.oprydning.robot.kald[-1] == n.oprydning.robot.kald[0]  # fortsætter med de samme varer
    assert n.status()["status"] == 1
