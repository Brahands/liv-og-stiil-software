import io
import re

import pytest
from fastapi.testclient import TestClient

from src.butiksdata import excel_import as X
from src.butiksdata.varemodtagelse import saml_varer
from src.config import hent_indstillinger


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    return hent_indstillinger()


def xlsx(rk):
    import openpyxl
    wb = openpyxl.Workbook()
    ws = wb.active
    for r in rk:
        ws.append(r)
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def test_raekke_pr_variant():
    rk = X.laes_ark(xlsx([["Ordrebekræftelse 123"], [],
                          ["Style no", "Description", "Colour", "Size", "Qty", "Net price", "RRP", "EAN"],
                          ["20814918", "jiya bluse", "Black", "S", 2, 143.0, 399.95, "5714015123456"],
                          ["20814918", "jiya bluse", "Black", "M", 1, 143.0, 399.95, ""],
                          ["20814918", "jiya bluse", "Mid grey", "S", 3, 143.0, 399.95, ""],
                          ["20800001", "nova top", "Sand", "XS", 0, 90, None, ""],
                          ["Total", "", "", "", 6, "", "", ""]]), "ordre.xlsx")
    hi = X.find_hoved(rk)
    assert hi == 1  # tomme rækker er sprunget over
    kort = X.foreslaa(rk[hi])
    assert kort == {"varenr": 0, "navn": 1, "farve": 2, "str": 3, "antal": 4, "kost": 5, "salg": 6, "ean": 7}
    varer, adv = X.byg_varer(rk, hi, kort)
    assert len(varer) == 1  # nova top har antal 0, Total springes over
    v = varer[0]
    assert v.antal == {("BLACK", "S"): 2, ("BLACK", "M"): 1, ("MID GREY", "S"): 3} and v.kost_oere == 14300
    assert v.salg_oere == 39995 and v.ean == {("BLACK", "S"): "5714015123456"}


def test_kolonne_pr_stoerrelse_og_csv():
    data = "Varenr;Navn;Farve;Kostpris;34;36;38\n1001;Bydanta pant;Rain drum mela;152,66;1;2;\n".encode("cp1252")
    rk = X.laes_ark(data, "ark.csv")
    hi = X.find_hoved(rk)
    kort = X.foreslaa(rk[hi])
    assert kort["str"] is None and kort["antal"] is None and X.str_kolonner(rk[hi]) == [4, 5, 6]
    varer, adv = X.byg_varer(rk, hi, kort)
    assert varer[0].antal == {("RAIN DRUM MELA", "34"): 1, ("RAIN DRUM MELA", "36"): 2}
    assert varer[0].salg_oere == 38200 and any("kost x 2,5" in a for a in adv)  # 152,66 x 2,5 = 381,65 -> 382
    # husket kolonnenavn vinder over gættet
    assert X.foreslaa(["Nr", "Tekst", "Pris"], {"navn": "Tekst", "varenr": "Nr", "kost": "Pris"}) == {
        "varenr": 0, "navn": 1, "farve": None, "str": None, "antal": None, "kost": 2, "salg": None, "ean": None}
    with pytest.raises(X.Fejl):
        X.find_hoved([["a", "b"], ["c", "d"]])
    with pytest.raises(X.Fejl, match="xlsx"):
        X.laes_ark(b"\xd0\xcf", "gammel.xls")


def test_excel_siderne(ind):
    from src.app import lav_app
    from test_varemodtagelse import FalskRobot
    app = lav_app(ind)
    t = app.state.varemodtagelse
    t.robot = FalskRobot()
    t.opdater_stamdata()
    t.vm.saet_aktiv(67, True)
    t.vm.gem_liste("maskine", [(3, "Claude")])
    with app.state.produkter.db.forbindelse() as c:
        c.execute("INSERT INTO produkt (id, levnr, vgr, varenr, dessin, webshop, foerst_set, sidst_set) "
                  "VALUES (1, 67, 212, '20814918', 'jiya bluse', 'ja', '2026-12-01', '2026-12-22')")
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")
    ark = xlsx([["Style", "Name", "Color", "Size", "Pcs", "Price", "Retail", "Barcode"],
                ["20814918", "jiya bluse", "Black", "S", 2, 143, 399.95, ""],
                ["777", "ny kjole", "Red", "M", 1, 100, 299, "5714015123450"]])

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata/varemodtagelse/excel"})
        assert "Upload Excel-ark" in r.text
        r = c.post("/butiksdata/varemodtagelse/excel", data={"csrf": csrf(r.text), "levnr": "67"},
                   files={"fil": ("ordre.xlsx", ark, "application/octet-stream")})
        token = re.search(r"/excel/([0-9a-f]{32})", str(r.url)).group(1)
        assert "2 varer, 3 stk." in r.text and "Findes" in r.text and "Ny vare" in r.text
        felter = {"csrf": csrf(r.text), "levnr": "67", "k_varenr": "0", "k_navn": "1", "k_farve": "2", "k_str": "3",
                  "k_antal": "4", "k_kost": "5", "k_salg": "6", "k_ean": "7", "fakturanr": "", "dato": "2026-12-22",
                  "maskine": "Claude", "handling": "indlaes"}
        r = c.post(f"/butiksdata/varemodtagelse/excel/{token}", data=felter)
        assert "Skriv faktura" in r.text
        r = c.post(f"/butiksdata/varemodtagelse/excel/{token}", data={**felter, "csrf": csrf(r.text), "fakturanr": "ORD-1"})
        assert "Arket er lagt i kladden" in r.text and "Opret alle nye varer" in r.text
        mid = int(re.search(r"/varemodtagelse/(\d+)/opret-alle", r.text).group(1))
        m = t.vm.hent(mid)
        varer = {v.levvarenr: v for v in saml_varer(m["linjer"])}
        assert varer["777"].opret is False and [l["ean"] for l in m["linjer"] if l["levvarenr"] == "777"] == ["5714015123450"]
        r = c.post(f"/butiksdata/varemodtagelse/{mid}/opret-alle", data={"csrf": csrf(r.text)})
        varer = {v.levvarenr: v for v in saml_varer(t.vm.hent(mid)["linjer"])}
        assert varer["777"].opret is True and varer["20814918"].opret is False
        assert '"Style"' in t.vm.indstilling("excel_kort:67") or "Style" in t.vm.indstilling("excel_kort:67")
