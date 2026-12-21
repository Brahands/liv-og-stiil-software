import re
import time

import pytest
from fastapi.testclient import TestClient

from src.butiksdata.varemodtagelse import (Fejl, Variant, Varemodtagelser, find_hit, fordel_antal, kr_tekst, oere,
                                           parse_liste, saml_varer, varetype)
from src.butiksdata.vare_robot import VareResultat
from src.config import hent_indstillinger


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    return hent_indstillinger()


def test_hjaelpere():
    assert oere("71,50") == 7150 and oere("1.234,50") == 123450 and oere("200") == 20000 and oere("") == 0
    assert kr_tekst(7150) == "71,50"
    assert varetype("jiya bluse") == "bluse" and varetype("Pamila Roll-Neck") == "neck"
    assert parse_liste(["0 - Lev. manuelt salg", "12 - By Brorson", "Vælg"]) == [(0, "Lev. manuelt salg"), (12, "By Brorson")]
    with pytest.raises(Fejl):
        oere("abc")


def test_find_hit():
    hits = [{"levvarenr": "20802565", "dessin": "pamila roll neck"}, {"levvarenr": "20807594", "dessin": "pamila ls t-shirt"}]
    assert find_hit(hits, "20807594", "") == 1
    assert find_hit(hits, "999", "pamila roll neck") is None  # lev. varenr. vinder: ukendt nr. = ny vare
    assert find_hit(hits, "", "PAMILA ROLL NECK") == 0
    assert find_hit([], "1", "x") is None


def test_fordel_antal():
    raekker = [{"farve": "BLACK", "stoerrelse": "XS"}, {"farve": "BLACK", "stoerrelse": "S"},
               {"farve": "MID GREY", "stoerrelse": "XS"}]
    fundet, mangler = fordel_antal(raekker, [Variant("black", "s", 2), Variant("Mid Grey", "XS", 1),
                                             Variant("LIME", "M", 3)])
    assert fundet == {1: 2, 2: 1} and [v.farve for v in mangler] == ["LIME"]


def test_kladde_og_forslag(ind):
    vm = Varemodtagelser(ind.data_dir)
    vm.gem_leverandoerer([(0, "Lev. manuelt salg"), (67, "b.young"), (3, "Continue")])
    vm.gem_liste("varegruppe", [(212, "Bluse"), (204, "Buks")])
    vm.saet_aktiv(67, True)
    assert [l["navn"] for l in vm.leverandoerer(kun_aktive=True)] == ["b.young"]
    vm.gem_leverandoerer([(67, "b.young"), (99, "Ny")])  # ny hentning bevarer aktiv-markering
    assert vm.leverandoer(67)["aktiv"] == 1 and vm.leverandoer(99)["aktiv"] == 0
    with pytest.raises(Fejl):
        vm.ny(67, " ", "2026-12-21", "Brian")
    mid = vm.ny(67, "F123", "2026-12-21", "Brian")
    assert vm.hent(mid)["maskine"] == "Back office Kontor"
    n = vm.tilfoej_linjer(mid, levvarenr="20814918", dessin="jiya bluse", farver=["BLACK", "LIME"],
                          stoerrelser=["S", "M"], antal={("BLACK", "S"): 2, ("BLACK", "M"): 0, ("LIME", "M"): 1},
                          kost="71,50", salg="200", varegruppe=212, sortiment=4)
    assert n == 2
    vm.tilfoej_linjer(mid, levvarenr="", dessin="hisia bluse", farver=[""], stoerrelser=[""], antal={("", ""): 4},
                      kost="50", salg="129,95", varegruppe=212, sortiment=None)
    varer = saml_varer(vm.hent(mid)["linjer"])
    assert [(v.levvarenr, v.stk, v.farver) for v in varer] == [("20814918", 3, ["BLACK", "LIME"]), ("", 4, [])]
    assert vm.forslag(67, "ibano bluse") == {"varegruppe": 212, "sortiment": None}  # sidst brugte for 'bluse'
    assert vm.forslag(3, "x bluse")["varegruppe"] == 212  # andre leverandører får samme forslag
    vm.saet_status(mid, "i_ddd", "ok")
    with pytest.raises(Fejl):
        vm.slet(mid)


class FalskRobot:
    def __init__(self):
        self.modtaget = None

    def hent_stamdata(self):
        return {"leverandoerer": [(67, "b.young")], "varegrupper": [(212, "Bluse")],
                "sortimenter": [(4, "us str. XS-XXL")], "maskiner": [(200, "Back office Kontor"), (202, "Back office Brian")]}

    def modtag(self, levnr, fakturanr, dato, varer, maskine, fremdrift):
        self.modtaget = (levnr, fakturanr, dato, maskine, [v.stk for v in varer])
        ud = []
        for v in varer:
            r = VareResultat(v, "delvis", "x", [v.varianter[-1]]) if v.levvarenr == "2" else VareResultat(v, "ok", "ok", [])
            fremdrift(r)
            ud.append(r)
        return ud


def test_siderne(ind):
    from src.app import lav_app
    app = lav_app(ind)
    robot = FalskRobot()
    app.state.varemodtagelse.robot = robot
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

    def vent():
        for _ in range(50):
            if not app.state.varemodtagelse.koerer:
                return
            time.sleep(0.05)

    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata/varemodtagelse"})
        assert "Ny varemodtagelse" in r.text and "ingen aktive leverandører" in r.text
        r = c.post("/butiksdata/varemodtagelse/stamdata", data={"csrf": csrf(r.text)})
        vent()
        r = c.get("/butiksdata/varemodtagelse/leverandoerer")
        assert "Hentet" in r.text and "b.young" in r.text
        r = c.post("/butiksdata/varemodtagelse/leverandoerer/67", data={"csrf": csrf(r.text), "aktiv": "1"})
        r = c.post("/butiksdata/varemodtagelse/ny", data={"csrf": csrf(r.text), "levnr": "67", "fakturanr": "F9",
                                                          "dato": "2026-12-21", "maskine": "Back office Brian"})
        assert "b.young · F9" in r.text and "Back office Brian" in r.text
        mid = int(re.search(r"/varemodtagelse/(\d+)/vare", r.text).group(1))
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/vare", data={
            "csrf": csrf(r.text), "levvarenr": "1", "dessin": "jiya bluse", "kost": "71,50", "salg": "200",
            "varegruppe": "212", "sortiment": "4", "farver": "BLACK", "stoerrelser": "S, M", "antal_0_0": "2", "antal_0_1": "1"})
        assert "2 linje(r)" in r.text
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/vare", data={
            "csrf": csrf(r.text), "levvarenr": "2", "dessin": "hisia bluse", "salg": "100", "farver": "SORT, LIME",
            "stoerrelser": "", "antal_0_0": "1", "antal_1_0": "1"})
        assert c.get(f"/butiksdata/varemodtagelse/{mid}/forslag?dessin=ny bluse").json()["varegruppe"] == 212
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/send", data={"csrf": csrf(r.text)})
        vent()
        r = c.get(f"/butiksdata/varemodtagelse/{mid}")
        assert robot.modtaget[1] == "F9" and robot.modtaget[3] == "Back office Brian" and robot.modtaget[4] == [3, 2]
        assert "Ligger i DDD" in r.text and "5 stk. ligger i DDD" in r.text and "mangler farver" in r.text
        assert "Farve/størrelse findes ikke" in r.text
        assert "Send til DDD" not in r.text  # kan ikke sendes to gange


def test_farve_og_ean():
    from src.butiksdata.varemodtagelse import ean_gyldig, farve_noegle
    assert farve_noegle("Sand w Black stripe") == farve_noegle("SAND/BLACK STRIPE") == farve_noegle("Sand w. Black Stripe")
    assert farve_noegle("LIME") != farve_noegle("SORT")
    assert ean_gyldig("5714015477195") and not ean_gyldig("5714015477196")


def test_find_ean_shopify():
    from src.butiksdata.ean_opslag import find_ean
    sider = {
        "https://shop.dk/search/suggest.json?q=Continue%20Jessie%20stripe&resources[type]=product&resources[limit]=10":
            {"resources": {"results": {"products": [{"handle": "anden"}, {"handle": "jessie"}]}}},
        "https://shop.dk/products/anden.json": {"product": {"title": "Continue Jessie - Green", "body_html": "Style 15299",
                                                              "variants": [{"option1": "M", "barcode": "5714015477195"}]}},
        "https://shop.dk/products/jessie.json": {"product": {
            "title": "Continue Skjorte - Jessie Stripe - Sand w. Black Stripe", "body_html": "Style nummer: 15407",
            "variants": [{"option1": "S", "barcode": "5714015477188"}, {"option1": "M", "barcode": "5714015477195"},
                         {"option1": "L", "barcode": "2999001162276"}, {"option1": "XL", "barcode": "123"}]}},
    }
    res = find_ean("Continue Jessie stripe", "15407", "Sand w Black stripe", ["S", "M", "L", "XL"], ["shop.dk"],
                   hent=sider.get)
    assert res == {"S": ("5714015477188", "https://shop.dk/products/jessie"),
                   "M": ("5714015477195", "https://shop.dk/products/jessie")}  # 2999 og ugyldige springes over
    assert find_ean("Continue Jessie stripe", "15407", "Lime", ["S"], ["shop.dk"], hent=sider.get) == {}


def test_faktura_tilpas():
    from src.butiksdata.faktura_ai import tilpas
    svar = {"leverandoer": "Continue", "fakturanr": "39103", "dato": "01-12-2026", "valuta": "DKK", "fragt": 59,
            "advarsler": [], "varer": [
                {"varenr": "15407", "navn": "Jessie stripe skjorte", "kost": 220, "rrp": 599, "varegruppe_nr": 999,
                 "sortiment_nr": 4, "farver": [{"farve": "Sand w Black stripe", "antal": [
                     {"str": "s", "antal": 2}, {"str": "M", "antal": 3}, {"str": "XL", "antal": 0}]}]},
                {"varenr": "200", "navn": "taske", "kost": 99.5, "rrp": 0, "varegruppe_nr": 212, "sortiment_nr": 0,
                 "farver": [{"farve": "", "antal": [{"str": "", "antal": 1}]}]},
                {"varenr": "300", "navn": "tom", "kost": 1, "rrp": 1, "varegruppe_nr": 0, "sortiment_nr": 0,
                 "farver": []}]}
    f = tilpas(svar, {212}, {4})
    assert [v.levvarenr for v in f.varer] == ["15407", "200"]
    j = f.varer[0]
    assert j.dessin == "jessie stripe skjorte" and j.kost_oere == 22000 and j.salg_oere == 59900
    assert j.varegruppe is None and j.sortiment == 4  # ukendt varegruppe droppes
    assert j.antal == {("SAND W BLACK STRIPE", "S"): 2, ("SAND W BLACK STRIPE", "M"): 3}
    t = f.varer[1]
    assert t.salg_beregnet and t.salg_oere == 24900 and t.varegruppe == 212  # 99,50 x 2,5 = 248,75 -> 249
    assert any("Fragt 59,00" in a for a in f.advarsler) and any("gange 2,5" in a for a in f.advarsler)
    assert any("EUR" in a for a in tilpas({**svar, "valuta": "eur"}, set(), set()).advarsler)


def test_faktura_upload(ind, monkeypatch):
    from src.app import lav_app
    from src.butiksdata import faktura_ai
    from src.butiksdata.faktura_ai import tilpas
    kald = {}

    def falsk_laes(pdf, noegle, varegrupper, sortimenter):
        kald["pdf"], kald["noegle"] = pdf, noegle
        return tilpas({"leverandoer": "b.young", "fakturanr": "F10", "dato": "", "valuta": "DKK", "fragt": 0,
                       "advarsler": ["Svært at læse antal i M"], "varer": [
                           {"varenr": "777", "navn": "ny bluse", "kost": 100, "rrp": 299, "varegruppe_nr": 212,
                            "sortiment_nr": 4, "farver": [{"farve": "black", "antal": [{"str": "S", "antal": 2}]}]}]},
                      {212}, {4})
    monkeypatch.setattr(faktura_ai, "laes", falsk_laes)
    app = lav_app(ind)
    t = app.state.varemodtagelse
    t.ai_noegle = "sk-ant-test"
    t.robot = FalskRobot()
    t.opdater_stamdata()
    t.vm.saet_aktiv(67, True)
    mid = t.vm.ny(67, "F9", "2026-12-21", "test")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": f"/butiksdata/varemodtagelse/{mid}"})
        assert "Læs fakturaen" in r.text
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/faktura", data={"csrf": csrf(r.text)},
                   files={"pdf": ("ikke.txt", b"hej", "text/plain")})
        assert "som PDF-fil" in r.text
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/faktura", data={"csrf": csrf(r.text)},
                   files={"pdf": ("f10.pdf", b"%PDF-1.4 test", "application/pdf")})
        for _ in range(50):
            if not t.faktura_info(mid)["laeser"]:
                break
            time.sleep(0.05)
        r = c.get(f"/butiksdata/varemodtagelse/{mid}")
        assert kald == {"pdf": b"%PDF-1.4 test", "noegle": "sk-ant-test"}
        assert "1 varer, 1 linjer, 2 stk." in r.text and "Svært at læse" in r.text
        assert "PDF&#39;en er F10" in r.text or "PDF'en er F10" in r.text
        assert "Fra fakturaen: tjek" in r.text
        assert "Pr. vare" in r.text and "ret-vare" in r.text and "2,99" in r.text  # faktor 299/100
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/vare", data={
            "csrf": csrf(r.text), "erstat": "777", "levvarenr": "777", "dessin": "ny bluse", "kost": "100",
            "salg": "299,95", "varegruppe": "212", "sortiment": "4", "farver": "BLACK", "stoerrelser": "S, M",
            "antal_0_0": "2", "antal_0_1": "1"})
        assert "2 linje(r) er rettet" in r.text
    linjer = t.vm.hent(mid)["linjer"]
    assert [(l["stoerrelse"], l["antal"], l["salg_oere"], l["status"]) for l in linjer] == [
        ("S", 2, 29995, ""), ("M", 1, 29995, "")]
    assert t.vm.forslag(67, "ny bluse")["varegruppe"] == 212  # først når en person har rettet/valgt den
    assert (ind.data_dir / "fakturaer" / f"{mid}.pdf").exists()
