"""Sletning af varer uden transaktioner: listen, reglerne, siderne og robotten mod den efterlignede DDD."""
import json
import re
from datetime import date, timedelta

import pytest

from src.butiksdata.produkter import Produkter
from src.butiksdata.robot import RobotFejl
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.butiksdata.varesletning import VareSletning
from src.butiksdata.webshop_oprydning import ALLE, OprydningFejl, WebshopOprydning
from src.butiksdata.webshop_robot import Bevaegelser, KatalogVare
from src.config import hent_indstillinger
from tests.test_webshop_oprydning import ddd, vent  # noqa: F401  ddd er en fixture

DAG = date(2026, 12, 22)


class FalskRobot:
    def __init__(self):
        self.slettet, self.svar, self.fejl_ved, self.kopi_foer_slet = [], {}, None, True

    def slet_varer(self, varer, kopi, foer, resultat):
        for v in varer:
            if self.svar.get(v.varenr) == "sprunget":
                resultat(v, "sprunget", "ikke fundet")
                continue
            kopi(v, {"varenr": v.varenr, "felter": {}})
            foer(v)
            if v.varenr == self.fejl_ved:
                raise RobotFejl("DDD svarede ikke som ventet på Slet.")
            if self.svar.get(v.varenr) == "spaerret":
                resultat(v, "spaerret", "Varen kan ikke slettes, da der findes transaktioner!!!")
                continue
            self.slettet.append(v.varenr)
            resultat(v, "slettet", "Varen er nu slettet!")


def liste(dato=DAG, tomme=range(8), ekstra=()):
    handlet = ListeVare(4, 219, "handlet", "sko", "ja", [ListeVariant(1, "SORT/36", 1, 2, 0)])
    return Vareliste(dato, [handlet, *(ListeVare(4, 219, f"T{n}", f"tom {n}", "", []) for n in tomme), *ekstra])


@pytest.fixture
def s(tmp_path):
    p = Produkter(tmp_path)
    p.indlaes(liste())
    return VareSletning(tmp_path, WebshopOprydning(tmp_path, FalskRobot(), p))


def numre(s):
    return [v["varenr"] for v in s.varer()]


def slet(s, *varenr):
    jid = s.slet([v["noegle"] for v in s.varer() if v["varenr"] in varenr], len(varenr), "Brian")
    vent(s.o)
    return s.job(jid)


def test_listen_har_kun_varer_uden_transaktioner(s):
    p = s.o.produkter
    assert numre(s) == [f"T{n}" for n in range(8)]
    pid = p.liste()[0]["id"]
    p.saet_opslag(pid, Bevaegelser(0, DAG, DAG, None, None))  # købt hjem, aldrig solgt
    assert "handlet" not in numre(s)
    p.saet_opslag(pid, None)  # kunne ikke læses
    assert "handlet" not in numre(s)
    p.saet_opslag(pid, Bevaegelser(0, None, None, None, None))
    assert "handlet" in numre(s)
    # Næste vareliste: T0 er modtaget, T1 er væk, og N er ny
    p.indlaes(liste(DAG + timedelta(1), range(2, 8), [ListeVare(4, 219, "T0", "tom 0", "", [ListeVariant(2, "RØD", 1, 2, 3)]),
                                                      ListeVare(4, 219, "N", "ny", "", [])]))
    assert "T0" not in numre(s) and "T1" not in numre(s)
    assert [v["varenr"] for v in s.varer() if v["ny"]] == ["N"]


def test_dobbelte_og_varer_paa_vej_er_laast(s):
    s.o.produkter.indlaes(liste(ekstra=[ListeVare(4, 219, "T3", "tom 3", "ja", [])]))
    s.paa_vej = lambda: {(4, "t2")}
    laast = {v["varenr"]: v for v in s.varer() if v["laast"]}
    assert set(laast) == {"T2", "T3"}
    with pytest.raises(OprydningFejl):
        s.slet([laast["T2"]["noegle"]], 1, "Brian")
    assert not s.o.robot.slettet and not s.o.koerer


def test_loft_antal_og_kopi(s):
    alle = [v["noegle"] for v in s.varer()]
    for noegler, antal in ((alle[:2], 2), (alle[:1], 2), ([], 0), (["p1"], 1), (["x"], 1)):
        with pytest.raises(OprydningFejl):
            s.slet(noegler, antal, "Brian")
    j = slet(s, "T0")
    assert j["status"] == "faerdig" and j["varer"][0]["status"] == "slettet" and s.o.robot.slettet == ["T0"]
    assert json.loads(s.kopifil(j["id"], j["varer"][0]["id"]).read_text(encoding="utf-8"))["varenr"] == "T0"
    assert "T0" not in numre(s) and s.loft() == 5
    s.o.robot.svar = {"T1": "spaerret", "T2": "sprunget"}
    j = slet(s, "T1", "T2", "T3")
    assert [v["status"] for v in j["varer"]] == ["spaerret", "sprunget", "slettet"] and "2 blev ikke slettet" in j["besked"]
    assert "T1" not in numre(s) and "T2" in numre(s)  # DDD's nej er endeligt, en læsefejl er ikke


def test_loftet_foelger_det_stoerste_job(s):
    s.o.produkter.indlaes(liste(tomme=range(30)))
    slet(s, "T0")
    with pytest.raises(OprydningFejl):
        slet(s, *(f"T{n}" for n in range(1, 7)))
    slet(s, *(f"T{n}" for n in range(1, 6)))
    assert s.loft() == 100
    slet(s, *(f"T{n}" for n in range(6, 26)))
    assert s.loft() == ALLE


def test_uden_kopi_slettes_intet_og_fejl_stopper(s, monkeypatch):
    s.kopier.write_text("i vejen", encoding="utf-8")  # mappen kan ikke laves
    j = slet(s, "T0")
    assert j["status"] == "stoppet" and not s.o.robot.slettet
    s.kopier.unlink()
    slet(s, "T0")
    s.o.robot.fejl_ved = "T2"
    j = slet(s, "T1", "T2", "T3")
    assert j["status"] == "stoppet" and [v["status"] for v in j["varer"]] == ["slettet", "i_gang", "valgt"]
    assert not s.o.koerer


def test_siderne(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.app import lav_app
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    app = lav_app(hent_indstillinger())
    app.state.webshop_oprydning.robot = FalskRobot()
    app.state.varemodtagelse.vm.gem_leverandoerer([(4, "Bubetti")])
    app.state.produkter.indlaes(liste())
    for navn, rolle in (("ansat", "personale"), ("brian", "ejer")):
        app.state.brugere.opret(navn, navn, rolle, "hemmeligt-kodeord")
    sti = "/butiksdata/oprydning/produkter"

    def csrf(r):
        return re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
    for navn in ("ansat", "brian"):
        with TestClient(app) as c:
            c.post("/login", data={"csrf": csrf(c.get("/login")), "brugernavn": navn, "kodeord": "hemmeligt-kodeord", "videre": "/"})
            r = c.get(sti)
            if navn == "ansat":
                assert c.get("/butiksdata/oprydning").status_code == 403
                assert r.status_code == 403 and c.post(sti).status_code in (400, 403)
                continue
            forside = c.get("/butiksdata/oprydning").text
            assert "8 varer kan slettes" in forside and "Oprydning i webshop" in forside and "Oprydning i DDD" in c.get("/butiksdata").text
            for gammel, ny in (("", "/webshop"), ("/leverandoer/4?lager=alle", "/webshop/leverandoer/4"), ("/slet-varer", "/produkter")):
                assert c.get("/butiksdata/webshop-oprydning" + gammel).url.path == "/butiksdata/oprydning" + ny
            assert "tom 7" in r.text and "Bubetti (8)" in r.text and "kun vælge 1 vare" in r.text
            noegle = re.search(r'name="vare" value="(t\d+)"', r.text).group(1)
            assert c.post(sti, data={"vare": noegle, "antal": "1"}).status_code == 400  # uden csrf
            assert "passer ikke" in c.post(sti, data={"csrf": csrf(r), "vare": noegle, "antal": "2"}).text
            c.post(sti, data={"csrf": csrf(r), "vare": noegle, "antal": "1"})
            vent(app.state.webshop_oprydning)
            r = c.get(sti + "/1")
            assert "Slettet i DDD" in r.text and "1 vare er slettet" in r.text
            assert c.get(re.search(r'href="([^"]+/kopi/\d+)"', r.text).group(1)).json()["varenr"] == "T0"
            assert "Sletning 1" in c.get(sti).text and c.get(sti + "/9").status_code == 404


def _koer(robot, varer):
    kopier, log = {}, []
    robot.slet_varer(varer, kopier.__setitem__, lambda v: log.append("tryk " + v.varenr), lambda v, st, svar: log.append((v.varenr, st, svar)))
    return kopier, log


def test_robot_sletter_kun_varer_uden_transaktioner(ddd):  # noqa: F811
    sider, robot = ddd
    ingen = ["-"] * 4
    sider.varer[21]["datoer"] = sider.varer[23]["datoer"] = sider.varer[2]["datoer"] = ingen
    sider.varer[2]["transaktion"] = True  # fx en lagerregulering, som opslaget ikke viser en dato for
    stoevle, creme = KatalogVare(4, 219, "2047", "2047 støvle"), KatalogVare(4, 7, "0101", "effekt sko creme/jul")
    kopier, log = _koer(robot, [KatalogVare(4, 219, "1001", "sko 1"), KatalogVare(4, 219, "9999", "findes ikke"),
                                KatalogVare(4, 219, "1002", "sko 2"), stoevle, creme])
    assert [x if isinstance(x, str) else x[:2] for x in log] == [
        ("1001", "sprunget"), ("9999", "sprunget"), "tryk 1002", ("1002", "spaerret"), "tryk 2047", ("2047", "slettet"),
        "tryk 0101", ("0101", "slettet")]
    assert log[3][2] == "Varen kan ikke slettes, da der findes transaktioner!!!"
    assert [i for i, v in enumerate(sider.varer) if v["vgr"] == -1] == [21, 23]  # nabovaren med samme varenr. er urørt
    assert kopier[stoevle]["webshop"]["fritekst"] == "Lækker & varm" and kopier[stoevle]["varianter"][0][-1] == "5700000000000"
    assert kopier[stoevle]["felter"]["KATPARAM2"] == "2047 støvle" and kopier[creme]["varianter"] == []


def test_robot_stopper_sletning_hvis_varen_stadig_er_der(ddd):  # noqa: F811
    sider, robot = ddd
    sider.gem = False
    sider.varer[0]["datoer"] = sider.varer[1]["datoer"] = ["-"] * 4
    with pytest.raises(RobotFejl, match="findes stadig"):
        _koer(robot, [KatalogVare(4, 219, "1000", "sko 0"), KatalogVare(4, 219, "1001", "sko 1")])


def test_tilbage_gaar_et_skridt_op():
    from src.omraader import tilbage
    o = "/butiksdata/oprydning"
    assert [tilbage(o + s) for s in ("/webshop/koersel/3", "/webshop", "/produkter/2", "/produkter", "")] == [
        o + "/webshop", o, o + "/produkter", o, "/butiksdata"]
