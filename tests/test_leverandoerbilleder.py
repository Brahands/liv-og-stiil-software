import os
import time
from datetime import date, datetime, timedelta

import httpx
import pytest

from src.butiksdata import leverandoerbilleder as lb
from src.butiksdata.egne_billeder import BilledFejl, EgneBilleder
from src.butiksdata.produkter import Produkter
from src.butiksdata.vareliste import ListeVare, ListeVariant, Vareliste
from src.db import nu
from tests.test_egne_billeder import billede
from tests.test_oprydning_valg import side  # noqa: F401
from tests.test_webshop_oprydning import CHROMIUM

LAES = lb.Leverandoerbilleder._laes  # conftest slår netværket fra i de andre test


def vare(titel, sku, antal=2, **k):
    navn = titel.replace(" ", "_")
    return {"id": 1, "title": titel, "handle": titel.lower().replace(" ", "-"), "options": [{"name": "Størrelse"}],
            "variants": [{"id": 1, "sku": sku + "\\36", "option1": "36"}, {"id": 2, "sku": sku + "\\37", "option1": "37"}],
            "images": [{"src": f"https://cdn.shopify.com/s/{navn}_{i}.jpg?v=1", "width": 2000, "height": 2880, "variant_ids": []} for i in range(antal)], **k}


KATALOG = [vare("Ronja Plateau - Clay", "WL599\\340"), vare("Ronja Plateau - Chocolate Multi", "WL599\\550"),
           vare("Annika - Blanc de Blanc Multi", "WS247\\519"), vare("Freja Runner - Coffee Cream", "WL804\\852", 3),
           vare("Freja Runner - Blanc de Blanc", "WL804\\511"), vare("Anden - Clay", "WL5990\\340"),
           {**vare("Taske", "TA100"), "options": [{"name": "Farve"}],
            "variants": [{"id": 5, "sku": "TA100-1", "option1": "Sort"}, {"id": 6, "sku": "TA100-2", "option1": "Hvid"}],
            "images": [{"src": f"https://cdn.shopify.com/{n}.jpg", "width": 9, "height": 9, "variant_ids": [i]} for n, i in (("sort", 5), ("hvid", 6))]}]


class Butik:
    """Falsk leverandør på Shopify."""
    def __init__(self, katalog=KATALOG, status=200):
        self.katalog, self.status, self.kald, self.stop = katalog, status, [], 0

    def __call__(self, r):
        self.kald.append(str(r.url))
        if r.url.host == "cdn.shopify.com":
            return httpx.Response(200, content=billede())
        if self.status != 200:
            return httpx.Response(self.status)
        side = int(r.url.params["page"])
        if side == self.stop:
            return httpx.Response(429, headers={"Retry-After": "7200"})
        return httpx.Response(200, json={"products": self.katalog[(side - 1) * 250:side * 250]})


def liste():
    v = lambda nr, navn, farver: ListeVare(69, 2, nr, navn, "ja", [ListeVariant(e, f"{f}/36", 1, 2, 1) for e, f in farver])
    return Vareliste(date(2026, 12, 23), [
        v("wl599", "ronja plateau", [(1, "340 CLAY"), (2, "550 CHOCOLATE")]), v("ws247", "annika sko", [(3, "BLANC DE BLANC")]),
        v("wl804", "freja runner", [(4, "COFFEE CREAM"), (5, "511 BLANC DE BLANC"), (6, "248 CHERRY")]), v("ta100", "taske", [(7, "SORT")]),
        ListeVare(69, 2, "wl1", "udsolgt", "ja", [ListeVariant(8, "SORT/36", 1, 2, 0)])])


@pytest.fixture
def b(tmp_path, monkeypatch):
    monkeypatch.setattr(lb.Leverandoerbilleder, "_laes", LAES)
    monkeypatch.setattr(lb, "PAUSE", timedelta(0))
    p = Produkter(tmp_path)
    p.indlaes(liste())
    e = EgneBilleder(tmp_path, p)
    e.tilfoej_sted(69, "Woden", "Imagebank", "https://woden.dk/pages/image-bank")
    b = lb.Leverandoerbilleder(e)
    b.butik = Butik()
    b.klient = httpx.Client(transport=httpx.MockTransport(lambda r: b.butik(r)))
    return b


def steder(b):
    return b.egne.billedsteder({69: "Woden"})[69]


def fund(b):
    return {(b.produkter.hent(m["pid"])["varenr"], m["farve"]): [(f["titel"], f["sikker"]) for f in m["forslag"]] for m in b.mangler(69, steder(b))}


def test_finder_paa_varenummer_og_farve(b):
    b.tik()
    assert fund(b) == {
        ("wl599", "340 CLAY"): [("Ronja Plateau - Clay", True)], ("wl599", "550 CHOCOLATE"): [("Ronja Plateau - Chocolate Multi", True)],
        ("ws247", "BLANC DE BLANC"): [("Annika - Blanc de Blanc Multi", False)], ("wl804", "COFFEE CREAM"): [("Freja Runner - Coffee Cream", True)],
        ("wl804", "511 BLANC DE BLANC"): [("Freja Runner - Blanc de Blanc", True)], ("wl804", "248 CHERRY"): [], ("ta100", "SORT"): [("Taske", True)]}
    taske = next(m for m in b.mangler(69, steder(b)) if m["farve"] == "SORT")
    assert [x["adr"] for x in taske["forslag"][0]["billeder"]] == ["https://cdn.shopify.com/sort.jpg"]
    # Listen læses kun én gang i døgnet
    n = len(b.butik.kald)
    b.tik()
    assert len(b.butik.kald) == n == 1


def klar_igen(b):
    with b.db.forbindelse() as c:
        c.execute("UPDATE billedkilde SET klar_fra='2026-01-01T00:00:00+00:00'")


def test_fortsaetter_hvor_den_blev_afbrudt(b):
    b.butik.katalog = KATALOG + [vare(f"Andet {i} - Blå", f"XX{i:04}\\1", 1) for i in range(600)]
    s, sider = lambda: b.status(steder(b))["woden.dk"], lambda: [int(k.split("page=")[1]) for k in b.butik.kald]
    b.butik.stop = 3
    for _ in range(4):
        b.tik()
    # Side 3 bad om ro. Det, der er læst, bruges allerede, og der spørges ikke igen før de to timer
    assert sider() == [1, 2, 3] and s()["art"] == "vent" and s()["antal"] == 501 and not s()["laest"]
    assert timedelta(minutes=115) < datetime.fromisoformat(s()["klar_fra"]) - nu() <= timedelta(hours=2)
    assert fund(b)[("wl599", "340 CLAY")] == [("Ronja Plateau - Clay", True)]
    b.butik.stop = 0
    klar_igen(b)
    b.tik()
    assert sider() == [1, 2, 3, 3] and s()["art"] == "ok" and s()["laest"] and s()["antal"] == 608
    # Næste runde: den gamle liste gælder, til den nye er læst helt
    klar_igen(b)
    b.butik.katalog = [vare(f"Nyt {i} - Blå", f"YY{i:04}\\1", 1) for i in range(260)]
    b.tik()
    assert s()["art"] == "laeser" and s()["antal"] == 608 and fund(b)[("wl599", "340 CLAY")]
    b.tik()
    assert s()["antal"] == 260 and not fund(b)[("wl599", "340 CLAY")]


def test_samme_vare_paa_to_sider_er_stadig_sikker(b):
    b.butik.katalog = KATALOG + [KATALOG[0]]
    b.tik()
    assert fund(b)[("wl599", "340 CLAY")] == [("Ronja Plateau - Clay", True)]


def test_ikke_shopify_og_dk_company(b):
    b.butik.status = 404
    b.egne.tilfoej_sted(70, "Kaffe", "DK", "https://assets.dkcompany.com/")
    b.tik()
    assert b.status(steder(b))["woden.dk"]["art"] == "ikke" and all("dkcompany" not in k for k in b.butik.kald)
    assert not b.status(b.egne.billedsteder({})[70])


def test_brug(b):
    b.tik()
    m = next(m for m in b.mangler(69, steder(b)) if m["farve"] == "COFFEE CREAM")
    assert b.brug(m["pid"], m["farve"], m["forslag"][0]["id"], None, steder(b)) == 3
    f = next(f for f in b.egne.pr_farve(b.produkter.hent(m["pid"])) if f["farve"] == "COFFEE CREAM")
    assert len(f["egne"]) == 3 and "COFFEE CREAM" not in {x["farve"] for x in b.mangler(69, steder(b))}
    # Et forslag kan kun bruges på sin egen vare og farve
    andet = next(x for x in b.mangler(69, steder(b)) if x["farve"] == "340 CLAY")
    with pytest.raises(BilledFejl):
        b.brug(m["pid"], "248 CHERRY", andet["forslag"][0]["id"], None, steder(b))
    with pytest.raises(BilledFejl):
        b._hent("https://127.0.0.1/x.jpg")


def test_alle_sikre(b):
    b.tik()
    assert b.brug_sikre(69, steder(b))
    for _ in range(200):
        if not b.job["koerer"]:
            break
        time.sleep(0.05)
    assert b.job == {"levnr": 69, "koerer": False, "faerdig": 5, "ialt": 5, "fejl": 0}
    assert {m["farve"] for m in b.mangler(69, steder(b))} == {"BLANC DE BLANC", "248 CHERRY"}


@pytest.mark.skipif(not CHROMIUM, reason="kræver Chromium")
def test_i_browseren(side, monkeypatch):  # noqa: F811
    s, app, _ = side
    monkeypatch.setattr(lb.Leverandoerbilleder, "_laes", LAES)
    s.route("https://cdn.shopify.com/**", lambda r: r.fulfill(body=billede(str_=(300, 430)), content_type="image/jpeg"))
    app.state.produkter.indlaes(liste())
    with app.state.produkter.db.forbindelse() as c:  # alle farver er i SUMOshop uden billede
        for i in range(1, 8):
            c.execute("INSERT INTO sumo_vare (id, titel, aktiv, billede, tjekket) VALUES (?,'x',1,0,'2026-12-22')", (i,))
            c.execute("INSERT INTO sumo_variant (edbnr, sumo_id) VALUES (?,?)", (i, i))
    x = app.state.leverandoerbilleder
    x.klient = httpx.Client(transport=httpx.MockTransport(Butik()))
    x.egne.tilfoej_sted(69, "Woden", "Imagebank", "https://woden.dk/pages/image-bank")
    x.tik()
    s.goto("/webshop/uden-billeder?lev=69")
    skaerm = os.environ.get("SKAERM")
    s.locator(".varelinje summary", has_text="wl804").first.click()
    s.get_by_text("Fundet: Freja Runner - Coffee Cream").wait_for()
    if skaerm:
        s.wait_for_timeout(500)
        s.screenshot(path=skaerm, full_page=True)
        s.set_viewport_size({"width": 390, "height": 900})
        s.locator(".billedforslag").first.screenshot(path=skaerm.replace(".png", "-mobil.png"))
        s.set_viewport_size({"width": 1200, "height": 900})
    s.get_by_role("button", name="Læg alle 3 billeder på COFFEE CREAM").click()
    s.get_by_text("3 billeder er lagt på COFFEE CREAM").wait_for()
    s.reload()
    s.get_by_role("button", name="Læg billeder på 4 farver").click()
    s.get_by_text("Billederne er hentet").wait_for(timeout=20000)
    assert s.get_by_text("4 af 4 farver har fået billeder").count() and s.get_by_text("Til 1 farve er appen i tvivl").count()


def test_varer_uden_varenummer_eller_billeder_springes_over():
    assert lb.udpak([{"title": "x"}, {"title": "y", "variants": [{"id": 1, "sku": None}], "images": []}]) == []
