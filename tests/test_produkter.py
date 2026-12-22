from datetime import date

import pytest

from src.butiksdata.produkter import Produkter
from src.butiksdata.vareliste import IkkeVareliste, ListeVare, ListeVariant, Vareliste, laes_pdf, laes_sider

PRIK = ". " * 20
HOVED = """Vareliste Dato 22/12/2026
Edb-numre angivet med blåt Tid 00:00
Side {}
Liv & Stiil Randers
Lev. varenr./Dessin/Kampagne/Er vare i webshop (Ja/nej)
Lev. Vgr. Farve/Størrelse Kostpris Salgspris Antal
"""
SIDER = [HOVED.format(1) + f"""1 2 07944/tørklæde/ja
58407 L.GREY{PRIK}DKK 55,00 150,00 0
1 18 14286/vagna pants/ja
79572 CHOCO/XS{PRIK}DKK 110,00 1.299,00 0
79573 CHOCO/S{PRIK}DKK 110,00 1.299,00 1
""", HOVED.format(2).replace("Side 2\nLiv", "Side 2 Liv") + f"""79574 COBOLT/BAMBOO/M{PRIK}DKK 110,00 1.299,00 0
4 219 2047/støvle m/spænde/jha
99001 {PRIK}DKK 10,00 20,00 -1
* * * * * * * *
"""]


def test_laes_vareliste():
    l = laes_sider(SIDER)
    assert l.dato == date(2026, 12, 22) and l.leverandoerer == [1, 4]
    a, b, c = l.varer
    assert (a.varenr, a.dessin, a.webshop, a.paa_lager) == ("07944", "tørklæde", "ja", False)
    assert [v.tekst for v in b.varianter] == ["CHOCO/XS", "CHOCO/S", "COBOLT/BAMBOO/M"]  # fortsætter på side 2
    assert b.paa_lager and b.varianter[0].salg_oere == 129900
    assert (c.varenr, c.dessin, c.webshop, c.varianter[0].antal, c.paa_lager) == ("2047", "støvle m/spænde", "jha", -1, False)


def test_afviser_usikre_lister():
    with pytest.raises(IkkeVareliste, match="hentet helt"):
        laes_sider(SIDER[:1])
    with pytest.raises(IkkeVareliste, match="kan ikke forstås"):
        laes_sider([SIDER[0] + "noget andet\n", SIDER[1]])
    with pytest.raises(IkkeVareliste, match="to gange"):
        laes_sider([SIDER[0], SIDER[1].replace("79574", "79573")])
    with pytest.raises(IkkeVareliste):
        laes_pdf(b"hej")


def test_enkelt_usikker_linje_springes_over():
    mange = "".join(f"9 2 {n}/vare {n}/ja\n{50000 + n} RØD{PRIK}DKK 1,00 2,00 0\n" for n in range(300))
    l = laes_sider([SIDER[0] + "noget andet\n", SIDER[1].replace("* * * * * * * *\n", mange + "* * * * * * * *\n")])
    assert "vagna pants" not in [x.dessin for x in l.varer] and len(l.varer) == 302 and len(l.sprunget) == 1


def test_tomme_felter_er_udeladt():
    linjer = {"10552-50/kæde": ("10552-50", "kæde", ""), "708282/ja": ("708282", "", "ja"), "vilhelm 140x220": ("vilhelm 140x220", "", ""),
              "": ("", "", ""), "2047/støvle m/spænde/jha": ("2047", "støvle m/spænde", "jha"), "12/bluse/slettes": ("12", "bluse", "slettes")}
    tekst = "".join(f"999 63 {t}\n{60000 + i} {PRIK}DKK 1,00 2,00 0\n" for i, t in enumerate(linjer))
    l = laes_sider([SIDER[0], SIDER[1].replace("* * * * * * * *\n", tekst + "* * * * * * * *\n")])
    assert [(v.varenr, v.dessin, v.webshop) for v in l.varer[3:]] == list(linjer.values())
    assert not l.sprunget and all(len(v.varianter) == 1 for v in l.varer[3:])


def vare(varenr, *varianter, lev=1):
    return ListeVare(lev, 2, varenr, "bluse", "ja", [ListeVariant(e, t, 1, 2, a) for e, t, a in varianter])


def test_varer_uden_varianter_gemmes_ikke(tmp_path):
    p = Produkter(tmp_path)
    for _ in range(2):
        p.indlaes(Vareliste(date(2026, 12, 22), [vare("1", (10, "RØD", 0)), vare("2")]))
    assert [v["varenr"] for v in p.liste()] == ["1"]


def test_katalog_foelger_edb_numrene(tmp_path):
    p = Produkter(tmp_path)
    r = p.indlaes(Vareliste(date(2026, 12, 1), [vare("10", (1, "SORT/S", 0), (2, "SORT/M", 1)), vare("20", (5, "RØD", 0))]))
    assert r["nye"] == 2
    ti = p.liste(lager="ja")[0]
    assert ti["varenr"] == "10" and ti["varianter"] == 2 and p.liste(lager="nej")[0]["varenr"] == "20"  # familien holdes samlet
    # næste dag: ny farve, udsolgt, og kun den ene vare på listen
    r = p.indlaes(Vareliste(date(2026, 12, 2), [vare("10", (1, "SORT/S", 0), (2, "SORT/M", 0), (3, "HVID/S", 0))]))
    assert r["nye"] == 0
    ti = p.hent(ti["id"])
    assert len(ti["variantliste"]) == 3 and ti["sidst_paa_lager"] == "2026-12-01" and ti["sidst_set"] == "2026-12-02"
    assert len(p.liste()) == 2 and p.liste(soeg="3")[0]["varenr"] == "10"
    with pytest.raises(IkkeVareliste, match="allerede indlæst"):
        p.indlaes(Vareliste(date(2026, 12, 1), [vare("10", (1, "S", 0))]))
    with pytest.raises(IkkeVareliste, match="Nulskip"):
        p.indlaes(Vareliste(date(2026, 12, 3), [vare("10", (1, "S", 4))]))
    p.indlaes(Vareliste(date(2026, 12, 3), [vare("10", (7, "GRØN", 0))]))  # samme varenr., andre EDB-numre: en anden vare
    assert [v["ens"] for v in p.liste(soeg="10")] == [2, 2]


def test_listen_har_hele_familien_med(tmp_path):
    p = Produkter(tmp_path)
    p.indlaes(Vareliste(date(2026, 12, 1), [vare("10", (1, "SORT/S", 0), (2, "SORT/M", 1)), vare("20", (5, "RØD", 0))]))
    assert [[x["tekst"] for x in v["variantliste"]] for v in p.liste()] == [["SORT/S", "SORT/M"], ["RØD"]]


def test_ean(tmp_path):
    from src.butiksdata.produkter import ddd_ean
    assert ddd_ean(97263) == "2999000972630" and ddd_ean(97270) == "2999000972708"  # set i DDD på viada bluse
    p = Produkter(tmp_path)
    liste = Vareliste(date(2026, 12, 1), [vare("17003", (97263, "BLACK/XS", 0), (97264, "BLACK/S", 1))])
    p.indlaes(liste)
    assert p.saet_ean(1, [("Black", "XS", "2999000972630"), ("BLACK", "S", "5714015477195"), ("BLACK", "XXL", "2999000972685")]) == 2
    p.indlaes(liste)  # en ny vareliste sletter ikke de læste numre
    assert [v["ean"] for v in p.hent(1)["variantliste"]] == ["2999000972630", "5714015477195"]
    assert all(p.liste(soeg=s) for s in ("5714015477195", "2999000972630", "97264")) and not p.liste(soeg="5714015477196")
    with pytest.raises(ValueError):
        p.saet_ean(1, [("BLACK", "XS", "2999000972647")])


def test_raekkefoelge_fra_ddd(tmp_path):
    from src.butiksdata.produkter import sorter
    p = Produkter(tmp_path)
    navne = ("RØD/L", "RØD/S", "BLÅ/HVID/M", "BLÅ/HVID/S", "RØD/M")
    p.indlaes(Vareliste(date(2026, 12, 1), [vare("1", *((i, t, 0) for i, t in enumerate(navne)))]))

    def vis(efter=""):
        return [v["tekst"] for v in sorter(p.hent(1), efter)["variantliste"]]
    assert vis() == ["RØD/L", "RØD/S", "BLÅ/HVID/S", "RØD/M", "BLÅ/HVID/M"]  # DDD er ikke læst: varelistens rækkefølge
    p.saet_ean(1, [(f, s, "") for f in ("Blå/Hvid", "RØD") for s in ("XS", "S", "M", "L")])
    assert vis() == ["BLÅ/HVID/S", "RØD/S", "BLÅ/HVID/M", "RØD/M", "RØD/L"]
    assert vis("farve") == ["BLÅ/HVID/S", "BLÅ/HVID/M", "RØD/S", "RØD/M", "RØD/L"]


def test_kun_aendrede_varer_slaas_op_igen(tmp_path):
    from datetime import timedelta
    from src.butiksdata.webshop_robot import Bevaegelser
    from src.db import iso, nu
    p = Produkter(tmp_path)

    def liste(dag, *antal):
        return Vareliste(date(2026, 12, dag), [vare(str(n), (n, "SORT/S", a)) for n, a in enumerate(antal)])
    p.indlaes(liste(1, 3, 3, 0))
    for v in p.liste():
        p.saet_web(v["id"], "ja", laest=True)
        p.saet_opslag(v["id"], Bevaegelser(0, None, None, None, None, {"felter": {}, "bevaegelser": {}, "varianter": None}))
    assert p.naeste_til_natten(50) == ("", [])
    p.indlaes(liste(2, 3, 2, 0))
    art, varer = p.naeste_til_natten(50)
    assert art == "datoer" and [v["varenr"] for v in varer] == ["1"]
    p.saet_opslag(varer[0]["id"], Bevaegelser(2, None, None, None, None, {"felter": {}, "bevaegelser": {}, "varianter": None}))
    assert p.naeste_til_natten(50) == ("", [])
    # Måneden er skiftet: alle varer på lager læses igen, også dem uden salg
    with p.db.forbindelse() as c:
        c.execute("UPDATE produkt SET opslag_tid=?", (iso(nu() - timedelta(days=32)),))
    assert sorted(v["varenr"] for v in p.naeste_til_natten(50)[1]) == ["0", "1"]
