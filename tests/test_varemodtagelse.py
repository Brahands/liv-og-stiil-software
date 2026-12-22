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
    assert vm.hent(mid)["maskine"] == "Claude"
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
                "sortimenter": [(4, "us str. XS-XXL")], "maskiner": [(200, "Claude"), (202, "Back office Brian")]}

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
        assert "Ny leverance" in r.text and "ingen aktive leverandører" in r.text
        r = c.post("/butiksdata/varemodtagelse/stamdata", data={"csrf": csrf(r.text)})
        vent()
        r = c.get("/butiksdata/varemodtagelse/leverandoerer")
        assert "Hentet" in r.text and "b.young" in r.text
        r = c.post("/butiksdata/varemodtagelse/leverandoerer/67", data={"csrf": csrf(r.text), "aktiv": "1"})
        r = c.post("/butiksdata/varemodtagelse/ny", data={"csrf": csrf(r.text), "levnr": "67", "fakturanr": "F9",
                                                          "dato": "2026-12-21", "maskine": "Back office Brian"})
        assert 'value="F9"' in r.text and "Back office Brian" in r.text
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
        assert "Find produkt" in r.text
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
        assert "Kladde" in r.text and "ret-vare" in r.text and "2,99" in r.text  # faktor 299/100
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


def test_find_produkt_og_opret(ind):
    """Find produkt søger i produktkataloget, lægger antal i kladden og mærker varer, der ikke findes i DDD."""
    from src.app import lav_app
    from src.butiksdata.varekatalog import farve_str
    assert farve_str("SAND/BLACK STRIPE/M") == ("SAND/BLACK STRIPE", "M") and farve_str("ONE") == ("ONE", "")
    app = lav_app(ind)
    t = app.state.varemodtagelse
    t.robot = FalskRobot()
    t.opdater_stamdata()
    t.vm.saet_aktiv(67, True)
    with app.state.produkter.db.forbindelse() as c:
        c.execute("INSERT INTO produkt (id, levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set) "
                  "VALUES (1, 67, 212, '20814918', 'BYNERAM Pullover', 'ja', '2026-12-01', '2026-12-22')")
        for edb, nr, tekst in [(501, 1, "BLACK/S"), (502, 2, "BLACK/M"), (503, 3, "SAND/BLACK STRIPE/S")]:
            c.execute("INSERT INTO variant VALUES (?,1,?,?,14000,34995,?)", (edb, nr, tekst, 1 if edb == 501 else 0))
    mid = t.vm.ny(67, "F20", "2026-12-22", "test")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": f"/butiksdata/varemodtagelse/{mid}"})
        assert "Find produkt" in r.text and "Leverance" in r.text
        j = c.get(f"/butiksdata/varemodtagelse/{mid}/soeg", params={"q": "byner pull", "levnr": 67}).json()
        assert len(j["varer"]) == 1 and j["varer"][0]["farver"] == ["BLACK", "SAND/BLACK STRIPE"]
        assert j["varer"][0]["stoerrelser"] == ["S", "M"] and j["varer"][0]["salg"] == "349,95"
        assert c.get(f"/butiksdata/varemodtagelse/{mid}/soeg", params={"q": "2999000005017"}).json()["varer"][0]["id"] == 1
        assert c.get(f"/butiksdata/varemodtagelse/{mid}/soeg", params={"q": "findes ikke"}).json()["varer"] == []
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/fra-katalog",
                   data={"csrf": csrf(r.text), "pid": "1", "a_501": "2", "a_503": "1", "kost": "140", "salg": "349,95"})
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/fra-katalog", data={"csrf": csrf(r.text), "pid": "1", "a_501": "1"})
        linjer = t.vm.hent(mid)["linjer"]
        assert sorted((l["farve"], l["stoerrelse"], l["antal"], l["opret"]) for l in linjer) == [
            ("BLACK", "S", 3, 0), ("SAND/BLACK STRIPE", "S", 1, 0)]
        assert "Findes i DDD" in r.text and "Kostværdi" in r.text
        # en ny vare fra fakturaen uden flueben: robotten må ikke oprette den
        t.vm.tilfoej_linjer(mid, levvarenr="999", dessin="ny kjole", farver=[], stoerrelser=[], antal={("RED", "M"): 1},
                            kost="100", salg="299", varegruppe=212, sortiment=None, opret=False)
        r = c.get(f"/butiksdata/varemodtagelse/{mid}")
        assert "Ny vare" in r.text and "er ikke markeret" in r.text
        varer = {v.levvarenr: v for v in saml_varer(t.vm.hent(mid)["linjer"])}
        assert varer["999"].opret is False and varer["20814918"].opret is False
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/opret", data={"csrf": csrf(r.text), "noegle": "999", "ja": "1"})
        assert "er ikke markeret" not in r.text
        assert {v.levvarenr: v for v in saml_varer(t.vm.hent(mid)["linjer"])}["999"].opret is True
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/leverance", data={"csrf": csrf(r.text), "levnr": "67",
                                                                        "fakturanr": "F21", "dato": "2026-12-23", "maskine": "Claude"})
        assert t.vm.hent(mid)["fakturanr"] == "F21"
        r = c.get("/butiksdata/varemodtagelse/excel")
        assert "Excel-import" in r.text


def test_pdf_upload_i_indbakken(ind, monkeypatch):
    from src.app import lav_app
    from src.butiksdata import faktura_ai
    from src.butiksdata.faktura_ai import tilpas
    monkeypatch.setattr(faktura_ai, "laes", lambda pdf, n, vg, so: tilpas(
        {"dokumenttype": "faktura", "leverandoer": "B-young", "fakturanr": "F30", "dato": "2026-12-20", "valuta": "DKK",
         "fragt": 0, "advarsler": [], "varer": [
             {"varenr": "20814918", "navn": "byneram pullover", "kost": 140, "rrp": 349.95, "varegruppe_nr": 212,
              "sortiment_nr": 4, "stoerrelser": ["S", "M"], "farver": [{"farve": "black", "antal": [{"str": "S", "antal": 2}]}]},
             {"varenr": "777", "navn": "ny kjole", "kost": 100, "rrp": 299, "varegruppe_nr": 212,
              "sortiment_nr": 4, "stoerrelser": ["M"], "farver": [{"farve": "red", "antal": [{"str": "M", "antal": 1}]}]}]},
        {212}, {4}))
    app = lav_app(ind)
    t = app.state.varemodtagelse
    t.ai_noegle = t.indbakke.ai_noegle = "sk-ant-test"
    t.robot = FalskRobot()
    t.opdater_stamdata()
    t.vm.saet_aktiv(67, True)
    with app.state.produkter.db.forbindelse() as c:
        c.execute("INSERT INTO produkt (id, levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set) "
                  "VALUES (1, 67, 212, '20814918', 'BYNERAM Pullover', 'ja', '2026-12-01', '2026-12-22')")
        c.execute("INSERT INTO variant VALUES (501,1,1,'BLACK/S',14000,34995,0)")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata/varemodtagelse/indbakke"})
        assert "Upload PDF-faktura" in r.text
        r = c.post("/butiksdata/varemodtagelse/indbakke/upload", data={"csrf": csrf(r.text), "levnr": "67"},
                   files={"pdf": ("f30.pdf", b"%PDF-1.4 test", "application/pdf")})
        fid = t.indbakke.liste()[0]["id"]
        for _ in range(50):
            if t.indbakke.hent(fid)["status"] == "laest":
                break
            time.sleep(0.05)
        r = c.get(f"/butiksdata/varemodtagelse/indbakke?valgt={fid}")
        assert "Findes i DDD" in r.text and "Ny vare" in r.text and "1 af 2 varer findes ikke" in r.text
        felter = {"csrf": csrf(r.text), "levnr": "67", "fakturanr": "F30", "dato": "2026-12-20", "fragt": "0",
                  "maskine": "Claude", "antal_varer": "2",
                  "v0_levvarenr": "20814918", "v0_dessin": "byneram pullover", "v0_kost": "140", "v0_salg": "349,95",
                  "v0_varegruppe": "212", "v0_sortiment": "4", "v0_str": "S|M", "v0_nf": "1", "v0_f0": "BLACK", "v0_a0_0": "2",
                  "v1_levvarenr": "777", "v1_dessin": "ny kjole", "v1_kost": "100", "v1_salg": "299", "v1_varegruppe": "212",
                  "v1_sortiment": "4", "v1_str": "M", "v1_nf": "1", "v1_f0": "RED", "v1_a0_0": "1", "v1_opret": "1",
                  "handling": "indlaes"}
        r = c.post(f"/butiksdata/varemodtagelse/indbakke/{fid}/gem", data=felter)
        assert "Fakturaen er indlæst" in r.text
        mid = t.indbakke.hent(fid)["modtagelse_id"]
        varer = {v.levvarenr: v for v in saml_varer(t.vm.hent(mid)["linjer"])}
        assert varer["777"].opret is True and varer["20814918"].opret is False


def test_maskine_omdoebt(ind):
    """mask3 hed 'Back office Kontor' og hedder nu 'Claude': gamle kladder flyttes, og ukendte navne afvises."""
    vm = Varemodtagelser(ind.data_dir)
    vm.gem_leverandoerer([(67, "b.young")])
    mid = vm.ny(67, "F1", "2026-12-22", "test", "Back office Kontor")
    vm.gem_indstilling("standard_maskine", "Back Office Kontor")
    vm = Varemodtagelser(ind.data_dir)
    assert vm.hent(mid)["maskine"] == "Claude" and vm.indstilling("standard_maskine") == "Claude"
    vm.gem_liste("maskine", [(3, "Claude"), (6, "hjemmekontor Brian")])
    with pytest.raises(Fejl, match="findes ikke længere"):
        vm.ny(67, "F2", "2026-12-22", "test", "Back office Kontor")
    assert vm.hent(vm.ny(67, "F3", "2026-12-22", "test"))["maskine"] == "Claude"


def test_webshop_flueben_paa_nye_varer(ind):
    from src.butiksdata.varemodtagelse_web import VaremodtagelseTjeneste
    from src.butiksdata.robot import RobotFejl

    class Robot(FalskRobot):
        def modtag(self, levnr, fakturanr, dato, varer, maskine, fremdrift):
            ud = [VareResultat(v, "oprettet" if v.levvarenr == "NY1" else "ok", "ok", []) for v in varer]
            for r in ud:
                fremdrift(r)
            return ud

    class Web:
        def __init__(self, fejl=False):
            self.fejl, self.varer = fejl, None

        def saet_alle_til(self, varer, efter):
            self.varer = varer
            if self.fejl:
                raise RobotFejl("DDD gemte ikke webshop-fluebenene som ventet.")
            for v in varer:
                efter(v, None)

    t = VaremodtagelseTjeneste(ind, robot=Robot())
    t.vm.gem_leverandoerer([(67, "b.young")])
    t.vm.gem_liste("maskine", [(3, "Claude")])
    for web in (Web(), Web(fejl=True)):
        t.webshop = web
        mid = t.vm.ny(67, "F1", "2026-12-22", "test", "Claude")
        for nr, navn in (("NY1", "ny kjole"), ("GL1", "gammel")):
            t.vm.tilfoej_linjer(mid, levvarenr=nr, dessin=navn, farver=["RED"], stoerrelser=["M"], antal={("RED", "M"): 1},
                                kost="100", salg="250", varegruppe=212, sortiment=None)
        t.send(mid)
        m = t.vm.hent(mid)
        assert [(v.levnr, v.vgr, v.varenr, v.dessin) for v in web.varer] == [(67, 212, "NY1", "ny kjole")]
        if web.fejl:
            assert "webshop-fluebenene mangler på 1 ny(e) vare(r)" in m["besked"]
        else:
            assert m["status"] == "i_ddd" and "Webshop-fluebenene er sat på 1 ny(e) vare(r)." in m["besked"]
