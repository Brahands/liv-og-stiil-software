import sqlite3
from datetime import date, datetime, timezone

import httpx
import pytest

from src.butiksdata.egne_billeder import EgneBilleder
from src.butiksdata.produktbilleder import Produktbilleder
from src.butiksdata.produkter import Produkter
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.integrationer.sumoshop import SumoShop
from src.webshop.varer import WebshopVarer
from tests.test_egne_billeder import billede
from tests.test_oprydning_valg import side  # noqa: F401
from tests.test_webshop_oprydning import CHROMIUM

UR = "src.butiksdata.produktbilleder.nu"


def liste(dag, *ekstra):
    return Vareliste(date(2026, 12, dag), [ListeVare(lev, 2, nr, navn, "ja", [ListeVariant(e, t, 1, 2, a) for e, t, a in v]) for lev, nr, navn, v in (
        (1, "A", "bluse", ((10, "SORT/S", 1), (11, "HVID/S", 0))), (1, "B", "kjole", ((12, "SORT/S", 0),)),
        (2, "C", "sko", ((13, "BRUN/36", 2),)), (2, "D", "gammel", ((5, "SORT/36", 1),)), *ekstra)])


def sumo(i, created, edb, aktiv=True):
    return {"id": i, "title": f"v{i}", "enabled": aktiv, "created": created, "items": [{"externalid": str(e)} for e in edb]}


class Shop:
    def __init__(self):
        self.varer = [sumo(1, "2020-01-01T00:00:00", [5]), sumo(100, "2026-12-18T00:00:00", [10]), sumo(101, "1901-01-01T00:00:00", [11]),
                      sumo(102, "2026-12-18T00:00:00", [12], False), sumo(103, "2026-12-20T00:00:00", [13])]

    def __call__(self, r):
        assert r.method == "GET"
        if r.url.path == "/restapi/commodities":
            if "ids" in r.url.params:
                return httpx.Response(200, json=[v for v in self.varer if str(v["id"]) == r.url.params["ids"]])
            return httpx.Response(200, json=self.varer if r.url.params["offset"] == "0" else [])
        return httpx.Response(200, text='<img src="/shared/1/1/x_580x580c.jpg">' if r.url.path == "/vare/1" else "") if r.url.path.startswith("/vare/") \
            else httpx.Response(200, content=billede(str_=(20, 20)))


@pytest.fixture
def w(tmp_path, monkeypatch):
    monkeypatch.setattr(UR, lambda: datetime(2026, 12, 21, 6, tzinfo=timezone.utc))
    p = Produkter(tmp_path)
    p.indlaes(liste(20))
    w = WebshopVarer(EgneBilleder(tmp_path, p))
    w.shop = Shop()
    w.b = Produktbilleder(tmp_path, p, SumoShop("b", "n", httpx.Client(transport=httpx.MockTransport(w.shop)), pause=0))
    w.b.hent_varer(), w.b.hent_billeder()
    return w


def navne(varer):
    return [v["varenr"] for v in varer]


def test_uden_billeder(w):
    assert navne(w.uden_billeder()) == ["C", "A"]  # HVID er udsolgt, D har billede
    assert w.uden_billeder()[1]["varsler"] == ["Mangler billede i SUMOshop: SORT, HVID"] and not w.klar()
    assert navne(w.uden_billeder(lager="alle")) == ["C", "B", "A"]
    assert navne(w.uden_billeder(lager="alle", vises="nej")) == ["B"] and navne(w.uden_billeder(2)) == ["C"]
    a = w.uden_billeder(1)[0]
    w.egne.gem(a["id"], "SORT", billede())
    # SORT er fundet og venter på SUMOshop. Den udsolgte HVID mangler stadig
    assert w.uden_billeder(1) == [] and navne(w.uden_billeder(1, lager="alle")) == ["B", "A"]
    assert w.uden_billeder(1, lager="alle")[1]["varsler"] == ["Mangler billede i SUMOshop: HVID", "Billedet er fundet og skal lægges i SUMOshop: SORT"]
    k, = w.klar()
    assert (k["sumo_id"], k["farve"], k["antal"], k["vises"], len(k["billeder"])) == (100, "SORT", 1, True, 1)
    assert not w.b.tjek(100) and w.klar()
    assert 100 not in w.b.mangler(9)
    w.b.sumo.billede = lambda sid, sti="": billede()
    assert w.b.tjek(100) and not w.klar() and w.b.fil(100).is_file()


def test_skjult_vare_med_fundet_billede_tjekkes_hver_dag(w, monkeypatch):
    monkeypatch.setattr(UR, lambda: datetime(2026, 12, 23, 6, tzinfo=timezone.utc))
    with w.db.forbindelse() as c:
        c.execute("UPDATE sumo_vare SET tjekket='2026-12-21T06:00:00'")
    assert 102 not in w.b.mangler(9)  # skjult: kun hver uge
    b = next(v for v in w.uden_billeder(lager="alle") if v["varenr"] == "B")
    w.egne.gem(b["id"], "SORT", billede())
    assert 102 in w.b.mangler(9)


def test_nye_efter_dato(w):
    assert navne(w.nye("2026-12-20", "2026-12-20")) == ["C"]
    assert navne(w.nye("2026-12-18", "2026-12-20")) == ["C", "B", "A"]
    assert w.oprettet()[101] == ("2026-12-18", True) and w.oprettet()[100] == ("2026-12-18", False)
    assert navne(w.nye("2026-12-01", "2026-12-17")) == [] and navne(w.nye("2020-01-01", "2020-01-01")) == ["D"]
    # Næste dag: E er kun i DDD, F er også i SUMOshop uden dato
    w.produkter.indlaes(liste(21, (3, "E", "ny", ((14, "SORT/S", 1),)), (3, "F", "ny", ((15, "SORT/S", 1), (16, "SORT/M", 1)))))
    w.shop.varer.append(sumo(104, "1901-01-01T00:00:00", [15, 16], False))
    w.b.hent_varer()
    nye = w.nye("2026-12-21", "2026-12-21")
    assert navne(nye) == ["F", "E"] and nye[0]["anslaaet"] and not nye[1]["anslaaet"]
    assert nye[1]["note"] == "Findes ikke i SUMOshop: SORT"
    assert [w.passer(nye[1], s) for s in ("", "billede", "skjult", "mangler")] == [True, False, False, True]
    assert w.passer(nye[0], "skjult")


def test_edb_log(w, tmp_path):
    assert w.edb_log() == [{"dato": "2026-12-20", "hoejeste": 13, "nye_varianter": 0, "nye_varer": 0}]
    w.produkter.indlaes(liste(21, (3, "E", "ny", ((14, "SORT/S", 1), (15, "SORT/M", 1)))))
    w.produkter.indlaes(liste(21, (3, "E", "ny", ((14, "SORT/S", 1), (15, "SORT/M", 1)))))  # samme dag igen tæller ikke dobbelt
    assert w.edb_log()[0] == {"dato": "2026-12-21", "hoejeste": 15, "nye_varianter": 2, "nye_varer": 1}


def test_gammel_database_faar_de_nye_kolonner(tmp_path):
    p = Produkter(tmp_path)
    p.indlaes(liste(20))
    c = sqlite3.connect(tmp_path / "produkter.db")
    c.executescript("DROP TABLE edb_log; ALTER TABLE sumo_vare DROP COLUMN oprettet; ALTER TABLE sumo_vare DROP COLUMN set_foerst;"
                    "INSERT INTO sumo_vare (id, titel, aktiv) VALUES (1, 'x', 1)")
    c.close()
    w = WebshopVarer(EgneBilleder(tmp_path, Produkter(tmp_path)))
    assert w.edb_log()[0]["hoejeste"] == 13 and w.oprettet() == {} and w.nye("2020-01-01", "2026-12-31") == []


@pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")
def test_siderne_i_browseren(side, monkeypatch):  # noqa: F811
    import os
    s, app, _ = side
    b = app.state.produktbilleder
    app.state.produkter.indlaes(liste(23))
    b.sumo = SumoShop("b", "n", httpx.Client(transport=httpx.MockTransport(Shop())), pause=0)
    b.hent_varer(), b.hent_billeder()
    fast = datetime(2026, 12, 23, 9, tzinfo=timezone.utc)
    monkeypatch.setattr("src.webshop.web.nu", lambda: fast)
    s.goto("/")
    s.get_by_text("Webshop", exact=True).first.click()
    s.get_by_role("link", name="Varer efter dato").first.click()
    s.get_by_text("Sidste 7 dage").click()
    assert s.locator(".varelinje").count() == 3 and "Oprettet 20-12-2026" in s.inner_text("main")
    if skaerm := os.environ.get("SKAERM"):
        s.set_viewport_size({"width": 1200, "height": 900})
        s.screenshot(path=skaerm, full_page=True)
    s.fill("#fra", "2026-12-20")
    s.fill("#til", "2026-12-22")
    s.get_by_role("button", name="Vis", exact=True).click()
    assert s.locator(".varelinje").count() == 1
    s.get_by_text("Hvor langt er oprettelserne").click()
    app.state.varemodtagelse.vm.gem_leverandoerer([(1, "Kaffe"), (2, "Woden")])
    s.goto("/webshop/uden-billeder")
    assert "2 varer mangler billede" in s.inner_text("main") and not s.locator(".varelinje").count()
    assert [r.split("\t")[:3] for r in s.locator("tbody tr, table tr").all_inner_texts()[1:]] == [["Kaffe", "1", "DK Company"], ["Woden", "1", "Ikke angivet"]]
    if skaerm:
        s.screenshot(path=skaerm.replace(".png", "-lev.png"), full_page=True)
    s.get_by_role("link", name="Vis varer fra Woden").click()
    assert "DK Company" not in s.inner_text("main") and s.locator(".varelinje").count() == 1
    s.get_by_role("link", name="Angiv stedet").click()
    s.fill("#adresse", "https://images.woden.dk/")
    s.fill("#navn", "Wodens imagebank")
    s.fill("#note", "Anette har login")
    s.get_by_role("button", name="Gem stedet").click()
    s.get_by_text("Der var ikke et varenummer i adressen").wait_for()
    s.get_by_role("link", name="Find billeder til 1 vare").click()
    assert s.get_by_role("link", name="Åbn Wodens imagebank").get_attribute("href") == "https://images.woden.dk/"
    if skaerm:
        s.screenshot(path=skaerm.replace(".png", "-woden.png"), full_page=True)
    s.goto("/webshop/billedsteder")
    if skaerm:
        s.screenshot(path=skaerm.replace(".png", "-steder.png"), full_page=True)
    assert "Wodens imagebank" in s.inner_text("main")
    s.goto("/webshop/uden-billeder?lev=1")
    s.get_by_role("link", name="Hent til mange varer på én gang").click()
    assert "Billeder til Kaffe fra DK Company" in s.inner_text("h1")
    s.goto("/webshop/uden-billeder?lev=alle")
    assert s.locator(".varelinje").count() == 2
    s.locator(".varelinje summary").first.click()
    s.locator(".billedfelt").first.wait_for()
    # Et billede lagt på en vare flytter den videre til trin 3
    app.state.egne_billeder.gem(app.state.produkter.liste(2)[0]["id"], "BRUN", billede())
    s.goto("/webshop/klar")
    assert "Mangler billede i SUMOshop" in s.inner_text(".klarlinje") and s.locator(".forloeb a[aria-current]").inner_text().endswith("1 venter på SUMOshop")
    if skaerm:
        s.screenshot(path=skaerm.replace(".png", "-klar.png"), full_page=True)
        s.goto("/webshop")
        s.screenshot(path=skaerm.replace(".png", "-forside.png"), full_page=True)
        s.goto("/webshop/uden-billeder?lev=alle&lager=alle")
        s.screenshot(path=skaerm.replace(".png", "-varsel.png"), full_page=True)
        s.goto("/webshop/klar")
    s.get_by_role("button", name="Tjek igen").click()
    s.get_by_text("Billedet er ikke i webshoppen endnu").wait_for()
    b.sumo.billede = lambda sid, sti="": billede()
    s.get_by_role("button", name="Tjek igen").click()
    s.get_by_text("Der er ingen billeder, der venter").wait_for()
    s.goto("/webshop/uden-billeder")
    s.get_by_role("button", name="Læs varerne nu").click()
    s.get_by_text("Varerne læses i SUMOshop").wait_for()


def test_vedligehold_bliver_staaende_til_varen_er_faerdig(w):
    idag = date(2026, 12, 21)
    assert navne(w.aabne(idag)) == ["C", "B", "A"]  # D er for gammel
    a = w.aabne(idag)[2]
    assert a["sumo_varer"] == [(100, "SORT"), (101, "HVID")]
    assert w.saet_faerdig(a["id"]) and not w.saet_faerdig(9999)
    assert navne(w.aabne(idag)) == ["C", "B"] and [f["varenr"] for f in w.faerdige()] == ["A"]
    assert navne(w.aabne(date(2027, 2, 1))) == ["C", "B"]  # går ikke ud af listen med tiden
    # En ny farve bringer varen tilbage
    ny = liste(21)
    ny.varer[0].varianter.append(ListeVariant(20, "GRØN/S", 1, 2, 1))
    w.produkter.indlaes(ny)
    assert "A" in navne(w.aabne(idag))
    assert w.saet_faerdig(a["id"]) and w.laeg_tilbage(a["id"]) and "A" in navne(w.aabne(idag))


@pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")
@pytest.mark.parametrize("med_tekster", [False, True])
def test_vedligehold_i_browseren(side, monkeypatch, med_tekster):  # noqa: F811
    import os

    from fastapi import Request
    from fastapi.responses import HTMLResponse
    s, app, _ = side
    b = app.state.produktbilleder
    app.state.produkter.indlaes(liste(23))
    b.sumo = SumoShop("b", "n", httpx.Client(transport=httpx.MockTransport(Shop())), pause=0)
    b.hent_varer(), b.hent_billeder()
    monkeypatch.setattr("src.webshop.web.nu", lambda: datetime(2026, 12, 21, 9, tzinfo=timezone.utc))
    if med_tekster:  # det rigtige tekstmodul, mod en falsk SUMOshop og en falsk AI
        from tests.test_produkttekster import Shop as TekstShop, lav
        tekstshop = TekstShop(vid=103)
        app.state.produkttekster = lav(app.state.ind.data_dir / "tekster", tekstshop)
    else:  # som om tekstmodulet ikke fandtes
        app.state.produkttekster = None
    s.goto("/webshop")
    s.get_by_role("link", name="1. Nye varer (3)").click()
    assert "Der er kommet 1 nyt produkt siden i går. 2 fra tidligere er ikke gjort færdige. 3 mangler billede" in " ".join(s.inner_text("main").split())
    s.locator(".varelinje summary").first.click()
    s.locator(".billedfelt").first.wait_for()
    assert s.get_by_role("link", name="Åbn varekortet i SUMOshop").first.get_attribute("href").endswith("/edit/103")
    if med_tekster:
        s.get_by_role("button", name="Lav tekstforslag").click()
        s.get_by_text("Der er et nyt tekstforslag").wait_for()
        s.get_by_role("button", name="Acceptér og send til SUMOshop").click()
        s.get_by_text("Sendt til SUMOshop: beskrivelse, meta-titel, meta-beskrivelse.").wait_for()
        assert tekstshop.puts and tekstshop.vare["metatitle"].startswith("Carna")
    else:
        assert not s.locator("[data-tekster]").count()
        if skaerm := os.environ.get("SKAERM2"):
            s.set_viewport_size({"width": 1200, "height": 900})
            s.screenshot(path=skaerm, full_page=True)
    s.get_by_role("button", name="Varen er færdig").first.click()
    s.get_by_text("Der er ikke kommet nye produkter siden i går").wait_for()
    s.locator("summary", has_text="Færdige varer").click()
    s.get_by_role("button", name="Læg tilbage").click()
    s.get_by_text("Varen er tilbage på listen").wait_for()
    assert s.locator(".varelinje").count() == 3
