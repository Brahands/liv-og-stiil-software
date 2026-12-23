import io
from datetime import date

import httpx
import pytest
from PIL import Image

from src.butiksdata.produktbilleder import Produktbilleder
from src.butiksdata.produkter import Produkter
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.integrationer import sumoshop
from src.integrationer.sumoshop import SumoFejl, SumoShop


def jpg():
    b = io.BytesIO()
    Image.new("RGB", (20, 20), "navy").save(b, "PNG")
    return b.getvalue()


class Shop:
    """Efterligner webshoppen. Andet end GET er en fejl."""
    def __init__(self):
        def vare(i, aktiv, *edb):
            return {"id": i, "title": f"vare {i}", "enabled": aktiv, "items": [{"id": 1, "externalid": e} for e in edb]}
        self.varer = [vare(100, True, "1", "2"), vare(101, False, "3"), vare(102, True, "9"), vare(103, True, "")]
        self.med_billede = {100}
        self.sider = []
        self.fejler = set()

    def __call__(self, r):
        assert r.method == "GET"
        if r.url.path == "/restapi/commodities":
            assert r.headers["authorization"].startswith("Basic ")
            if r.headers["accept"] != "application/json":
                return httpx.Response(200, text="<results><result></result></results>", headers={"content-type": "text/xml"})
            if "ids" in r.url.params:
                return httpx.Response(200, json=[{**v, "cost": 5} for v in self.varer if str(v["id"]) == r.url.params["ids"]])
            o, l = int(r.url.params["offset"]), int(r.url.params["limit"])
            if any(v["id"] in self.fejler for v in self.varer[o:o + l]):
                return httpx.Response(500)
            return httpx.Response(200, json=self.varer[o:o + l])
        assert "authorization" not in r.headers  # nøglen sendes kun til API'et
        if r.url.path.startswith("/vare/"):
            i = int(r.url.path.split("/")[2])
            self.sider.append(i)
            html = '<img src="https://www.livogstiil.dk/shared/1/2/anden-vare_560x560c.jpg">'
            if i in self.med_billede:
                html += f'<img src="https://www.livogstiil.dk/shared/3/{i}/b.young-vare_580x580c.jpg">'
            return httpx.Response(200, text=html)
        if r.url.path == "/shared/9/1/image_u.jpg":
            return httpx.Response(200, content=jpg())
        assert r.url.path == "/shared/3/100/b.young-vare_580x580c.jpg" or "/shared/3/101/" in r.url.path
        return httpx.Response(200, content=jpg())


@pytest.fixture
def b(tmp_path, monkeypatch):
    monkeypatch.setattr(sumoshop, "SIDE", 2)
    p = Produkter(tmp_path)
    p.indlaes(Vareliste(date(2026, 12, 1), [ListeVare(1, 2, "10", "bluse", "ja", [
        ListeVariant(e, f, 1, 2, a) for e, f, a in ((1, "SORT/S", 0), (2, "SORT/M", 1), (3, "HVID/S", 0))])]))
    shop = Shop()
    b = Produktbilleder(tmp_path, p, SumoShop("b", "n", httpx.Client(transport=httpx.MockTransport(shop)), pause=0))
    b.produkter, b.shop = p, shop
    return b


def test_billeder_kobles_paa_edb_nummeret(b):
    assert b.hent_varer() == 4
    assert b.hent_billeder() == (1, 1)
    assert sorted(b.shop.sider) == [100, 101]  # kun varer, der er i kataloget
    v = b.produkter.liste()[0]
    assert v["billeder"] == [100] and v["sumo"] == "ja" and b.fil(100).is_file()
    assert b.hent_billeder() == (0, 0)  # 101 prøves først igen om en uge
    with b.db.forbindelse() as c:
        c.execute("UPDATE sumo_vare SET tjekket='2020-01-01T00:00:00+00:00' WHERE id=101")
    b.shop.med_billede.add(101)
    assert b.hent_billeder() == (1, 0) and b.produkter.liste()[0]["billeder"] == [100, 101]


def test_billedet_i_api_et_bruges_uden_at_aabne_siden(b):
    """SUMOshop sender billedernes adresser med fra 23-12-2026. Varer uden billede har slet ikke feltet."""
    b.hent_varer(), b.hent_billeder()
    b.shop.sider.clear()
    b.shop.varer[1]["images"] = ["https://andet.dk/shared/1.jpg", "https://www.livogstiil.dk/shared/9/1/image_u.jpg"]
    b.hent_varer()
    assert b.hent_billeder() == (1, 0) and b.fil(101).is_file() and not b.shop.sider  # hentes samme dag, billedet kommer
    b.fil(101).unlink()
    assert b.tjek(101) and b.fil(101).is_file() and not b.shop.sider


def test_en_enkelt_fejl_500_proeves_igen(b):
    svar = [500, 200]
    k = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(svar.pop(0), json=[])))
    assert SumoShop("b", "n", k, pause=0).vare(1) is None and not svar


def test_billedet_bliver_naar_varen_forsvinder_fra_webshoppen(b):
    b.hent_varer(), b.hent_billeder()
    b.shop.varer = b.shop.varer[1:]
    b.hent_varer()
    v = b.produkter.hent(1)
    assert v["billeder"] == [100] and v["sumo"] == "nej"


def test_halv_liste_afvises(b):
    b.hent_varer()
    b.shop.varer = b.shop.varer[3:]
    with pytest.raises(SumoFejl, match="Den gamle liste er beholdt"):
        b.hent_varer()
    assert b.produkter.hent(1)["sumo"] == "ja"


def test_fejl_proeves_igen_efter_en_time(b, monkeypatch):
    from datetime import datetime, timedelta, timezone
    tid = [datetime(2026, 12, 22, 5, 0, tzinfo=timezone.utc)]
    monkeypatch.setattr("src.butiksdata.produktbilleder.nu", lambda: tid[0])

    def tik():
        b.tik()
        with b.arbejder:  # vent på baggrundstråden
            return b.besked
    varer, b.shop.varer = b.shop.varer, []
    assert "tom vareliste" in tik()
    b.shop.varer = varer
    assert "tom vareliste" in tik()  # samme time: intet nyt forsøg
    tid[0] += timedelta(minutes=61)
    assert tik().startswith("1 nye billeder")


def test_filter_flueben_men_skjult_i_webshoppen(b):
    b.hent_varer()
    b.produkter.saet_web(1, "ja")
    assert b.produkter.liste(web="skjult") == []  # én farve vises, så varen kan købes
    with b.db.forbindelse() as c:
        c.execute("UPDATE sumo_vare SET aktiv=0")
    assert [v["id"] for v in b.produkter.liste(web="skjult")] == [1]
    b.produkter.saet_web(1, "nej")
    assert b.produkter.liste(web="skjult") == []


def test_en_vare_hentes_paa_id(b):
    v = b.sumo.vare(101)
    assert v["title"] == "vare 101" and v["enabled"] is False and "cost" not in v
    assert b.sumo.vare(999) is None


@pytest.mark.parametrize("fejler, sprunget", [(100, (0, 101)), (102, (101, 103)), (103, (102, None))])
def test_en_vare_som_sumoshop_altid_fejler_paa_springes_over(b, fejler, sprunget):
    b.hent_varer()
    with b.db.forbindelse() as c:
        foer = [tuple(r) for r in c.execute("SELECT id, titel, aktiv FROM sumo_vare ORDER BY id")]
    b.shop.fejler = {fejler}
    assert b.hent_varer() == 3
    assert b.sumo.sprunget == [sprunget]
    with b.db.forbindelse() as c:  # varen beholder titel og aktiv
        assert [tuple(r) for r in c.execute("SELECT id, titel, aktiv FROM sumo_vare ORDER BY id")] == foer
    b.shop.fejler = set()
    assert b.hent_varer() == 4 and b.sumo.sprunget == []


def test_fejler_hele_webshoppen_beholdes_listen(b, monkeypatch):
    b.hent_varer()
    monkeypatch.setattr(sumoshop, "MAKS_SPRUNGET", 2)
    b.shop.fejler = {100, 101, 102, 103}
    with pytest.raises(SumoFejl, match="500"):
        b.hent_varer()
    with b.db.forbindelse() as c:
        assert c.execute("SELECT SUM(aktiv) FROM sumo_vare").fetchone()[0] == 3
