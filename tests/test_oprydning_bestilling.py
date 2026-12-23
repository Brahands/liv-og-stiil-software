"""Oprydning hos hele leverandører, bestilt med scriptet og udført af appen."""
from datetime import date

import pytest

from scripts import oprydning as script
from src.butiksdata.oprydning_bestilling import Bestillinger
from src.butiksdata.produkter import INTET, STILLE, UDSOLGT, Produkter
from src.butiksdata.robot import LoginKraevet, RobotFejl
from src.butiksdata.varemodtagelse import Varemodtagelser
from src.butiksdata.webshop_oprydning import OprydningFejl, WebshopOprydning
from src.butiksdata.webshop_robot import Bevaegelser, Flueben, KatalogVare
from src.db import nu
from src.integrationer.sumoshop import ServerFejl
from tests.test_webshop_oprydning import INGEN_RETTELSER, FalskRobot, katalog, uden_pause, vent  # noqa: F401


@pytest.fixture
def b(tmp_path):
    w = WebshopOprydning(tmp_path, FalskRobot(), Produkter(tmp_path))
    katalog(w.produkter)
    return Bestillinger(tmp_path, w.produkter, w, lambda: True)


def tik(b, antal=1):
    for _ in range(antal):
        b.tik()
        vent(b.oprydning)


def vare(n):
    return KatalogVare(4, 219, str(n), f"sko {n}")


def handlet(lager=0):
    return Bevaegelser(lager, date(2019, 1, 1), date(2019, 1, 1), nu().date(), nu().date(), INGEN_RETTELSER)


def test_proeve_tilbage_og_saa_resten(b):
    robot = b.oprydning.robot
    foer = {v: f.som_dict() for v, f in robot.ddd.items()}
    robot.opslag[vare(5)] = handlet()         # solgt i dag, 0 på lager
    robot.opslag[vare(6)] = handlet(lager=2)  # på lager i DDD, selv om varelisten siger 0
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b)
    assert b.seneste()["status"] == "proeve" and sum(not f.i_webshop for f in robot.ddd.values()) == 1
    tik(b)
    assert b.seneste()["status"] == "tilbage" and {v: f.som_dict() for v, f in robot.ddd.items()} == foer
    tik(b)
    assert b.seneste()["status"] == "alt"
    tik(b)
    s = b.seneste()
    assert s["status"] == "faerdig" and s["besked"] == "59 varer er fjernet fra webshoppen. 1 blev sprunget over."
    assert [v for v, f in robot.ddd.items() if f.i_webshop] == [vare(6)]
    job = b.oprydning.koersel(s["job"][-1])
    assert job["godkendt_af"] == "Brian" and b.oprydning.kopifil(job["id"]).exists()
    tik(b, 3)
    assert b.seneste() == s  # og så ikke mere


def test_hele_leverandoeren_ud_ogsaa_det_paa_lager_og_kun_den(b, monkeypatch):
    from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
    andre = KatalogVare(5, 219, "900", "anden sko")
    b.oprydning.robot.ddd[andre] = Flueben(True, "tekst", False, [["SORT", "36", True]])
    b.produkter.indlaes(Vareliste(date(2026, 12, 23), [
        ListeVare(4, 219, "5", "sko 5", "ja", [ListeVariant(1010, "SORT/36", 5000, 15000, 3), ListeVariant(1011, "SORT/37", 5000, 15000, 0)]),
        ListeVare(5, 219, "900", "anden sko", "ja", [ListeVariant(9000, "SORT/36", 5000, 15000, 0)])]))
    monkeypatch.setattr(b.oprydning.robot, "slaa_op", lambda *a: pytest.fail("lageret er ligegyldigt her"))
    n = b.antal([4], INTET)[4]
    assert n == b.antal([4], UDSOLGT)[4] + 1
    b.bestil({4: "Bubetti"}, INTET, n, "Brian")
    tik(b, 4)
    assert b.seneste()["status"] == "faerdig"
    valgt = {v["varenr"] for v in b.oprydning.koersel(b.seneste()["job"][-1])["varer"]}
    assert b.oprydning.koersel(b.seneste()["job"][-1])["varer"][-1]["varenr"] == "5" and len(valgt) == n  # på lager til sidst
    assert not b.oprydning.robot.ddd[vare(5)].i_webshop and b.oprydning.robot.ddd[andre].i_webshop


def test_vare_sumoshop_fejler_paa_springes_over(b, monkeypatch):
    class Sumo:
        klar, fejler = True, {1}

        def vare(self, i):
            if i in self.fejler:
                raise ServerFejl("Webshoppen svarede 500.")
            return {"id": i, "title": f"vare {i}"}

        def billedsti(self, i):
            return ""
    b.oprydning.sumo = Sumo()
    monkeypatch.setattr(b.produkter, "sumo_varer", lambda pid: [pid])
    pid = b.produkter.liste(4)[3]["id"]
    b.oprydning.sumo.fejler = {pid}
    b.bestil({4: "Bubetti"}, INTET, 60, "Brian")
    tik(b, 6)
    assert b.seneste()["besked"] == "59 varer er fjernet fra webshoppen. 1 blev sprunget over."
    assert sum(f.i_webshop for f in b.oprydning.robot.ddd.values()) == 1


def test_krav_stille_gaelder_de_13_maaneder(b):
    b.oprydning.robot.opslag[vare(5)] = handlet()
    b.bestil({4: "Bubetti"}, STILLE, 60, "Brian")
    tik(b, 4)
    assert b.seneste()["status"] == "faerdig" and b.oprydning.robot.ddd[vare(5)].i_webshop


def test_varer_uden_flueben_bruges_ikke_som_proeve(b):
    for v in (vare(0), vare(1), vare(10)):  # de første i rækkefølgen
        b.oprydning.robot.ddd[v] = Flueben(False, "tekst", False, [["SORT", "36", False], ["SORT", "37", False]])
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b, 4)
    assert b.seneste()["status"] == "proeve" and len(b.seneste()["job"]) == 4
    tik(b, 3)
    assert b.seneste()["besked"] == "57 varer er fjernet fra webshoppen. 3 havde intet flueben."


def test_stopper_naar_proeven_ikke_kan_laegges_tilbage(b, monkeypatch):
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b)
    monkeypatch.setattr(b.oprydning.robot, "saet_flueben", lambda *a: (_ for _ in ()).throw(RobotFejl("DDD gemte ikke")))
    tik(b, 4)
    s = b.seneste()
    assert s["status"] == "stoppet" and "DDD gemte ikke" in s["besked"] and len(s["job"]) == 1


def test_stopper_ved_afvigelse_i_det_store_job(b):
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b, 2)
    b.oprydning.robot.fejl_ved = vare(30)
    tik(b, 4)
    s = b.seneste()
    assert s["status"] == "stoppet" and "1 er usikre" in s["besked"] and len(s["job"]) == 2


def test_afvist_login_foer_det_store_job(b, monkeypatch):
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b, 2)
    rigtig = b.oprydning.robot.laes_flueben
    monkeypatch.setattr(b.oprydning.robot, "laes_flueben", lambda *a, **k: (_ for _ in ()).throw(LoginKraevet("optaget")))
    tik(b, 2)
    assert b.seneste()["status"] == "alt"
    monkeypatch.setattr(b.oprydning.robot, "laes_flueben", rigtig)
    tik(b, 2)
    assert b.seneste()["status"] == "faerdig"


def test_fortsaetter_efter_genstart(b, tmp_path):
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b, 3)
    kid = b.seneste()["job"][-1]
    with b.oprydning.db.forbindelse() as c:  # som om appen blev genstartet, mens vare 10 var i gang
        c.execute("UPDATE koersel SET status='koerer' WHERE id=?", (kid,))
        c.execute("UPDATE koersel_vare SET status='i_gang' WHERE koersel_id=? AND varenr='10'", (kid,))
        c.execute("UPDATE koersel_vare SET status='valgt' WHERE koersel_id=? AND varenr IN ('11','12')", (kid,))
    with b.produkter.db.forbindelse() as c:
        c.execute("UPDATE produkt SET web='ja' WHERE varenr IN ('10','11','12')")
    b.oprydning = WebshopOprydning(tmp_path, b.oprydning.robot, b.produkter)
    tik(b, 2)
    s = b.seneste()
    assert s["status"] == "faerdig" and "1 er usikre" in s["besked"]
    assert [v["varenr"] for v in b.oprydning.koersel(s["job"][-1])["varer"]] == ["11", "12"]


def test_stop_med_scriptet(b, tmp_path):
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    assert Bestillinger(tmp_path, b.produkter).stop() and not b.stop()
    tik(b, 2)
    assert b.seneste()["job"] == [] and all(f.i_webshop for f in b.oprydning.robot.ddd.values())


def test_antal_skal_passe_og_kun_en_ad_gangen(b):
    with pytest.raises(OprydningFejl, match="60 varer"):
        b.bestil({4: "Bubetti"}, UDSOLGT, 59, "Brian")
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    with pytest.raises(OprydningFejl, match="allerede"):
        b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")


def test_intet_sker_naar_ddd_ikke_maa_bruges(b):
    b.klar = lambda: False
    b.bestil({4: "Bubetti"}, UDSOLGT, 60, "Brian")
    tik(b, 3)
    assert b.seneste()["status"] == "venter"


def test_scriptet(b, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(script, "hent_indstillinger", lambda: type("I", (), {"data_dir": tmp_path}))
    Varemodtagelser(tmp_path).gem_leverandoerer([(4, "Bubetti"), (5, "Anden")])
    assert script.main(["find", "bub"]) == 0 and "4: Bubetti. 60 varer, 60 med 0" in capsys.readouterr().out
    assert script.main(["vis", "4", "--krav", "udsolgt"]) == 0 and b.seneste() is None
    assert script.main(["bestil", "4", "--krav", "udsolgt", "--af", "Brian"]) == 1  # uden antal
    assert script.main(["bestil", "99", "--antal", "60", "--af", "Brian"]) == 1 and b.seneste() is None
    assert script.main(["bestil", "4", "--krav", "udsolgt", "--antal", "60", "--af", "Brian"]) == 0
    assert b.seneste()["levnavn"] == "Bubetti" and b.seneste()["krav"] == UDSOLGT
    assert script.main(["status"]) == 0 and "venter: Bubetti" in capsys.readouterr().out
