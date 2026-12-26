import os
import time
from datetime import date, datetime, timedelta

import pytest

from src.butiksdata import livesalg
from src.butiksdata.livesalg import Livesalg, find_varer, tolk_trafik, tolk_transaktioner
from src.butiksdata.produkter import Produkter
from src.butiksdata.robot import LoginAfvist, LoginKraevet, RobotFejl
from src.butiksdata.tjeneste import DddHentning
from src.db import DK
from tests.test_butiksdata import ind, mapper  # noqa: F401
from tests.test_webshop_oprydning import FalskDdd, ddd  # noqa: F401

NU = datetime(2026, 12, 22, 12, 0, tzinfo=DK)
NAVNE = ["Seneste indlæsning", "Bruttoomsætning m/moms", "Rabat", "Retur", "Nettoomsætning m/moms", "Bruttoavance",
         "Bruttoavance %", "Antal ekspeditioner", "Antal gæster", "Hitrate", "Antal varer"]
VAERDIER = ["17:13", "37155,00", "-5406,00", "-3998,00", "27751,00", "11801,83", "49,92", "51", "\xa0", "\xa0", "76"]
RAEKKER = [["", "", "AB bolig HQ", "Liv & Stiil Randers", "I alt"]] + [
    [f"KEYFIGURE{i:03d}", n, "1,00", v, "2,00"] for i, (n, v) in enumerate(zip(NAVNE, VAERDIER), 1)]
SIDER = ["""Bonlinier Dato 22/12/2026
Tid 17:32 Liv & Stiil Randers 22/12/2026 - 22/12/2026
Side 1
Dato Tid Bonnr. Ekspedient Kasse Antal Rabat Kostpris Salgspris
22/12/2026 10:24 93539 E 1
67 b.young - 215 Skjorte 20820045 ito skjorte ja NOMAD FLOWERS 40 .......... 1 0,00 118,70 350,00
0 Lev. manuelt salg - 1 Gavekort gavekort ........ 1 0,00 0,00 500,00
Dankort (Betalingspost - type 601) ........ 850,00
""", """Bonlinier Dato 22/12/2026
22/12/2026 11:05 93540 E 1
67 b.young - 215 Skjorte 20820045 ito skjorte ja NOMAD FLOWERS 40 ....-1 0,00 -118,70 -350,00
4 Bubetti - 219 Dame Sko 2047 støvle m/spænde 38 .... 2 100,00 300,00 1.098,00
4 Bubetti - 219 Dame Sko 9999 helt ny sko ja SORT 38 .... 1 0,00 300,00 599,00
"""]


def v(edbnr, tekst, levnr=67, vgr=215, varenr="20820045", dessin="ito skjorte", web="ja", salg=35000, pid=1):
    return {"edbnr": edbnr, "produkt_id": pid, "tekst": tekst, "salg_oere": salg, "levnr": levnr, "vgr": vgr,
            "varenr": varenr, "dessin": dessin, "webshop": web}


def test_trafikanalysen_laeses_for_butikken():
    assert tolk_trafik(RAEKKER) == {"indlaest": "17:13", "brutto": 37155.0, "rabat": -5406.0, "retur": -3998.0, "netto": 27751.0,
                                    "ba": 11801.83, "ba_pct": 49.92, "eksp": 51, "varer": 76}
    with pytest.raises(RobotFejl, match="Randers"):
        tolk_trafik([["", "", "AB bolig HQ"]])
    byttet = [r[:] for r in RAEKKER]
    byttet[3][1] = "Retur"
    with pytest.raises(RobotFejl, match="hedder nu 'Retur'"):
        tolk_trafik(byttet)
    with pytest.raises(RobotFejl, match="mangler"):
        tolk_trafik(RAEKKER[:-1])


def test_transaktioner_parres_med_varerne():
    raa = tolk_transaktioner(SIDER)
    assert [(x["bon"], x["tid"], x["levnr"], x["antal"], x["beloeb"]) for x in raa] == [
        (93539, "10:24", 67, 1, 350.0), (93540, "11:05", 67, -1, -350.0), (93540, "11:05", 4, 2, 1098.0), (93540, "11:05", 4, 1, 599.0)]
    katalog = [v(1, "NOMAD FLOWERS/40"), v(2, "NOMAD FLOWERS/4"), v(3, "NOMAD FLOWERS/40", salg=20000),
               v(9, "38", 4, 219, "2047", "støvle m/spænde", "nej", 59900, 2)]  # flueben ændret, siden listen blev læst
    ud = find_varer(raa, katalog)
    assert [x["edbnr"] for x in ud] == [1, 1, 9, None]  # 3 er samme vare igen, men til en anden pris
    assert ud[0] == {"bon": 93539, "tid": "10:24", "antal": 1, "beloeb": 350.0, "levnr": 67, "edbnr": 1, "produkt_id": 1,
                     "varenr": "20820045", "tekst": "ito skjorte", "variant": "NOMAD FLOWERS/40"}
    assert "helt ny sko" in ud[3]["tekst"]


class Gem:
    def __init__(self):
        self.trafik, self.linjer = [], []

    def gem_trafik(self, tid, tal):
        self.trafik.append((tid, tal))

    def gem_linjer(self, dato, linjer):
        self.linjer.append((dato, linjer))


class Side:
    def wait_for_timeout(self, ms):
        pass


class FalskRobot:
    logget_ind = logget_af = True

    def __init__(self, sa):
        self.profil = sa  # findes: maskinen er sat op
        self.sa, self.fejl, self.sessioner, self.bestilt, self.lever, self.raekker = sa, None, 0, 0, True, RAEKKER

    def session(self, handlinger, faerdig, max_sekunder):
        self.sessioner += 1
        if self.fejl:
            raise self.fejl
        for h in handlinger:
            h(self, Side())

    def laes_trafikanalyse(self, page, d):
        return self.raekker

    def bestil_transaktioner(self, page, d):
        self.bestilt += 1
        if self.lever:
            udskrift(self.sa, f"P{self.bestilt}")


def udskrift(sa, navn, tid=None):
    (sa / "download" / f"{navn}.pdf").write_bytes(b"%PDF")
    os.utime(sa / "download" / f"{navn}.pdf", (time.time() + 1,) * 2)
    (sa / "script" / f"{navn}.SCR").write_text(f"1,{navn}.pdf, #\n2,udskrift, #\n3,Salgstransaktioner ({tid or datetime.now(DK):%d/%m/%Y-%H:%M}), #\n",
                                               encoding="latin-1")


@pytest.fixture
def live(ind, mapper, monkeypatch):  # noqa: F811
    monkeypatch.setattr(livesalg, "PDF_SEKUNDER", 0)
    monkeypatch.setattr(livesalg, "laes_pdf", lambda data: tolk_transaktioner(SIDER))
    h = DddHentning(ind)
    h.saet_robot(True)
    return Livesalg(h, Produkter(ind.data_dir), lambda gem=Gem(): gem, FalskRobot(mapper[0]))


def test_hentes_hvert_femte_minut_og_kun_egne_udskrifter_slettes(live, mapper):  # noqa: F811
    sa, robot = mapper[0], live.robot
    udskrift(sa, "P900", datetime.now(DK) - timedelta(minutes=8))  # Brians egen
    assert not live.tik(NU.replace(hour=8, minute=59)) and not live.tik(NU.replace(hour=18, minute=31))
    assert live.tik(NU) and not live.tik(NU + timedelta(minutes=4))
    assert live.gem().trafik[0][0] == NU and live.gem().trafik[0][1]["netto"] == 27751.0
    assert live.gem().linjer[0][0] == date(2026, 12, 22) and len(live.gem().linjer[0][1]) == 4
    assert [p.name for p in (sa / "download").iterdir()] == ["P900.pdf"] and [p.name for p in (sa / "script").iterdir()] == ["P900.SCR"]
    assert live.tik(NU + timedelta(minutes=5)) and robot.bestilt == 1  # intet nyt salg: ingen ny udskrift
    robot.raekker = [r[:] for r in RAEKKER]
    robot.raekker[8][3] = "52"
    assert live.tik(NU + timedelta(minutes=10)) and robot.bestilt == 2 and len(live.gem().linjer) == 2


def test_maskinen_er_ledig_naar_butikken_er_lukket(live, monkeypatch):  # noqa: F811
    assert [live.ledig(NU.replace(hour=h, minute=m)) for h, m in ((21, 59), (22, 0), (3, 0), (8, 44), (8, 45), (12, 0))] == [False, True, True, True, False, False]
    live.ddd.saet_robot(False)
    assert not live.ledig(NU.replace(hour=23))


def test_paa_pause_hentes_intet_og_maskinen_hjaelper_hele_dagen(live, monkeypatch, capsys):  # noqa: F811
    from scripts import oprydning
    monkeypatch.setattr(oprydning, "hent_indstillinger", lambda: live.ddd.ind)
    monkeypatch.setattr(live.ddd, "hent", lambda **k: pytest.fail("dagsrapporten hentes under pausen"))
    slut = datetime.now(DK).replace(hour=10, minute=0, second=0, microsecond=0) + timedelta(days=2)
    assert oprydning.main(["salgspause", "--til", "i morgen"]) == 1 and live.ddd.salgspause() is None
    assert oprydning.main(["salgspause", "--til", f"{slut:%d-%m-%Y %H:%M}"]) == 0 and "på pause til" in capsys.readouterr().out
    assert live.ddd.status()["salgspause"] == slut
    dag = slut - timedelta(days=1)
    assert not live.tik(dag.replace(hour=12)) and live.ledig(dag.replace(hour=12)) and live.robot.sessioner == 0
    live.ddd.tik(dag.replace(hour=12))
    assert [live.ledig(slut - timedelta(minutes=m)) for m in (16, 15, 0)] == [True, False, False]
    assert not live.tik(slut - timedelta(minutes=1)) and live.tik(slut)
    assert live.ddd.salgspause(slut) is None
    assert oprydning.main(["salgspause", "--til", "nu"]) == 0 and live.ddd.status()["salgspause"] is None


def test_en_forsinket_udskrift_hentes_i_stedet_for_en_ny(live, mapper):  # noqa: F811
    robot = live.robot
    robot.lever = False
    assert live.tik(NU) and len(live.gem().trafik) == 1 and not live.gem().linjer
    assert live.tik(NU + timedelta(minutes=5)) and robot.bestilt == 1  # nøgletallene kommer stadig
    udskrift(mapper[0], "P77")
    assert live.tik(NU + timedelta(minutes=30)) and robot.bestilt == 1 and len(live.gem().linjer) == 1
    assert not list((mapper[0] / "download").iterdir())


def test_to_udskrifter_paa_samme_tid_slettes_ikke(live, mapper):  # noqa: F811
    live.robot.lever = False
    live.tik(NU)
    udskrift(mapper[0], "P1")
    udskrift(mapper[0], "P2")
    assert live.tik(NU + timedelta(minutes=30)) and live.gem().linjer and len(list((mapper[0] / "download").iterdir())) == 2


def test_koerer_samtidig_med_andre_job_men_kun_naar_den_er_sat_op(live, tmp_path):
    from src.butiksdata.robot import PROFIL_LAAS
    live.ddd.saet_robot(False)
    assert not live.tik(NU)
    live.ddd.saet_robot(True)
    profil, live.robot.profil = live.robot.profil, tmp_path / "findes-ikke"
    assert not live.tik(NU) and live.robot.sessioner == 0
    live.robot.profil = profil
    with live.ddd.laas, PROFIL_LAAS:
        assert live.tik(NU)
    rigtig = Livesalg(live.ddd, live.produkter, live.gem).robot
    assert rigtig.laas is not PROFIL_LAAS and rigtig.url == "https://se.dddbackoffice.com"
    assert rigtig.profil.name == "ddd-chrome-live" and rigtig.profil != live.ddd.robot.profil
    live.robot.logget_af = False
    assert live.tik(NU + timedelta(minutes=5)) and live.naeste == NU + timedelta(minutes=25) and live.ddd.maa_arbejde()


def test_afvist_login_rammer_ikke_de_andre_job(live):
    robot = live.robot
    robot.fejl = LoginAfvist("afvist")
    t = [NU, NU + timedelta(minutes=30), NU + timedelta(minutes=60)]
    for tid in t:
        assert not live.tik(tid) and not live.tik(tid + timedelta(minutes=29))
    assert robot.sessioner == 3 and not live.tik(NU + timedelta(hours=5)) and robot.sessioner == 3
    assert live.ddd.maa_arbejde() and live.bd.indstilling("login_afvist") == "" and live.bd.indstilling("sidste_fejl") == ""
    robot.fejl = None
    assert live.tik(NU + timedelta(days=1))
    robot.fejl = LoginKraevet("Kør ddd_opsaet.bat igen.")
    assert not live.tik(NU + timedelta(days=1, minutes=5)) and live.naeste.date() == date(2026, 12, 24) and live.ddd.maa_arbejde()
    assert "ddd_opsaet.bat live" in live.bd.koersler(1)[0]["besked"]


def test_fejl_i_ddd_venter_laengere_og_laengere(live):
    live.robot.fejl = RobotFejl("siden kom ikke")
    assert not live.tik(NU) and live.naeste == NU + timedelta(minutes=10)
    assert not live.tik(NU + timedelta(minutes=10)) and live.naeste == NU + timedelta(minutes=30)
    assert live.ddd.maa_arbejde() and live.bd.indstilling("sidste_fejl") == ""


class SalgDdd(FalskDdd):
    ordre = None

    def side(self, sti, q):
        def punkt(navn, maal):
            return f"<div><a href=# onclick=\"parent.frames['UPPER'].location='{maal}'\">{navn}</a></div>"
        if sti == "/":
            return "<frameset cols='30%,70%'><frame name=Menubar src=/menu><frame name=UPPER src=/tom></frameset>"
        if sti == "/menu":
            def gruppe(navn, indhold):
                return f"<b onclick=\"document.querySelectorAll('section').forEach(p => p.hidden = p.id != '{navn}')\">{navn}</b><section id={navn} hidden>{indhold}</section>"
            return (gruppe("Udskrifter", punkt("Finansrapport", "/forkert") + punkt("Trafikanalyse", "/forkert")
                           + punkt("Udskriv transaktioner", "/forkert") + punkt("Transaktioner", "/transform"))
                    + gruppe("Opslag", punkt("Trafikanalyse", "/trafform")) + "<a href=#>Logout</a>")
        ok = "<a href=# id=submitbutton onclick=\"document.forms[0].submit()\">OK</a></form>"
        if sti == "/trafform":
            return "<form action=/traf><input name=DATEFROM value='01/01/2020'>" + ok
        if sti == "/traf":
            assert q["DATEFROM"] == ["22/12/2026"]
            return "<table id=tableData>" + "".join(f"<tr id='{r[0]}'>" + "".join(f"<td>{c}</td>" for c in r[1:]) + "</tr>" for r in RAEKKER) + "</table>"
        if sti == "/transform":
            return ("<form action=/trans><input name=INDATE value='22/12/2026'><input name=TODATE value='x'><select name=LISTBUTIK><option value=125001>R</select>"
                    "<input type=radio name=PRINTTYPE value=1 checked><input type=radio name=PRINTTYPE value=2>" + ok)
        if sti == "/trans":
            SalgDdd.ordre = {k: x[0] for k, x in q.items()}
        return "tom"


def test_robotten_i_en_rigtig_browser(ddd, monkeypatch):  # noqa: F811
    sider, robot = ddd
    monkeypatch.setattr(sider, "side", SalgDdd().side)
    ud = {}
    dag = date(2026, 12, 22)

    def runde(r, page):
        ud["tal"] = tolk_trafik(r.laes_trafikanalyse(page, dag))
        r.bestil_transaktioner(page, dag)
        page.wait_for_timeout(500)
    from src.butiksdata.robot import DddRobot
    DddRobot.session(robot, [runde], lambda: True, 0)
    assert ud["tal"]["eksp"] == 51 and robot.logget_af
    assert SalgDdd.ordre == {"INDATE": "22/12/2026", "TODATE": "22/12/2026", "LISTBUTIK": "125001", "PRINTTYPE": "1"}


def test_billeder_til_dagens_varer(tmp_path):
    p = Produkter(tmp_path)
    with p.db.forbindelse() as c:
        for pid in (1, 2, 3):
            c.execute("INSERT INTO produkt (id, levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set) VALUES (?,4,7,?,'d','ja','','')", (pid, str(pid)))
        c.executemany("INSERT INTO variant (edbnr, produkt_id, nr, tekst, kost_oere, salg_oere, antal) VALUES (?,?,0,'x',0,0,1)",
                      [(11, 1), (12, 1), (13, 1), (21, 2), (31, 3)])
        c.executemany("INSERT INTO sumo_vare (id, titel, aktiv, billede) VALUES (?,'t',1,?)", [(500, 1), (501, 0), (502, 1)])
        c.executemany("INSERT INTO sumo_variant (edbnr, sumo_id) VALUES (?,?)", [(11, 500), (12, 501), (21, 502)])
        c.execute("INSERT INTO eget_billede (id, fil, bredde, hoejde, orden, tid) VALUES (8,'f',1,1,0,'')")
        c.execute("INSERT INTO eget_billede_variant VALUES (8, 12)")
    url = "/butiksdata/produkter/billede/"
    assert p.billed_urler([11, 12, 13, 21, 31, None, 999]) == {11: url + "500", 12: url + "e8", 13: url + "e8", 21: url + "502"}
    assert {x["edbnr"] for x in p.varianter_hos({4})} == {11, 12, 13, 21, 31}
