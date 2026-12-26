"""Webshop-oprydning mod en efterligning af DDD's sider: frames, 15-varers grænsen og de to ekstra vinduer."""
import html
import json
import os
import re
import threading
import time
from dataclasses import replace
from datetime import date, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlparse

import pytest


from src.butiksdata.produkter import Produkter, bevaegelser, nylig_handel
from src.butiksdata.robot import RobotFejl, SideFejl
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.butiksdata.webshop_oprydning import ALLE, OprydningFejl, WebshopOprydning
from src.butiksdata.webshop_robot import Bevaegelser, Flueben, IkkeLaestFejl, KatalogVare, WebshopRobot
from src.config import hent_indstillinger
from src.db import nu


@pytest.fixture(autouse=True)
def uden_pause(monkeypatch):
    monkeypatch.setattr("src.butiksdata.webshop_oprydning.PAUSE", 0)


# ---------- appens regler, uden browser ----------
INGEN_RETTELSER = {"bevaegelser": {"Korrektion manuel": {"År til dato": ["0", "0,00"]}}}


class FalskRobot:
    def __init__(self):
        self.ddd = {KatalogVare(4, 219, str(n), f"sko {n}"): Flueben(True, "tekst", False, [["SORT", "36", True],
                    ["SORT", "37", False]]) for n in range(60)}
        self.fejl_ved = None
        self.opslag = {}  # vare -> Bevaegelser; ellers udsolgt og sidst solgt i 2020

    def slaa_op(self, varer, modtag, fejl):
        for v in varer:
            b = self.opslag.get(v, Bevaegelser(0, date(2019, 1, 1), date(2019, 1, 1), date(2019, 2, 1), date(2020, 1, 1), INGEN_RETTELSER))
            modtag(v, b) if b else fejl(v, "kunne ikke læses")

    def laes_flueben(self, varer, modtag, fejl=None, modtag_ean=None):
        for v in varer:
            modtag(v, Flueben.fra_dict(self.ddd[v].som_dict()))

    def saet_flueben(self, opgaver, foer, efter, sprunget=None):
        for v, forventet, maal in opgaver:
            if forventet is not None and self.ddd[v] not in (forventet, maal):
                raise RobotFejl("ændret siden kopien")
            foer(v)
            if v == self.fejl_ved:
                self.ddd[v] = Flueben(True, "tekst", False, [["SORT", "36", False], ["SORT", "37", False]])
                raise RobotFejl("DDD gemte ikke")
            self.ddd[v] = Flueben.fra_dict(maal.som_dict())
            efter(v)


def vent(w):
    for _ in range(200):
        if not w.koerer:
            return
        time.sleep(0.02)
    raise AssertionError("robotten blev ikke færdig")


def katalog(p):
    p.indlaes(Vareliste(date(2026, 12, 22), [ListeVare(4, 219, str(n), f"sko {n}", "ja", [
        ListeVariant(1000 + 2 * n + i, f"SORT/{s}", 5000, 15000, 0) for i, s in enumerate(("36", "37"))]) for n in range(60)]))


@pytest.fixture
def w(tmp_path):
    w = WebshopOprydning(tmp_path, FalskRobot(), Produkter(tmp_path))
    katalog(w.produkter)
    return w


def koer(w, antal):
    kid = w.proev(4, "Bubetti", [v["id"] for v in w.varer(4) if v["sidst"] != "fjernet" and v["web"] != "nej"][:antal], "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "klar"
    w.godkend(kid, antal, "Brian")
    vent(w)
    return kid


def laas_op(w):
    kid = koer(w, 1)
    w.fortryd(kid, "Brian")
    vent(w)


def test_proevekoersel_aendrer_intet_og_gemmer_kopi(w):
    foer = {v: f.som_dict() for v, f in w.robot.ddd.items()}
    kid = w.proev(4, "Bubetti", [w.varer(4)[0]["id"]], "Brian")
    vent(w)
    assert {v: f.som_dict() for v, f in w.robot.ddd.items()} == foer
    kopi = json.loads(w.kopifil(kid).read_text(encoding="utf-8"))
    assert kopi["varer"][0]["flueben"]["varianter"] == [["SORT", "36", True], ["SORT", "37", False]]


def test_fjern_og_fortryd_er_praecis(w):
    kid = koer(w, 1)
    vare = w._som_vare(w.koersel(kid)["varer"][0])
    assert not w.robot.ddd[vare].i_webshop and w.robot.ddd[vare].fritekst == "tekst"
    w.fortryd(kid, "Brian")
    vent(w)
    assert w.robot.ddd[vare] == Flueben(True, "tekst", False, [["SORT", "36", True], ["SORT", "37", False]])


def test_foerste_vare_laaser_op_for_resten(w):
    ids = [v["id"] for v in w.varer(4)]
    with pytest.raises(OprydningFejl, match="første gang"):
        w.proev(4, "Bubetti", ids[:2], "Brian")
    koer(w, 1)
    assert w.loft() == ALLE
    koer(w, 25)
    assert sum(not f.i_webshop for f in w.robot.ddd.values()) == 26


def test_flere_leverandoerer_i_store_hold(w):
    """Ét job på tværs af leverandører: ulæste varer læses, dem uden flueben røres ikke, og en ulæselig vare springes over."""
    laas_op(w)
    w.produkter.indlaes(Vareliste(date(2026, 12, 23), [ListeVare(7, 219, str(n), f"kjole {n}", "", [
        ListeVariant(5000 + n, "SORT/36", 1, 2, int(n == 11))]) for n in range(12)]))
    for n in range(12):
        w.robot.ddd[KatalogVare(7, 219, str(n), f"kjole {n}")] = Flueben(n % 2 == 0, "", False, [["SORT", "36", n % 2 == 0]])
    w.robot.ddd[KatalogVare(7, 219, "3", "kjole 3")] = Flueben(True, "", False, [["HVID", "36", True]])  # andre varianter
    ids = [v["id"] for v in w.produkter.til_oprydning([4, 7])]
    assert len(ids) == 71 and not {v["levnr"] for v in w.produkter.til_oprydning([7])} - {7}
    foer = {v: f.som_dict() for v, f in w.robot.ddd.items()}
    kid = w.ryd_op(0, "2 leverandører", ids, 71, "Brian")
    vent(w)
    k = w.koersel(kid)
    antal = {s: sum(v["status"] == s for v in k["varer"]) for s in ("fjernet", "uden", "sprunget")}
    assert k["status"] == "faerdig" and antal == {"fjernet": 66, "uden": 4, "sprunget": 1}
    assert w.robot.ddd[KatalogVare(7, 219, "3", "kjole 3")].i_webshop
    assert len(json.loads(w.kopifil(kid).read_text(encoding="utf-8"))["varer"]) == 70
    assert [v["levnr"] for v in w.produkter.til_oprydning([4, 7])] == [7]  # kun den oversprungne er tilbage
    w.fortryd(kid, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fortrudt" and {v: f.som_dict() for v, f in w.robot.ddd.items()} == foer


def test_kun_varer_uden_lager_og_handel_i_13_maaneder(w):
    """Brian 22-12-2026: har der været bare ét stykke på lager inden for 13 måneder, bliver fluebenet stående."""
    laas_op(w)
    gammel, nylig = date(2019, 1, 1), nu().date() - timedelta(days=380)
    tal = lambda a: {"bevaegelser": {"Korrektion manuel": {"År til dato": [a, "0,00"]}}}  # noqa: E731
    opslag = [Bevaegelser(1, gammel, gammel, gammel, gammel), Bevaegelser(0, gammel, gammel, gammel, nylig), Bevaegelser(0, gammel, nylig, None, None),
              Bevaegelser(0, None, None, None, None), Bevaegelser(0, gammel, gammel, gammel, gammel, tal("-1")), None,
              Bevaegelser(0, gammel, gammel, gammel, gammel, tal("0")), Bevaegelser(0, gammel, gammel, gammel, nu().date() - timedelta(days=400), tal(""))]
    ids = [next(v["id"] for v in w.varer(4) if v["varenr"] == str(n)) for n in range(8)]
    w.robot.opslag = {KatalogVare(4, 219, str(n), f"sko {n}"): b for n, b in enumerate(opslag)}
    kid = w.ryd_op(4, "Bubetti", ids, 8, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert [v["status"] for v in k["varer"]] == ["sprunget"] * 6 + ["fjernet"] * 2, [v["note"] for v in k["varer"]]
    assert [f.i_webshop for f in list(w.robot.ddd.values())[:8]] == [True] * 6 + [False] * 2
    assert "1 på lager" in k["varer"][0]["note"] and "solgt" in k["varer"][1]["note"] and "købt hjem" in k["varer"][2]["note"]
    tilbage = {v["id"] for v in w.produkter.til_oprydning([4])}
    assert not tilbage & set(ids[:3]) and set(ids[3:6]) <= tilbage  # kendt handel kommer ikke på listen igen


def test_reglen_gaelder_ogsaa_ved_godkendelse_af_en_gammel_proeve(w):
    vare = w.varer(4)[0]
    kid = w.proev(4, "Bubetti", [vare["id"]], "Brian")
    vent(w)
    w.robot.opslag = {KatalogVare(4, 219, vare["varenr"], vare["dessin"]): Bevaegelser(5, *[date(2019, 1, 1)] * 4, INGEN_RETTELSER)}
    w.godkend(kid, 1, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fejl" and "5 på lager" in w.koersel(kid)["besked"] and all(f.i_webshop for f in w.robot.ddd.values())
    # Brian 23-12-2026: 0 på lager og gammelt sidste køb og salg er nok, også når rettelserne ikke kan læses
    assert not nylig_handel(Bevaegelser(0, *[date(2019, 1, 1)] * 4)) and not nylig_handel(Bevaegelser(0, *[date(2019, 1, 1)] * 4, {"bevaegelser": {"Køb": {}}}))
    assert nylig_handel(Bevaegelser(0, *[None] * 4))


def test_webshopteksten_foelger_med_til_robotten(w):
    with w.produkter.db.forbindelse() as c:
        c.execute("UPDATE produkt SET webshop='4 kanter' WHERE varenr='0'")
    set_af_robot, laes = [], w.robot.laes_flueben
    w.robot.laes_flueben = lambda varer, *a: (set_af_robot.extend(varer), laes(varer, *a))[1]
    for nr in ("0", "1"):
        w.proev(4, "Bubetti", [next(v["id"] for v in w.varer(4) if v["varenr"] == nr)], "Brian")
        vent(w)
    assert [v.web for v in set_af_robot] == ["4 kanter", ""]


def test_vare_ddd_ikke_viser_standser_ikke_jobbet(w):
    laas_op(w)
    ids, skriv = [v["id"] for v in w.varer(4)][:12], w.robot.saet_flueben

    def saet(opgaver, foer, efter, sprunget=None):
        if sprunget and len(opgaver) > 2:
            foer(opgaver[0][0])
            sprunget(opgaver.pop(0)[0], "DDD viser 0 varer")
        skriv(opgaver, foer, efter)
    w.robot.saet_flueben = saet
    kid = w.ryd_op(4, "Bubetti", ids, 12, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "faerdig" and sorted(v["status"] for v in k["varer"]) == ["fjernet"] * 11 + ["sprunget"]


def test_job_kan_stoppes_og_vare_paa_lager_igen_roeres_ikke(w):
    laas_op(w)
    ids = [v["id"] for v in w.varer(4)][:30]
    skriv = w.robot.saet_flueben
    kald = []

    def saet(opgaver, foer, efter, sprunget=None):
        kald.append(1)
        if len(kald) == 1:  # en vare i næste hold kommer på lager
            with w.produkter.db.forbindelse() as c:
                c.execute("UPDATE variant SET antal=2 WHERE produkt_id=?", (ids[12],))
        skriv(opgaver, foer, efter)
        if len(kald) == 2:
            w.bed_om_stop(w.aktiv()["id"])
    w.robot.saet_flueben = saet
    kid = w.ryd_op(4, "Bubetti", ids, 30, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "stoppet" and "Du stoppede jobbet. 19 varer" in k["besked"] and k["kan_tilbage"]
    assert k["varer"][12]["status"] == "sprunget" and "på lager igen" in k["varer"][12]["note"]
    assert {v["status"] for v in k["varer"][20:]} == {"valgt"}
    with pytest.raises(OprydningFejl):
        w.bed_om_stop(kid)


def test_afvist_login_proeves_igen_midt_i_et_job(w, monkeypatch):
    from src.butiksdata.robot import LoginKraevet
    monkeypatch.setattr("src.butiksdata.webshop_oprydning.LOGIN_PAUSE", 0)
    laas_op(w)
    laes, kald = w.robot.laes_flueben, []

    def afvis(*a, **k):
        kald.append(1)
        if len(kald) in fejl:
            raise LoginKraevet("DDD afviste brugerloginet.")
        laes(*a, **k)
    w.robot.laes_flueben = afvis
    ids = [v["id"] for v in w.varer(4)]
    fejl = {2}
    kid = w.ryd_op(4, "Bubetti", ids[:15], 15, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "faerdig" and len(kald) == 3
    kald.clear()
    fejl = {1}  # ved jobbets start får Brian besked med det samme
    kid = w.ryd_op(4, "Bubetti", ids[15:20], 5, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fejl" and len(kald) == 1 and "Intet er ændret" in w.koersel(kid)["besked"]


def _to_robotter(w, monkeypatch):
    """Begge robotter ser det samme DDD og er lidt langsomme, så de når at dele arbejdet."""
    monkeypatch.setattr("src.butiksdata.webshop_oprydning.HJAELP_KIG", 0.01)
    hjaelper, brugt = FalskRobot(), {"her": [], "hjaelper": []}
    hjaelper.ddd = w.robot.ddd
    for navn, robot in (("her", w.robot), ("hjaelper", hjaelper)):
        def laes(varer, modtag, fejl=None, modtag_ean=None, navn=navn, laes=robot.laes_flueben):
            time.sleep(0.05)
            brugt[navn] += varer
            laes(varer, modtag, fejl, modtag_ean)
        robot.laes_flueben = laes
    w.natrobot, w.natrobot_klar = hjaelper, lambda: True
    return hjaelper, brugt


def test_to_robotter_deler_jobbet_om_natten(w, monkeypatch):
    laas_op(w)
    hjaelper, brugt = _to_robotter(w, monkeypatch)
    meldt = []
    w.efter_session = lambda robot, fejl: meldt.append(robot)
    foer = {v: f.som_dict() for v, f in w.robot.ddd.items()}
    kid = w.ryd_op(4, "Bubetti", [v["id"] for v in w.varer(4)], 60, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "faerdig" and not any(f.i_webshop for f in w.robot.ddd.values())
    assert len(brugt["her"]) >= 10 and len(brugt["hjaelper"]) >= 10 and len(set(brugt["her"] + brugt["hjaelper"])) == 60
    assert len(brugt["her"] + brugt["hjaelper"]) == 60 and hjaelper not in meldt
    assert len(json.loads(w.kopifil(kid).read_text(encoding="utf-8"))["varer"]) == 60
    w.fortryd(kid, "Brian")
    vent(w)
    assert {v: f.som_dict() for v, f in w.robot.ddd.items()} == foer
    # Nattens læsning deles også
    brugt["her"].clear(), brugt["hjaelper"].clear()
    w.laes_status(w.varer(4)[:20])
    vent(w)
    assert (len(brugt["her"]), len(brugt["hjaelper"])) == (10, 10) and "20 varer" in w.status_besked


def test_hjaelperens_fejl(w, monkeypatch):
    from src.butiksdata.robot import LoginKraevet
    monkeypatch.setattr("src.butiksdata.webshop_oprydning.LOGIN_PAUSE", 0.01)
    laas_op(w)
    hjaelper, brugt = _to_robotter(w, monkeypatch)

    def afvis(*a, **k):
        raise LoginKraevet("DDD afviste brugerloginet.")
    laes, hjaelper.laes_flueben = hjaelper.laes_flueben, afvis
    ids = [v["id"] for v in w.varer(4)]
    kid = w.ryd_op(4, "Bubetti", ids[:30], 30, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "faerdig" and len(brugt["her"]) == 30  # et afvist login standser ikke jobbet
    # Men en afvigelse hos hjælperen standser begge
    hjaelper.laes_flueben = laes

    def afvigelse(opgaver, foer, efter, sprunget=None):
        foer(opgaver[0][0])
        raise RobotFejl("DDD gemte ikke")
    hjaelper.saet_flueben = afvigelse
    kid = w.ryd_op(4, "Bubetti", ids[30:], 30, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "stoppet" and "DDD gemte ikke" in k["besked"] and "1 vare er usikker" in k["besked"] and k["kan_tilbage"]


def test_gammel_database_faar_leverandoer_paa_varerne(tmp_path, w):
    kid = koer(w, 1)
    with w.db.forbindelse() as c:
        c.execute("ALTER TABLE koersel_vare DROP COLUMN levnr")
        c.execute("ALTER TABLE koersel_vare DROP COLUMN note")
    igen = WebshopOprydning(tmp_path, w.robot, w.produkter)
    assert igen.koersel(kid)["varer"][0]["levnr"] == 4
    igen.fortryd(kid, "Brian")
    vent(igen)
    assert igen.koersel(kid)["status"] == "fortrudt"


def test_vare_uden_flueben_beviser_intet(w, tmp_path):
    vare = w.varer(4)[0]
    kv = KatalogVare(4, 219, vare["varenr"], vare["dessin"])
    w.robot.ddd[kv] = Flueben(False, "tekst", False, [])
    kid = w.ryd_op(4, "Bubetti", [vare["id"]], 1, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "tom" and k["varer"][0]["status"] == "uden" and not k["kan_tilbage"] and "intet webshop-flueben" in k["besked"]
    # Et gammelt job, der står som fjernet, bliver rettet, når appen starter
    with w.db.forbindelse() as c:
        c.execute("UPDATE koersel_vare SET status='fjernet'")
        c.execute("UPDATE koersel SET status='faerdig'")
    igen = WebshopOprydning(tmp_path, w.robot, w.produkter)
    assert igen.koersel(kid)["status"] == "tom" and igen.loft() == 1  # låsen er stadig på
    # Blandet job: kun den med flueben bliver ændret
    laas_op(w)
    kid = w.ryd_op(4, "Bubetti", [v["id"] for v in w.varer(4)[:2]], 2, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert [v["status"] for v in k["varer"]] == ["uden", "fjernet"] and "1 vare havde intet flueben" in k["besked"]


def test_ingen_kopi_ingen_koersel(w):
    kid = w.proev(4, "Bubetti", [w.varer(4)[0]["id"]], "Brian")
    vent(w)
    with pytest.raises(OprydningFejl):
        w.godkend(kid, 2, "Brian")  # forkert tal
    w.kopifil(kid).write_text("{}", encoding="utf-8")
    with pytest.raises(OprydningFejl):
        w.godkend(kid, 1, "Brian")
    w.kopifil(kid).unlink()
    with pytest.raises(OprydningFejl):
        w.godkend(kid, 1, "Brian")
    assert all(f.i_webshop for f in w.robot.ddd.values()) and not w.koerer


def test_stopper_ved_fejl_og_kan_foeres_tilbage(w):
    laas_op(w)
    oprindelig = {v: f.som_dict() for v, f in w.robot.ddd.items()}
    valgte = w.varer(4)[:5]
    w.robot.fejl_ved = KatalogVare(4, 219, valgte[2]["varenr"], valgte[2]["dessin"])
    kid = w.proev(4, "Bubetti", [v["id"] for v in valgte], "Brian")
    vent(w)
    w.godkend(kid, 5, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "stoppet"
    assert [v["status"] for v in k["varer"]] == ["fjernet", "fjernet", "i_gang", "kopieret", "kopieret"]
    assert "2 varer nåede at blive fjernet. 1 vare er usikker" in k["besked"]
    w.robot.fejl_ved = None
    w.fortryd(kid, "Brian")
    vent(w)
    assert {v: f.som_dict() for v, f in w.robot.ddd.items()} == oprindelig


def test_genstart_midt_i_koersel(w, tmp_path):
    kid = koer(w, 1)
    with w.db.forbindelse() as c:
        c.execute("UPDATE koersel SET status='koerer' WHERE id=?", (kid,))
        c.execute("UPDATE koersel_vare SET status='i_gang' WHERE koersel_id=?", (kid,))
    w2 = WebshopOprydning(tmp_path, w.robot, w.produkter)
    assert w2.koersel(kid)["status"] == "stoppet"
    w2.fortryd(kid, "Brian")
    vent(w2)
    assert all(f.i_webshop for f in w.robot.ddd.values())


def test_siderne(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient
    from src.app import lav_app
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    app = lav_app(hent_indstillinger())
    wo = app.state.webshop_oprydning
    wo.robot = FalskRobot()
    app.state.varemodtagelse.vm.gem_leverandoerer([(4, "Bubetti")])
    katalog(app.state.produkter)
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    sti = "/butiksdata/oprydning/webshop"

    def csrf(r):
        return re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)

    def log_ind(c, navn):
        r = c.get("/login")
        return c.post("/login", data={"csrf": csrf(r), "brugernavn": navn, "kodeord": "hemmeligt-kodeord", "videre": "/"})

    with TestClient(app) as c:
        log_ind(c, "ansat")
        assert c.get(sti).status_code == 403
    with TestClient(app) as c:
        log_ind(c, "brian")
        r = c.get(sti)
        assert "skal du vælge 1 vare" in r.text and "Bubetti" in r.text and "60 ikke læst endnu" in r.text
        # Kun varer, der er læst med flueben, kan vælges
        r = c.get(sti + "/leverandoer/4")
        assert 'name="vare"' not in r.text and "60 andre udsolgte varer" in r.text
        c.post(sti + "/leverandoer/4/laes-status", data={"csrf": csrf(r)})
        vent(wo)
        r = c.get(sti + "/leverandoer/4")
        assert "50 varer med webshop-flueben" in r.text and "10 andre udsolgte" in r.text
        assert "50 varer med webshop-flueben" in c.get(sti + "/varer").text
        vid = re.search(r'name="vare" value="(\d+)"', r.text).group(1)
        assert c.post(sti + "/leverandoer/4/proev", data={"vare": vid}).status_code == 400  # uden csrf
        c.post(sti + "/leverandoer/4/proev", data={"csrf": csrf(r), "vare": vid})
        vent(wo)
        r = c.get(sti + "/koersel/1")
        assert "på denne ene vare?" in r.text and "SORT 37 nej" in r.text and "Ja, slet 1 webshop-artikel" in r.text
        c.post(sti + "/koersel/1/godkend", data={"csrf": csrf(r), "antal": "1"})
        vent(wo)
        r = c.get(sti + "/koersel/1")
        assert "Læg varen tilbage" in r.text
        assert "Læg tilbage" in c.get(sti).text and "sko 0" in c.get(sti).text  # listen over job viser produkterne
        assert c.get(sti + "/koersel/1/kopi").json()["leverandoer"] == "Bubetti"
        c.post(sti + "/koersel/1/fortryd", data={"csrf": csrf(r)})
        vent(wo)
        c.post("/butiksdata/produkter/2/laes-status", data={"csrf": csrf(r)})
        vent(wo)
        assert "Delvist" in c.get("/butiksdata/produkter/2").text  # størrelse 37 har ikke flueben
        assert "sko 1" in c.get("/butiksdata/produkter?web=delvis").text
        assert "Ingen varer passer" in c.get("/butiksdata/produkter?web=nej").text
        assert "Ingen varer passer" in c.get("/butiksdata/produkter?web=skjult").text
        # Nu er der låst op, og hele leverandører kan tages. Antallet skal passe med det, ejeren sagde ja til
        c.post(sti + "/leverandoerer", data={"csrf": csrf(r), "lev": "4", "antal": "59"})
        assert wo.koersel(2) is None
        assert c.post(sti + "/leverandoerer", data={"csrf": csrf(r), "lev": "4", "antal": "60"}).url.path == sti + "/koersel/2"
        vent(wo)
        assert "60 varer er fjernet" in c.get(sti + "/koersel/2").text and "Du ser 50 af 60" in c.get(sti + "/koersel/2").text
        assert "ingen udsolgte varer med webshop-flueben tilbage" in c.get(sti).text
        assert c.get(sti + "/koersel/99").status_code == 404
        # En oprydning, der er bestilt i tråden, kan ses og stoppes på siden. Testmiljøet udfører den ikke
        assert "Bestilt oprydning" not in c.get(sti).text
        katalog(app.state.produkter)
        with app.state.produkter.db.forbindelse() as d:
            d.execute("UPDATE produkt SET web='ja'")
        app.state.oprydning_bestilling.bestil({4: "Bubetti"}, "udsolgt", 60, "Brian")
        r = c.get(sti)
        assert "op til 60 varer" in r.text and "0 på lager nok" in r.text
        assert "Oprydningen blev stoppet." in c.post(sti + "/bestilling/stop", data={"csrf": csrf(r)}).text


# ---------- robotten i en rigtig browser mod efterlignede DDD-sider ----------
CHROMIUM = next((p for p in ("/opt/pw-browsers/chromium", os.environ.get("CHROMIUM", "")) if p and Path(p).exists()), None)


class FalskDdd:
    """Efterligner Katalogvarer, Ret Katalogvare og de to webshop-vinduer. gem=False: DDD gemmer ikke."""
    def __init__(self):
        self.gem, self.slettet = True, False
        self.maade = "straks"  # sent: gemmes efter 2 sek. spoerg: DDD spørger først. pris: DDD ændrer også prisen
        self.dovne = 0  # så mange gange åbner vinduet Webshop tomt
        self.tom = lambda: False  # DDD svarer nogle gange 0 varer på en vare, der er der
        self.kort = {}  # det, DDD fik med, da varekortet sidst blev gemt
        self.varer = [{"vgr": 219, "varenr": str(1000 + n), "dessin": f"sko {n}", "kat": True, "ff": False, "tekst": "",
                       "var": [["COGNAC", "36", True], ["COGNAC", "37", n % 2 == 0]]} for n in range(20)]
        self.varer += [{"vgr": 219, "varenr": "2047", "dessin": d, "kat": True, "ff": True, "tekst": "Lækker & varm",
                        "var": [["SORT", "38", True]]} for d in ("støvle m/spænde", "2047 støvle")]
        self.varer.append({"vgr": 7, "varenr": "0303", "dessin": "forklæde 70x73", "kat": True, "ff": False, "tekst": "",
                           "var": [["BEIGE/BROWN", "", True], ["SLATE BLUE", "", False]]})  # kun farve, ingen størrelse
        self.varer.append({"vgr": 7, "varenr": "0101", "dessin": "effekt sko creme", "kamp": "jul", "kat": True, "ff": False,
                           "tekst": "", "var": []})

    @staticmethod
    def bevaegelser():
        """Som i DDD: perioderne er skilt af tomme, smalle celler, så en celles nummer ikke siger, hvad den er."""
        tal = {"Køb": ("0", "0,00", "27", "4.995,00", "50", "9250,00"), "Salg": ("2", "799,00", "28", "13364,42", "39", "18467,48"),
               "Korrektion<br>status": ("0", "0,00") * 3, "Korrektion manuel": ("-1", "-185,00") * 3, "Vareforbrug": ("-", "370,00") * 3, "Bruttoavance": ("42,12%", "269,20") * 3}
        mellem = "<td rowspan=8 width=4></td>"
        return ("<table><tr><td rowspan=2></td>" + mellem + mellem.join(f"<td colspan=2>{p}</td>" for p in ("Måned", "År til dato", "Varens levetid"))
                + "</tr><tr>" + "<td>Antal</td><td>Beløb (DKK)</td>" * 3 + "</tr>"
                + "".join(f"<tr><td>{n}</td>" + "".join(f"<td>{x}</td>" for x in r) + "</tr>" for n, r in tal.items()) + "</table>")

    def side(self, sti, q):
        g = lambda n: q.get(n, [""])[0]  # noqa: E731
        if sti == "/":
            return "<frameset cols='20%,40%,40%'><frame name=Menubar src=/menu><frame name=Left src=/tom><frame name=Right src=/tom></frameset>"
        if sti == "/menu":
            # Den nye side kommer først efter et øjeblik, så den gamle søgeside står der stadig lige efter klikket
            return "<a href=# onclick=\"setTimeout(() => parent.frames['Left'].location='/katalog', 400)\">Katalogvarer</a><a href=# onclick=\"setTimeout(() => parent.frames['Left'].location='/opslag', 400)\">Vare staminformationer</a><a>Finansrapport</a><a href=#>Logout</a>"
        if sti in ("/katalog", "/opslag"):
            # Når leverandøren skiftes, henter DDD søgesiden igen med den valgte leverandør
            felter = (f"<input name=LEVNR value='{g('LEVNR')}' onchange=\"if (this.value != '{g('LEVNR')}') location='?LEVNR=' + this.value\">"
                      + "".join(f"<input name={n}>" for n in ( "VAREGRUPPENR", "KATALOG1", "KATALOG2", "KATALOG3", "KATALOG4", "EANCODE")))
            felter = felter.replace("name=EANCODE>", "name=EANCODE onchange=this.form.reset()>")  # som i DDD nulstiller EAN de andre felter
            return ("<form name=katalogform action=" + ("/soeg" if sti == "/katalog" else "/slaaop") + " target=Right>" + felter + "<select name=LEVVALG><option value=0><option value='4 '>Bubetti</select>"
                    "<select name=VAREGRUPPEVALG><option value=0><option value=7>Div<option value=219>Dame Sko</select>"
                    "<a href=# id=submitbutton onclick=\"document.forms[0].submit()\"><span>&nbsp;Søg </span></a></form>")
        if sti == "/slaaop":
            hits = [(i, v) for i, v in enumerate(self.varer) if v["vgr"] == int(g("VAREGRUPPENR")) and g("KATALOG1").lower()
                    in v["varenr"] and g("KATALOG2").lower() in v["dessin"].lower()]
            return "<table><tr><td>Lev. varenr.</td><td>Dessin</td><td>Kampagne</td><td>Er vare i webshop</td><td>Eks.</td><td></td></tr>" + "".join(
                f"<tr><td>{v['varenr']}</td><td>{html.escape(v['dessin'])}</td><td>{v.get('kamp', '')}</td><td>ja</td><td></td>"
                f"<td><a href=/stam?i={i}>p</a></td></tr>" for i, v in hits[:15]) + "</table>"
        if sti == "/stam":
            v = self.varer[int(g("i"))]
            d = v.get("datoer", ["30/09/2022", "30/09/2022", "21/10/2022", "20/02/2024"])
            return (f"<table><tr><td>Lev. varenr.</td><td>{v['varenr']}</td></tr><tr><td>Dessin</td><td>{html.escape(v['dessin'])}</td></tr>"
                    f"<tr><td>Kampagne</td><td>{v.get('kamp', '')}</td></tr><tr><td>Lagerantal</td><td>0</td></tr></table>"
                    + self.bevaegelser() + f"<input type=button value=Varianter onclick=\"window.open('/opslagvar?i={g('i')}','ov','width=1000,height=600')\">"
                    "<table><tr><td><table><tr><td colspan=2>Køb</td></tr><tr><td>Første</td><td>Seneste</td></tr>"
                    f"<tr><td>{d[0]}</td><td>{d[1]}</td></tr></table></td><td><table><tr><td colspan=2>Salg</td></tr>"
                    f"<tr><td>Første</td><td>Seneste</td></tr><tr><td>{d[2]}</td><td>{d[3]}</td></tr></table></td></tr></table>")
        if sti == "/opslagvar":
            v = self.varer[int(g("i"))]
            mellem, perioder = "<td width=4></td>", ("Måned", "År", "Levetid")
            raekker = "".join(f"<tr><td>{f}</td><td>{s}</td>{mellem}" + "".join(f"<td>{x if n == 0 else ''}</td>" for x in ("1", "185,00", "185,00"))
                              + "".join(f"{mellem}<td></td><td>{'2' if n == 0 and p == 'Levetid' else ''}</td><td></td>" for p in perioder) + "</tr>"
                              for n, (f, s, _) in enumerate(v["var"]))
            return (f"<table><tr><td>Lev. varenr.</td><td>{v['varenr']}</td></tr></table><table><tr><td colspan=6>Lager: Butik</td>"
                    + "".join(f"{mellem}<td colspan=3>{p}</td>" for p in perioder) + f"</tr><tr><td>Farve</td><td>Størrelse</td>{mellem}"
                    "<td>Antal</td><td>Sidste kost (DKK)</td><td>Gennemsnit kost (DKK)</td>" + f"{mellem}<td>Køb</td><td>Salg</td><td>Korr.</td>" * 3
                    + f"</tr>{raekker}</table>")
        if sti == "/soeg":
            hits = [(i, v) for i, v in enumerate(self.varer) if v["vgr"] == int(g("VAREGRUPPENR")) and g("KATALOG1").lower()
                    in v["varenr"] and g("KATALOG2").lower() in v["dessin"].lower() and not self.tom()]
            r = "".join(f"<tr><td>{v['varenr']}</td><td>{html.escape(v['dessin'])}</td><td>{v.get('kamp', '')}</td><td>ja</td><td><a href=/ret?i={i}>k</a></td><td>"
                        + (f"<a href=/var2?i={i} onclick=\"parent.frames['Left'].location='/varhoved?i={i}'\">v</a>" if v["var"] else "") + "</td></tr>" for i, v in hits[:15])
            return ("<table><tr><td>Lev. varenr.</td><td>Dessin</td><td>Kampagne</td><td>Er vare i webshop</td><td>Kat.</td><td>Var.</td></tr>"
                    + r + "</table>" + ("Mere end 15 linjer er fundet." if len(hits) > 15 else ""))
        if sti == "/slet":
            v = self.varer[int(g("i"))]
            if v.get("transaktion"):
                return "<p>Varen kan ikke slettes,<br>da der findes transaktioner!!!</p>"
            self.slettet = True
            if self.gem:
                v["vgr"] = -1  # væk fra alle søgninger
            return "<p>Varen er nu slettet!</p>"
        if sti == "/ok":
            self.slettet = True
            return "gemt"
        v = self.varer[int(g("i") or 0)] if g("i") else None
        i = g("i")
        if sti == "/varhoved":
            return (f"<table><tr><td>Lev. varenr.</td><td>{v['varenr']}</td></tr><tr><td>Dessin</td><td>{html.escape(v['dessin'])}</td></tr>"
                    f"<tr><td>Kampagne</td><td>{v.get('kamp', '')}</td></tr></table>")
        if sti == "/var2":
            return "<table>" + "".join(f"<tr><td>{f}</td><td><input value=0></td><td>{s}</td><td><input type=checkbox></td><td>"
                                       f"<input name=EANNO_{n} value={5700000000000 + n}></td></tr>" for n, (f, s, _) in enumerate(v["var"])
                                       ) + "</table><input type=button value=OK onclick=\"location='/ok'\">"
        # De tre sider gemmer som i DDD: OK i vinduerne lukker dem bare, og siden bagved henter valget. Kun OK på varekortet gemmer
        popup = """<script>var popup_cus_win; function aabn(url, func) { popup_cus_win = window.open(url, url, 'width=500,height=500');
            popup_cus_win.onbeforeunload = function () { func() } }</script>"""
        skjult = lambda **felter: "".join(f'<input type=hidden name={n} value="{x}">' for n, x in felter.items())  # noqa: E731
        c = lambda b: "checked" if b else ""  # noqa: E731
        if sti == "/ret":
            spoerg = "if (!confirm('Vil du gemme?')) return;" if self.maade == "spoerg" else ""
            return (popup + "<form name=katalog_opret_form action=/gem>"
                    + skjult(i=i, LEVNR="   4", KATALOGNR=f" {i}", VAREGRUPPENR=f" {v['vgr']}", OPDATERVARS="FALSE", DELETEKAT="FALSE", WEBSHOP="FALSE",
                             OPRET="FALSE", FRITEKST="", OUTTOWEB="", TEXTTOWEB="", WEBSHOPS="", WEBVAR="FALSE", WEBVARS="", WEBVARSCHANGED="")
                    + f"<input name=KATPARAM1 value='{v['varenr']}'><input name=KATPARAM2 value='{html.escape(v['dessin'])}'>"
                    f"<input name=KATPARAM3 value='{v.get('kamp', '')}'><input name=KATPARAM4 value=ja><input name=KOST1 value='884,00'>"
                    f"<input name=FAKTOR value={v.get('faktor', 250)}><input name=SALG1 value='{v.get('pris', '2199,00')}'>"
                    "<input type=checkbox name=CHECKVARIANT></form><script>document.forms[0].FAKTOR.value = 249;"
                    f"function gem() {{ {spoerg} document.forms[0].submit() }}"
                    """function fin() { const f = document.forms[0], p = popup_cus_win.document.forms[0]; f.WEBSHOP.value = 'TRUE';
                        f.FRITEKST.value = p.FRITEKST.value; f.OUTTOWEB.value = p.OUTTOWEB.checked; f.TEXTTOWEB.value = p.TEXTTOWEB.checked; f.WEBSHOPS.value = '1';
                        f.WEBVARS.value = p.WEBVARS.value; f.WEBVARSCHANGED.value = p.WEBVARSCHANGEDKAT.value;
                        if (f.WEBVARS.value != '' || f.WEBVARSCHANGED.value == 'OK') f.WEBVAR.value = 'TRUE' }</script>"""
                    f"<a href=# name=SAVE onclick=\"aabn('/kat?i={i}', fin)\">Webshop</a> <a href=# onclick=\"location='/slet?i={i}'\">Slet</a> "
                    "<a href=# id=submitbutton name=SUBMIT_KNAP_RET_KATALOG onclick='gem()'>OK</a>")
        if sti == "/kat" and self.dovne:
            self.dovne -= 1
            return "DDD arbejder"
        if sti == "/kat":
            return (popup + f"<form><textarea name=FRITEKST>{html.escape(v['tekst'])}</textarea>" + skjult(WEBVARS="", WEBVARSCHANGEDKAT="") + "<table>"
                    f"<tr><td>Overfør til Webshop</td><td><input type=checkbox name=OUTTOWEB {c(v['kat'])}></td></tr>"
                    f"<tr><td>Overfør fritekst</td><td><input type=checkbox name=TEXTTOWEB {c(v['ff'])}></td></tr></table></form>"
                    """<script>function fin() { const f = document.forms[0], p = popup_cus_win.document.forms[0];
                        f.WEBVARS.value = [...p.querySelectorAll('[name=WEBVARS_TOWEB]:checked')].map(e => e.value).join(','); f.WEBVARSCHANGEDKAT.value = 'OK' }</script>"""
                    f"<a href=# onclick='self.close()'>OK</a> <a href=# onclick=\"aabn('/var?i={i}', fin)\">Varianter</a>")
        if sti == "/var":
            r = "".join(f"<tr><td>{f}</td>{f'<td>{s}</td>' if s else ''}<td><input type=checkbox name=WEBVARS_TOWEB value={n} {c(t)}></td></tr>"
                        for n, (f, s, t) in enumerate(v["var"]))
            return (f"<form><table><tr><td>Farve</td><td>Størrelse</td><td>Til webshop</td></tr>{r}"
                    "<tr><td></td><td>Alle:</td><td><input type=checkbox name=alle checked></td></tr></table></form><a href=# onclick='self.close()'>OK</a>")
        if sti == "/gem":
            self.kort = {n: x[0] for n, x in q.items()}

            def gem():
                if g("WEBSHOP") == "TRUE":
                    v.update(kat=g("OUTTOWEB") == "true", ff=g("TEXTTOWEB") == "true", tekst=g("FRITEKST"))
                if g("WEBVAR") == "TRUE":
                    for n, x in enumerate(v["var"]):
                        x[2] = str(n) in g("WEBVARS").split(",")
                if self.maade == "pris":
                    v["pris"] = "1,00"
            if self.gem:
                threading.Timer(2, gem).start() if self.maade == "sent" else gem()
            return "Varen er rettet"
        return "tom"


@pytest.fixture
def ddd(tmp_path, monkeypatch):
    if not CHROMIUM:
        pytest.skip("Ingen Chromium på denne maskine")
    sider = FalskDdd()

    class H(BaseHTTPRequestHandler):
        def do_GET(self):
            u = urlparse(self.path)
            krop = ("<!doctype html><meta charset=utf-8>" + sider.side(u.path, parse_qs(u.query))).encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.end_headers()
            self.wfile.write(krop)

        def log_message(self, *a):
            pass
    s = ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{s.server_port}/"
    robot = WebshopRobot(tmp_path / "chrome")
    robot.url = url
    monkeypatch.setattr("src.butiksdata.webshop_robot.SOEG_PAUSE", 50)
    monkeypatch.setattr(robot, "_browser", lambda p: p.chromium.launch_persistent_context(
        str(tmp_path / "chrome"), executable_path=CHROMIUM, headless=True, args=["--no-sandbox"], proxy=None))
    yield sider, robot
    s.shutdown()


def test_robot_fjerner_og_foerer_praecis_tilbage(ddd, tmp_path):
    sider, robot = ddd
    original = json.loads(json.dumps(sider.varer))
    vare = KatalogVare(4, 219, "2047", "2047 støvle")
    uden = KatalogVare(4, 7, "0101", "effekt sko creme/jul")
    kopi = {}
    robot.laes_flueben([vare, uden], lambda v, f: kopi.__setitem__(v, f))
    assert sider.varer == original
    assert kopi[vare] == Flueben(True, "Lækker & varm", True, [["SORT", "38", True]])
    ean = {}
    robot.laes_flueben([vare, uden], lambda v, f: None, None, ean.__setitem__)
    assert ean == {vare: [("SORT", "38", "5700000000000")]} and sider.varer == original and not sider.slettet
    log = []
    robot.saet_flueben([(v, f, f.uden_webshop()) for v, f in kopi.items()], lambda v: log.append("foer"), lambda v: log.append("efter"))
    assert log == ["foer", "efter"] * 2
    aendret = [v for v, o in zip(sider.varer, original) if v != o]
    assert [v["dessin"] for v in aendret] == ["2047 støvle", "effekt sko creme"]  # nabovaren med samme nr. er urørt
    assert not any(v["kat"] or any(x[2] for x in v["var"]) for v in aendret) and aendret[0]["tekst"] == "Lækker & varm"
    robot.saet_flueben([(v, f.uden_webshop(), f) for v, f in kopi.items()], lambda v: None, lambda v: None)
    assert sider.varer == original and not sider.slettet


def test_robot_stopper_naar_ddd_ikke_passer(ddd, monkeypatch):
    sider, robot = ddd
    vare = KatalogVare(4, 219, "1001", "sko 1")
    kopi = Flueben(True, "", False, [["COGNAC", "36", True], ["COGNAC", "37", False]])
    sider.varer[1]["var"][1][2] = True  # nogen har rettet i DDD efter kopien
    with pytest.raises(RobotFejl, match="ændret, siden kopien"):
        robot.saet_flueben([(vare, kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)
    assert sider.varer[1]["kat"]
    sider.varer[1]["var"][1][2] = False
    sider.gem = False
    monkeypatch.setattr("src.butiksdata.webshop_robot.KONTROL_PAUSER", (0, 0))
    with pytest.raises(RobotFejl, match="gemte ikke fluebenene som ventet .katalogvaren har flueben, 1 af 2 varianter har flueben"):
        robot.saet_flueben([(vare, kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)
    sider.varer.append(dict(sider.varer[1]))  # to ens varer: robotten kan ikke vide, hvilken det er
    with pytest.raises(RobotFejl, match="2 varer"):
        robot.laes_flueben([vare], lambda v, f: None)


def test_robot_venter_paa_at_ddd_gemmer(ddd, monkeypatch, tmp_path):
    monkeypatch.setattr("src.butiksdata.webshop_robot.KONTROL_PAUSER", (0, 1, 2))
    sider, robot = ddd
    robot.sidemappe = tmp_path / "sider"
    sider.maade, original = "sent", json.loads(json.dumps(sider.varer))
    vare, kopi = KatalogVare(4, 219, "2047", "2047 støvle"), Flueben(True, "Lækker & varm", True, [["SORT", "38", True]])
    robot.saet_flueben([(vare, kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)
    assert not sider.varer[21]["kat"] and not sider.varer[21]["var"][0][2]
    robot.saet_flueben([(vare, kopi.uden_webshop(), kopi)], lambda v: None, lambda v: None)
    assert sider.varer == original
    assert len(list((tmp_path / "sider").iterdir())) == 3
    assert (sider.kort["FAKTOR"], sider.kort["SALG1"], sider.kort["DELETEKAT"]) == ("250", "2199,00", "FALSE")  # sendt tilbage, som DDD viste dem
    assert "CHECKVARIANT" not in sider.kort


def test_robot_stopper_naar_andet_end_webshop_aendres(ddd):
    sider, robot = ddd
    sider.maade = "pris"
    kopi = Flueben(True, "Lækker & varm", True, [["SORT", "38", True]])
    with pytest.raises(RobotFejl, match="noget andet end webshop er ændret på varen i DDD .SALG1 fra '2199,00' til '1,00'"):
        robot.saet_flueben([(KatalogVare(4, 219, "2047", "2047 støvle"), kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)


def test_robot_gemmer_ikke_et_varekort_der_ikke_passer(ddd, monkeypatch):
    """Står der Slet eller en anden vare i de skjulte felter, trykkes der ikke på OK."""
    sider, robot = ddd
    kopi, rigtig = Flueben(True, "Lækker & varm", True, [["SORT", "38", True]]), sider.side
    for fra, til, felt in (('DELETEKAT value="FALSE"', 'DELETEKAT value="TRUE"', "DELETEKAT"), ('LEVNR value="   4"', 'LEVNR value="   5"', "LEVNR"),
                           ("f.OUTTOWEB.value = p.OUTTOWEB.checked", "f.OUTTOWEB.value = true", "OUTTOWEB")):
        monkeypatch.setattr(sider, "side", lambda sti, q: rigtig(sti, q).replace(fra, til))
        with pytest.raises(RobotFejl, match=f"ikke klar til at blive gemt .{felt}.. Intet er gemt"):
            robot.saet_flueben([(KatalogVare(4, 219, "2047", "2047 støvle"), kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)
    assert not sider.kort and not sider.slettet


def test_robot_stopper_naar_ddd_spoerger(ddd):
    sider, robot = ddd
    sider.maade, original = "spoerg", json.loads(json.dumps(sider.varer))
    kopi = Flueben(True, "Lækker & varm", True, [["SORT", "38", True]])
    with pytest.raises(RobotFejl, match="DDD svarede: Vil du gemme"):
        robot.saet_flueben([(KatalogVare(4, 219, "2047", "2047 støvle"), kopi, kopi.uden_webshop())], lambda v: None, lambda v: None)
    assert sider.varer == original


def test_robot_soeger_igen_naar_ddd_ikke_viser_varen(ddd, monkeypatch):
    """0 varer i ét forsøg betyder ikke noget. Kan varen slet ikke findes, springes den over før OK, men efter OK stopper robotten."""
    monkeypatch.setattr("src.butiksdata.webshop_robot.KONTROL_PAUSER", (0, 0))
    sider, robot = ddd
    varer, kopi, soegt = [KatalogVare(4, 219, "1002", "sko 2"), KatalogVare(4, 219, "1004", "sko 4")], {}, []
    robot.laes_flueben(varer, kopi.__setitem__)
    original = json.loads(json.dumps(sider.varer))

    def koer(vare, sprunget):
        robot.saet_flueben([(vare, kopi[vare], kopi[vare].uden_webshop())], lambda v: None, lambda v: None, sprunget)
    sider.tom = lambda: soegt.append(1) or len(soegt) == 1  # kun den første søgning er tom
    koer(varer[0], None)
    assert not sider.varer[2]["kat"]
    sprunget = []
    sider.tom = lambda: True
    koer(varer[1], lambda v, t: sprunget.append(t))
    assert "DDD viser 0 varer" in sprunget[0] and sider.varer[4] == original[4]
    sider.kort = {}
    sider.tom = lambda: bool(sider.kort)  # væk, fra det øjeblik der er trykket OK
    with pytest.raises(RobotFejl, match="kunne ikke læses igen, efter at den blev gemt"):
        koer(varer[1], lambda v, t: sprunget.append(t))
    assert len(sprunget) == 1


def test_robot_proever_igen_naar_et_vindue_ikke_kommer(ddd, monkeypatch):
    for navn, v in (("VINDUE_SEKUNDER", 1), ("KONTROL_PAUSER", (0, 0))):
        monkeypatch.setattr(f"src.butiksdata.webshop_robot.{navn}", v)
    sider, robot = ddd
    varer, kopi, sprunget = [KatalogVare(4, 219, str(n), f"sko {n - 1000}") for n in (1002, 1004, 1006)], {}, []
    robot.laes_flueben(varer, kopi.__setitem__)
    original = json.loads(json.dumps(sider.varer))

    def koer(*v):
        robot.saet_flueben([(x, kopi[x], kopi[x].uden_webshop()) for x in v], lambda x: None, lambda x: None, lambda x, t: sprunget.append((x, t)))
    sider.dovne = 1  # et enkelt langsomt svar mærkes ikke
    koer(varer[0])
    assert not sider.varer[2]["kat"] and not sprunget
    sider.dovne = 2  # kommer vinduet slet ikke, springes varen over, og den næste tages
    koer(*varer[1:])
    assert [x for x, _ in sprunget] == [varer[1]] and "kom ikke frem" in sprunget[0][1]
    assert sider.varer[4] == original[4] and not sider.varer[6]["kat"]
    # Efter OK læses der igen, også når vinduet driller to gange
    rigtig = robot._gem_varekort
    monkeypatch.setattr(robot, "_gem_varekort", lambda *a: (rigtig(*a), setattr(sider, "dovne", 2)))
    koer(varer[1])
    assert not sider.varer[4]["kat"] and len(sprunget) == 1


def test_robot_fortsaetter_naar_en_side_ikke_kommer(ddd, monkeypatch):
    """Den 26-12-2026 kom søgesiden ikke frem, efter at varen var gemt, og hele køen stoppede."""
    monkeypatch.setattr("src.butiksdata.webshop_robot.KONTROL_PAUSER", (0, 0))
    sider, robot = ddd
    vent_paa, rigtig, tomme = robot._vent, sider.side, [0]
    monkeypatch.setattr(robot, "_vent", lambda page, navn, s, sekunder=2: vent_paa(page, navn, s, sekunder))

    def side(sti, q):
        if sti == "/katalog" and tomme[0] and not q:
            tomme[0] -= 1
            return "DDD arbejder"
        return rigtig(sti, q)
    monkeypatch.setattr(sider, "side", side)
    varer, kopi, log, sprunget = [KatalogVare(4, 219, str(n), f"sko {n - 1000}") for n in (1002, 1004, 1006)], {}, [], []
    robot.laes_flueben(varer, kopi.__setitem__)
    gem = robot._gem_varekort

    def koer(*v, gaar_i_staa=0):
        monkeypatch.setattr(robot, "_gem_varekort", lambda *a: (gem(*a), tomme.__setitem__(0, gaar_i_staa)))
        robot.saet_flueben([(x, kopi[x], kopi[x].uden_webshop()) for x in v], lambda x: log.append(("foer", x)), lambda x: log.append(("efter", x)),
                           lambda x, t: sprunget.append(t))
    koer(varer[0], gaar_i_staa=2)  # efter OK åbnes portalen igen, og varen læses
    assert log == [("foer", varer[0]), ("efter", varer[0])] and not sider.varer[2]["kat"]
    with pytest.raises(IkkeLaestFejl):  # kommer siden slet ikke, springes varen ikke over
        koer(*varer[1:], gaar_i_staa=99)
    assert not sprunget and log[-1] == ("foer", varer[1]) and varer[1] in robot._uafsluttet
    tomme[0], n = 0, len(log)
    koer(*varer[1:])  # samme opgaver igen: den gemte vare læses kun, og resten fortsætter
    assert log[n:] == [("efter", varer[1]), ("foer", varer[2]), ("efter", varer[2])] and not robot._uafsluttet
    # Har DDD ændret andet end webshop på den vare, stopper den stadig
    sider.varer[8]["pris"], vare = "2199,00", KatalogVare(4, 219, "1008", "sko 8")
    robot.laes_flueben([vare], kopi.__setitem__)
    with pytest.raises(IkkeLaestFejl):
        koer(vare, gaar_i_staa=99)
    tomme[0], sider.varer[8]["pris"] = 0, "1,00"
    with pytest.raises(RobotFejl, match="noget andet end webshop er ændret"):
        koer(vare)


def test_job_fortsaetter_med_nyt_login_naar_ddd_driller(w, monkeypatch):
    laas_op(w)
    monkeypatch.setattr("src.butiksdata.webshop_oprydning.FORBI_PAUSER", (0, 0))
    rigtig, fejl = w.robot.saet_flueben, [SideFejl("kom ikke frem"), IkkeLaestFejl("ikke læst")]

    def saet(opgaver, foer, *a):
        if fejl and len(opgaver) > 1:
            foer(opgaver[0][0])
            raise fejl.pop()
        rigtig(opgaver, foer, *a)
    monkeypatch.setattr(w.robot, "saet_flueben", saet)
    kid = koer(w, 5)
    assert w.koersel(kid)["status"] == "faerdig" and {v["status"] for v in w.koersel(kid)["varer"]} == {"fjernet"}
    fejl += [SideFejl("kom ikke frem")] * 3  # bliver det ved, stopper jobbet
    kid = koer(w, 5)
    assert w.koersel(kid)["status"] == "stoppet" and not fejl


def test_robot_kender_navne_med_skraastreg(ddd):
    """Er webshop-feltet tomt i DDD, står den sidste del af navnet som webshop-tekst på varelisten."""
    sider, robot = ddd
    for i, navn in ((2, "REX DUG 160x160 M/4 Kanter"), (4, "calle m/ skæg ben")):
        sider.varer[i]["dessin"] = navn
    original, kopi, fejl = json.loads(json.dumps(sider.varer)), {}, []
    varer = [KatalogVare(4, 219, "1002", "REX DUG 160x160 M", web="4 kanter"), KatalogVare(4, 219, "1004", "calle m/skæg ben"),
             KatalogVare(4, 219, "1006", "sko 6", web="udgået"), KatalogVare(4, 219, "1002", "REX DUG 160x160 M", nr=0, ens=1, web="6 kanter")]
    ean = {}
    robot.laes_flueben(varer[:3], kopi.__setitem__, lambda v, t: fejl.append(t), ean.__setitem__)
    assert set(kopi) == set(ean) == set(varer[:3]) and not fejl
    robot.laes_flueben(varer[3:], lambda v, f: None, lambda v, t: fejl.append(t))
    assert "DDD viser 0 varer" in fejl[0]
    datoer = {}
    robot.slaa_op(varer[:3], datoer.__setitem__, lambda v, t: fejl.append(t))
    assert set(datoer) == set(varer[:3])
    robot.saet_flueben([(v, kopi[v], kopi[v].uden_webshop()) for v in varer[:2]], lambda v: None, lambda v: None)
    assert [i for i, (a, b) in enumerate(zip(sider.varer, original)) if a != b] == [2, 4]


def test_robot_tager_ens_varer_efter_plads(ddd):
    sider, robot = ddd
    sider.varer.append({**sider.varer[1], "tekst": "den anden", "var": [["COGNAC", "36", True], ["COGNAC", "37", False]]})
    original = json.loads(json.dumps(sider.varer))
    ens = [KatalogVare(4, 219, "1001", "sko 1", n, 2) for n in (0, 1)]
    kopi, fejl = {}, []
    robot.laes_flueben([*ens, KatalogVare(4, 219, "1001", "sko 1", 2, 3)], kopi.__setitem__, lambda v, t: fejl.append(t))
    assert [kopi[v].fritekst for v in ens] == ["", "den anden"] and len(fejl) == 1 and "2 varer" in fejl[0]
    robot.saet_flueben([(ens[1], kopi[ens[1]], kopi[ens[1]].uden_webshop())], lambda v: None, lambda v: None)
    assert sider.varer[1] == original[1] and not sider.varer[-1]["kat"]  # kun den ene er ændret
    robot.saet_flueben([(ens[1], kopi[ens[1]].uden_webshop(), kopi[ens[1]])], lambda v: None, lambda v: None)
    assert sider.varer == original


def test_dobbelt_vare_kan_ikke_vaelges(w):
    w.produkter.indlaes(Vareliste(date(2026, 12, 22), [ListeVare(4, 219, "7", "sko 7", "ja", [ListeVariant(9, "HVID", 1, 1, 0)])]))
    vid = next(v["id"] for v in w.varer(4) if v["varenr"] == "7")
    with pytest.raises(OprydningFejl, match="flere gange"):
        w.proev(4, "Bubetti", [vid], "Brian")


def test_varianter_skal_passe_med_varelisten(w):
    vare = KatalogVare(4, 219, "0", "sko 0")
    w.robot.ddd[vare].varianter.pop()
    kid = w.proev(4, "Bubetti", [next(v["id"] for v in w.varer(4) if v["varenr"] == "0")], "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fejl" and "passer ikke med varelisten" in w.koersel(kid)["besked"]


def test_webshop_status_foelger_med(w):
    kid = koer(w, 1)
    pid = w.koersel(kid)["varer"][0]["produkt_id"]
    assert w.produkter.hent(pid)["web"] == "nej"
    w.fortryd(kid, "Brian")
    vent(w)
    assert w.produkter.hent(pid)["web"] == "delvis"
    foer = {v: f.som_dict() for v, f in w.robot.ddd.items()}
    w.laes_status(w.produkter.naeste_uden_web(4, 10))
    vent(w)
    assert sum(v["web"] != "" for v in w.varer(4)) == 11 and "10 varer" in w.status_besked
    assert {v: f.som_dict() for v, f in w.robot.ddd.items()} == foer


def test_robot_slaar_datoer_op(ddd):
    sider, robot = ddd
    sider.varer[21]["datoer"] = ["01/02/2025", "03/04/2025", "", ""]
    ud, fejl = {}, []
    varer = [KatalogVare(4, 219, "1001", "sko 1"), KatalogVare(4, 219, "9999", "findes ikke"),
             KatalogVare(4, 219, "2047", "2047 støvle"), KatalogVare(4, 7, "0101", "effekt sko creme/jul")]
    robot.slaa_op(varer, ud.__setitem__, lambda v, b: fejl.append(v.varenr))
    t = ud[varer[0]].tal
    assert t["bevaegelser"]["Køb"] == {"Måned": ["0", "0,00"], "År til dato": ["27", "4.995,00"], "Varens levetid": ["50", "9250,00"]}
    assert t["bevaegelser"]["Bruttoavance"]["Måned"] == ["42,12%", "269,20"] and t["felter"]["Lagerantal"] == "0"
    assert dict(bevaegelser(t))["Korrektioner i status"] == [("-1", "-185,00")] * 3
    assert [n for n, _ in bevaegelser(t)] == ["Køb", "Salg", "Korrektioner i status", "Vareforbrug", "Bruttoavance"]
    r = t["varianter"]
    assert [(x["Farve"], x["Størrelse"], x["Antal"], x["Måned Salg"], x["Levetid Salg"]) for x in r] == [
        ("COGNAC", "36", "1", "", "2"), ("COGNAC", "37", "", "", "")]
    ud = {v: replace(b, tal=None) for v, b in ud.items()}
    assert ud[varer[0]] == Bevaegelser(0, date(2022, 9, 30), date(2022, 9, 30), date(2022, 10, 21), date(2024, 2, 20))
    assert ud[varer[2]] == Bevaegelser(0, date(2025, 2, 1), date(2025, 4, 3), None, None)
    assert varer[3] in ud and fejl == ["9999"] and not sider.slettet
    # DDD skriver nogle gange "-" i stedet for en tom dato. Er kun den ene af to datoer udfyldt, gemmes intet.
    sider.varer[21]["datoer"] = ["01/02/2025", "03/04/2025", "-", "-"]
    ud.clear()
    robot.slaa_op([varer[2]], lambda v, b: ud.__setitem__(v, replace(b, tal=None)), lambda v, b: fejl.append(b))
    assert ud[varer[2]] == Bevaegelser(0, date(2025, 2, 1), date(2025, 4, 3), None, None)
    sider.varer[21]["datoer"] = ["01/02/2025", "03/04/2025", "21/10/2022", "-"]
    ud.clear()
    robot.slaa_op([varer[2]], ud.__setitem__, lambda v, b: fejl.append(b))
    assert not ud and "kun den ene" in fejl[-1]


def test_kun_stille_varer_er_klar(w):
    from src.db import DK, nu, plus_maaneder
    t = nu().astimezone(DK)
    foer, efter = (plus_maaneder(t, -m).date() for m in (14, 12))
    p = {v["varenr"]: v["id"] for v in w.varer(4)}
    for nr, b in {"1": Bevaegelser(0, foer, foer, foer, foer), "2": Bevaegelser(0, foer, foer, foer, efter),
                  "3": Bevaegelser(0, foer, efter, None, None), "4": Bevaegelser(1, foer, foer, foer, foer),
                  "5": Bevaegelser(0, None, None, None, None), "6": Bevaegelser(0, foer, foer, None, None),
                  "7": Bevaegelser(0, foer, foer, foer, foer)}.items():
        w.produkter.saet_opslag(p[nr], b)
    with w.db.forbindelse() as c, w.produkter.db.forbindelse() as d:
        d.execute("UPDATE produkt SET opslag_tid='2026-01-01T00:00:00+00:00' WHERE id=?", (p["7"],))  # for gammelt opslag
    assert sorted(v["varenr"] for v in w.varer(4) if v["stille"]) == ["1", "6"]
    assert len(w.produkter.naeste_uden_opslag(4, 999)) == 60 - 6


def test_robot_laeser_varer_uden_stoerrelse(ddd):
    sider, robot = ddd
    ud, ean = {}, {}
    robot.laes_flueben([KatalogVare(4, 7, "0303", "forklæde 70x73")], ud.__setitem__, None, ean.__setitem__)
    f, = ud.values()
    assert f.varianter == [["BEIGE/BROWN", "", True], ["SLATE BLUE", "", False]] and f.status == "delvis"
    assert [t for t, *_ in next(iter(ean.values()))] == ["BEIGE/BROWN", "SLATE BLUE"]
    assert not sider.slettet


def test_robot_logger_ind_igen_og_fortsaetter(ddd, monkeypatch):
    """DDD logger af efter et kvarter uden aktivitet. Robotten logger selv ind og tager samme vare om."""
    sider, robot = ddd
    robot.bruger, robot.kode = "Robot", "prøve"
    tilstand, rigtig, logins = {"inde": False}, sider.side, []

    def side(sti, q):
        if sti == "/login":
            tilstand["inde"] = True
            logins.append(1)
            return rigtig("/menu", {})
        if not tilstand["inde"] and sti != "/":
            return ("<a href=#>DDD</a><form action=/login><select name=USER><option>Robot</select><input name=PASSW>"
                    "<input type=submit id=submitbutton></form>") if sti == "/menu" else "Du er logget af"
        return rigtig(sti, q)
    monkeypatch.setattr(sider, "side", side)
    varer = [KatalogVare(4, 219, "2047", "2047 støvle"), KatalogVare(4, 7, "0101", "effekt sko creme/jul")]
    ud, fejl = {}, []

    def modtag(v, f):
        ud[v] = f
        if len(ud) == 1:
            tilstand["inde"] = False  # kvarteret er gået
            for fr in robot._side.frames:
                if fr.name == "Menubar":
                    fr.goto(fr.url.split("/login")[0].rstrip("/") + "/menu")
    aabn = robot._aabn_portal
    monkeypatch.setattr(robot, "_aabn_portal", lambda page: (setattr(robot, "_side", page), aabn(page)))
    robot.laes_flueben(varer, modtag, lambda v, b: fejl.append(b))
    assert list(ud) == varer and not fejl and len(logins) == 2


def test_ryd_op_med_ja_paa_forhaand(w):
    """Knappen "Slet webshop-artikler i DDD": ét ja, og så kopi, kontrol og sletning i samme job."""
    laas_op(w)
    ids = [v["id"] for v in w.varer(4)[:3]]
    with pytest.raises(OprydningFejl):
        w.ryd_op(4, "Bubetti", ids, 2, "Brian")  # ikke det antal, der blev sagt ja til
    kid = w.ryd_op(4, "Bubetti", ids, 3, "Brian")
    vent(w)
    k = w.koersel(kid)
    assert k["status"] == "faerdig" and k["godkendt_af"] == "Brian" and all(v["kopi"] for v in k["varer"])
    assert sum(not f.i_webshop for f in w.robot.ddd.values()) == 3 and w.kopifil(kid).exists() and w.aktiv() is None
    # Én vare lægges tilbage, de andre bliver væk
    w.fortryd(kid, "Brian", k["varer"][1]["id"])
    vent(w)
    k = w.koersel(kid)
    assert [v["status"] for v in k["varer"]] == ["fjernet", "fortrudt", "fjernet"] and k["status"] == "faerdig" and k["kan_tilbage"]
    with pytest.raises(OprydningFejl):
        w.fortryd(kid, "Brian", k["varer"][1]["id"])
    w.fortryd(kid, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fortrudt" and all(f.i_webshop for f in w.robot.ddd.values())


def test_intet_slettes_uden_kopi(w, monkeypatch):
    monkeypatch.setattr(w, "_gem_kopifil", lambda kid: None)  # kopifilen bliver ikke skrevet
    kid = w.ryd_op(4, "Bubetti", [w.varer(4)[0]["id"]], 1, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fejl" and all(f.i_webshop for f in w.robot.ddd.values())


def test_varen_foelges_i_sumoshop(w):
    from src.integrationer.sumoshop import SumoFejl
    vare = {"id": 77, "title": "Sko", "description": "Fin sko", "enabled": True, "updated": "1"}
    sumo = SimpleNamespace(vare=lambda i: vare, billedsti=lambda i: "/shared/a.jpg")
    w.sumo = sumo
    with w.produkter.db.forbindelse() as c:
        c.execute("INSERT INTO sumo_vare (id, titel, aktiv, billede) VALUES (77, 'Sko', 1, 1)")
        c.executemany("INSERT INTO sumo_variant VALUES (?, 77)", [(1000,), (1001,)])
    pid = next(v["id"] for v in w.varer(4) if v["varenr"] == "0")

    def nede(i):
        raise SumoFejl("Webshoppen svarer ikke.")
    sumo.vare = nede
    kid = w.ryd_op(4, "Bubetti", [pid], 1, "Brian")
    vent(w)
    assert w.koersel(kid)["status"] == "fejl" and all(f.i_webshop for f in w.robot.ddd.values())  # intet er slettet
    sumo.vare = lambda i: dict(vare)
    kid = w.ryd_op(4, "Bubetti", [pid], 1, "Brian")
    vent(w)
    vare.update(enabled=False, updated="2")
    w.tjek_webshop(kid)
    w.fortryd(kid, "Brian")
    vent(w)
    vare.update(enabled=True, description="")
    sumo.billedsti = lambda i: ""
    w.tjek_webshop(kid)
    foer, slettet, tilbage = (t["linjer"][0] for t in w.tjek_liste(kid))
    assert foer["vises"] and not slettet["vises"] and slettet["ens"]
    assert tilbage["vises"] and not tilbage["ens"] and tilbage["aendret"] == ["tekst"] and not tilbage["billede"]
