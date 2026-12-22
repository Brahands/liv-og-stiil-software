import json

import httpx
import pytest

from src.integrationer.sumoshop import SumoShop
from src.webshop.produkttekster import ddd_opslag, Produkttekster, SumoSkriv, TeksterFejl, _til_ai, advarsler, ren, rens_html


class Shop:
    """Falsk SUMOshop: én vare, der kan læses og rettes."""

    def __init__(self, gem=True, vid=332849):
        self.vid = vid
        self.vare = {"id": vid, "title": "Carna t-shirt fra Kaffe", "cost": 100, "price": 250,
                     "description": "<![CDATA[<p>Rigtig fin t-shirt</p>]]>", "metatitle": "Carna t-shirt fra Kaffe",
                     "metadescription": "kig forbi livogstiil.dk", "metakeywords": "",
                     "items": [{"externalid": "103921", "color": "DARK SAPPHIRE", "size": "S", "stock": 1}]}
        self.puts, self.gem = [], gem

    def __call__(self, r: httpx.Request):
        if r.method == "GET":
            assert r.url.path == "/restapi/commodities" and r.url.params["ids"] == str(self.vid)
            return httpx.Response(200, json=[self.vare])
        assert r.method == "PUT" and r.url.path == f"/restapi/commodity/{self.vid}"
        data = json.loads(r.content)
        self.puts.append(data)
        if self.gem:
            self.vare.update({k: (f"<![CDATA[{v}]]>" if k == "description" else v) for k, v in data.items()})
        return httpx.Response(200, json={"status": "1", "message": "Commodity edited."})


FORSLAG = {"description": "<p>Carna t-shirt fra Kaffe.</p><script>x()</script><p>Farve: Dark Sapphire</p>",
           "metatitle": "Carna t-shirt fra Kaffe – Dark Sapphire | Liv & Stiil",
           "metadescription": "Køb Carna t-shirt fra Kaffe i Dark Sapphire. Blød bomuld med stræk, str. S–XXL. Se flere nyheder fra Kaffe hos Liv & Stiil i Randers.",
           "usikkerheder": ["Pasformen står ikke i dataene."]}


def lav(tmp_path, shop, skriv=True):
    klient = httpx.Client(transport=httpx.MockTransport(shop))
    sendt = []

    def ai(vare, noegle, ddd=None):
        sendt.append(vare)
        return dict(FORSLAG)
    t = Produkttekster(tmp_path, SumoShop("b", "n", klient, pause=0), SumoSkriv("b", "n", klient) if skriv else None, "k", ai=ai)
    t.sendt = sendt
    return t


def test_ren_og_rens_html():
    assert ren("<![CDATA[<p>a</p>]]>") == "<p>a</p>"
    assert rens_html('<p class="x">a</p><script>x()</script><br/><a href="y">z</a>') == "<p>a</p>&lt;script&gt;x()&lt;/script&gt;<br>&lt;a href=\"y\"&gt;z&lt;/a&gt;"


def test_ai_faar_ingen_priser_lager_datoer_eller_billeder():
    d = json.loads(_til_ai({"id": 7, "title": "a", "cost": 1, "price": 2, "images": ["x.jpg"], "created": "2026-12-20", "updated": "x",
                            "brand_id": 4, "categories": [{"id": 3, "title": "T-shirts"}], "enabled": True,
                            "items": [{"quantity": 3, "stock": 2, "color": "SORT", "size": "S", "externalid": "10"}, {"quantity": 0, "color": "SORT", "size": "M"}],
                            "description": "<![CDATA[<p>Bomuld</p>]]>"}, {"leverandoer": "Kaffe"}))
    assert d == {"title": "a", "description": "Bomuld", "categories": ["T-shirts"],
                 "varianter": [{"color": "SORT", "size": "S"}, {"color": "SORT", "size": "M"}], "fra_kassesystemet": {"leverandoer": "Kaffe"}}


def test_ddd_opslag(tmp_path):
    from src.butiksdata.produkter import Produkter
    from tests.test_webshop_varer import liste
    p = Produkter(tmp_path)
    p.indlaes(liste(20))
    with p.db.forbindelse() as c:
        c.executemany("INSERT INTO sumo_variant VALUES (?,?)", [(10, 100), (11, 100)])
    o = ddd_opslag(p, lambda: {1: "Kaffe"})
    assert o(100) == {"leverandoer": "Kaffe", "leverandoerens_varenr": "A", "navn": "bluse", "farve_og_stoerrelse": ["SORT/S", "HVID/S"]}
    assert o(999) == {}


def test_advarsler():
    assert advarsler({"metatitle": "x" * 61, "metadescription": "y" * 130}) == ["Meta-titel er 61 tegn. Google viser kun omkring 60."]


def test_forslag_accept_og_fortryd(tmp_path):
    shop = Shop()
    t = lav(tmp_path, shop)
    assert t.status([332849, 5]) == {332849: "mangler", 5: "mangler"}
    f = t.lav_forslag(332849)
    assert "<script>" not in f["description"] and f["noter"] == ["Pasformen står ikke i dataene."]
    assert t.status([332849]) == {332849: "forslag"} and not shop.puts
    assert "cost" not in t.sendt[0]

    aendret = t.accepter(332849, {"description": f["description"], "metatitle": f["metatitle"],
                                  "metadescription": "Carna t-shirt fra Kaffe i blød bomuld.  "}, "Brian")
    assert aendret == ["Beskrivelse", "Meta-titel", "Meta-beskrivelse"]
    assert shop.puts[0]["metadescription"] == "Carna t-shirt fra Kaffe i blød bomuld."
    assert t.status([332849]) == {332849: "godkendt"}
    a = t.aendringer(332849)[0]
    assert a["foer"]["metadescription"] == "kig forbi livogstiil.dk" and a["foer"]["description"] == "<p>Rigtig fin t-shirt</p>"

    # Samme tekster igen sender intet
    assert t.accepter(332849, {"metatitle": f["metatitle"]}, "Brian") == [] and len(shop.puts) == 1

    t.fortryd(a["id"], "Brian")
    assert shop.puts[-1] == a["foer"] | {} and ren(shop.vare["description"]) == "<p>Rigtig fin t-shirt</p>"
    assert shop.vare["metadescription"] == "kig forbi livogstiil.dk"
    assert t.status([332849]) == {332849: "forslag"}
    with pytest.raises(TeksterFejl):
        t.fortryd(a["id"], "Brian")


def test_tomme_felter_sendes_ikke(tmp_path):
    shop = Shop()
    t = lav(tmp_path, shop)
    assert t.accepter(332849, {"metatitle": "Ny titel", "description": "  "}, "Brian") == ["Meta-titel"]
    assert shop.puts == [{"metatitle": "Ny titel"}]


def test_fejl_hvis_sumoshop_ikke_gemmer(tmp_path):
    shop = Shop(gem=False)
    t = lav(tmp_path, shop)
    with pytest.raises(TeksterFejl, match="står ikke som sendt"):
        t.accepter(332849, {"metatitle": "Ny titel"}, "Brian")
    assert len(t.aendringer(332849)) == 1  # kopien er gemt, så den kan fortrydes


def test_uden_skriveadgang_sendes_intet(tmp_path):
    shop = Shop()
    t = lav(tmp_path, shop, skriv=False)
    t.lav_forslag(332849)
    with pytest.raises(TeksterFejl, match="må ikke ændre"):
        t.accepter(332849, {"metatitle": "Ny"}, "Brian")
    assert not shop.puts


def test_sumoskriv_kun_tekstfelter():
    with pytest.raises(TeksterFejl):
        SumoSkriv("b", "n", httpx.Client(transport=httpx.MockTransport(lambda r: 1 / 0))).ret(1, {"price": 1})


def test_sumoskriv_fejlsvar():
    k = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"status": "0", "message": "Nej"})))
    with pytest.raises(TeksterFejl, match="Nej"):
        SumoSkriv("b", "n", k).ret(1, {"metatitle": "x"})


def test_sider(tmp_path, monkeypatch):
    import re

    from fastapi.testclient import TestClient

    from src.config import hent_indstillinger
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    from src.app import lav_app
    app = lav_app(hent_indstillinger())
    shop = Shop()
    app.state.produkttekster = lav(tmp_path, shop)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        r = c.get("/login")
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        c.post("/login", data={"csrf": csrf, "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/"})
        r = c.get("/webshop/tekster/332849")
        assert r.status_code == 200 and "<html" not in r.text and "Lav tekstforslag" in r.text and 'name="side"' not in r.text
        csrf = re.search(r'name="csrf" value="([^"]+)"', r.text).group(1)
        r = c.post("/webshop/tekster/332849", data={"csrf": csrf, "handling": "forslag"}, follow_redirects=False)
        assert r.status_code == 200 and "Acceptér og send til SUMOshop" in r.text and "Pasformen står ikke" in r.text and "Nu: kig forbi" in r.text
        r = c.post("/webshop/tekster/332849", data={"csrf": csrf, "handling": "accepter", "metatitle": "Ny titel"}, follow_redirects=False)
        assert r.status_code == 200 and "Sendt til SUMOshop: meta-titel." in r.text and shop.puts == [{"metatitle": "Ny titel"}]
        assert "Godkendt" in r.text and "fortryd-1" in r.text
        r = c.post("/webshop/tekster/332849", data={"csrf": csrf, "handling": "fortryd-2"}, follow_redirects=False)
        assert r.status_code == 200 and "Ændringen findes ikke." in r.text
        r = c.post("/webshop/tekster/332849", data={"csrf": csrf, "handling": "fortryd-1", "side": "1"}, follow_redirects=False)
        assert r.headers["location"] == "/webshop/tekster/332849/side" and shop.vare["metatitle"] == "Carna t-shirt fra Kaffe"
        r = c.get("/webshop/tekster/332849/side")
        assert "De gamle tekster er lagt tilbage" in r.text and 'name="side" value="1"' in r.text


def test_kun_nyeste_aendring_kan_fortrydes(tmp_path):
    shop = Shop()
    t = lav(tmp_path, shop)
    t.accepter(332849, {"metatitle": "Et"}, "Brian")
    t.accepter(332849, {"metatitle": "To"}, "Brian")
    gammel, ny = t.aendringer(332849)[1]["id"], t.aendringer(332849)[0]["id"]
    with pytest.raises(TeksterFejl, match="nyeste"):
        t.fortryd(gammel, "Brian")
    with pytest.raises(TeksterFejl, match="anden vare"):
        t.fortryd(ny, "Brian", 1)
    t.fortryd(ny, "Brian")
    t.fortryd(gammel, "Brian")
    assert shop.vare["metatitle"] == "Carna t-shirt fra Kaffe"


@pytest.mark.parametrize("svar, kopier", [("timeout", 1), (httpx.Response(502, text="x"), 1), (httpx.Response(200, text="x"), 1),
                                          (httpx.Response(200, json={"status": "0", "message": "Nej"}), 0), (httpx.Response(403, text="x"), 0)])
def test_kopien_slettes_kun_naar_sumoshop_afviser(tmp_path, svar, kopier):
    shop = Shop()

    def ustabil(r):
        if r.method == "GET":
            return shop(r)
        if kopier:
            shop(r)  # ændringen nåede frem, selvom svaret gik galt
        if svar == "timeout":
            raise httpx.ReadTimeout("x")
        return svar
    t = lav(tmp_path, ustabil)
    with pytest.raises(TeksterFejl):
        t.accepter(332849, {"metatitle": "Ny titel"}, "Brian")
    assert len(t.aendringer(332849)) == kopier
    if kopier:
        lav(tmp_path, shop).fortryd(t.aendringer(332849)[0]["id"], "Brian")
    assert shop.vare["metatitle"] == "Carna t-shirt fra Kaffe"
