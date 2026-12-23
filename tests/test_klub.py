import re

import pytest
from fastapi.testclient import TestClient

from src.config import hent_indstillinger
from src.loyalitet.klub import Klub, KlubFejl, klip_for_beloeb, kr_til_oere, normaliser_mobil


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    return hent_indstillinger()


@pytest.fixture
def klub(ind):
    return Klub(ind)


def aktivt_medlem(klub, navn="Helle Jensen", mobil="20304050", email=None):
    mid = klub.opret_medlem(navn, mobil, email, status="afventer", oprettet_af="test")
    klub.aktiver(mid, {"medlem": True, "sms_status": True}, "test")
    return mid


def test_klipregler():
    assert klip_for_beloeb(kr_til_oere("349,95")) == 0
    assert klip_for_beloeb(kr_til_oere("400")) == 1
    assert klip_for_beloeb(kr_til_oere("450")) == 1
    assert klip_for_beloeb(kr_til_oere("740")) == 2
    assert klip_for_beloeb(kr_til_oere("3.500")) == 10


def test_mobil():
    assert normaliser_mobil("20 30 40 50") == "4520304050"
    assert normaliser_mobil("+45 20304050") == "4520304050"
    with pytest.raises(KlubFejl):
        normaliser_mobil("1234")


def test_ingen_overfoersel_mellem_koeb(klub):
    mid = aktivt_medlem(klub)
    klub.registrer_koeb(mid, 45000, "test")
    klub.registrer_koeb(mid, 30000, "test")
    assert klub.status(mid).klip == 1


def test_gavekort_ved_10_klip_og_kun_en_indloesning(klub):
    mid = aktivt_medlem(klub)
    for _ in range(9):
        klub.registrer_koeb(mid, 40000, "test")
    assert klub.status(mid).klip == 9 and not klub.status(mid).gavekort
    res = klub.registrer_koeb(mid, 74000, "test")  # 2 klip: 10 bruges, 1 tilbage
    assert len(res["nye_gavekort"]) == 1
    s = klub.status(mid)
    assert s.klip == 1 and len(s.gavekort) == 1
    g = s.gavekort[0]
    assert re.fullmatch(r"LS-[A-Z2-9]{4}-[A-Z2-9]{4}", g["kode"])
    klub.indloes(g["id"], "test")
    with pytest.raises(KlubFejl, match="allerede brugt"):
        klub.indloes(g["id"], "test")
    beskeder = [b["tekst"] for b in klub.udbakke()]
    assert any("gavekort på 350 kr" in t for t in beskeder)
    assert any("er nu brugt" in t for t in beskeder)


def test_retur_fjerner_klip(klub):
    mid = aktivt_medlem(klub)
    klub.registrer_koeb(mid, 80000, "test")  # 2 klip
    koeb_id = klub.koebsliste(mid)[0]["id"]
    res = klub.registrer_retur(koeb_id, 40000, "test")  # 400 kr tilbage = 1 klip
    assert res["fjernet"] == 1 and klub.status(mid).klip == 1
    klub.registrer_retur(koeb_id, 40000, "test")
    assert klub.status(mid).klip == 0
    with pytest.raises(KlubFejl):
        klub.registrer_retur(koeb_id, 100, "test")


def test_afventende_kunde_faar_ingen_sms_foer_bekraeftelse(klub):
    mid = klub.opret_medlem("Anette Test", "30405060", None, status="afventer", oprettet_af="test")
    klub.send_bekraeftelse(klub.hent(mid))
    klub.registrer_koeb(mid, 40000, "test")
    tekster = [b["tekst"] for b in klub.udbakke()]
    assert len(tekster) == 1 and "Bekræft" in tekster[0]


def test_afmeld_stopper_sms(klub):
    mid = aktivt_medlem(klub)
    klub.saet_samtykke(mid, "sms_status", False, "test")
    klub.registrer_koeb(mid, 40000, "test")
    assert klub.udbakke() == []


def test_slet_medlem_anonymiserer_gavekort(klub):
    mid = aktivt_medlem(klub)
    klub.registrer_koeb(mid, 350000, "test")
    gid = klub.status(mid).gavekort[0]["id"]
    klub.slet_medlem(mid, "test")
    assert klub.hent(mid) is None
    g = klub.gavekort_via_id(gid)
    assert g["navn"] == "Slettet kunde" and g["status"] == "annulleret" and g["medlem_id"] is None
    assert klub.udbakke() == []


def test_hele_flowet_i_browseren(ind):
    from src.app import lav_app
    app = lav_app(ind)
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        def csrf(html):
            return re.search(r'name="csrf" value="([^"]+)"', html).group(1)

        # Kunde tilmelder sig via QR
        side = c.get("/k/tilmeld").text
        r = c.post("/k/tilmeld", data={"csrf": csrf(side), "navn": "Brian Test", "mobil": "11223344",
                                       "medlem": "ja", "sms_status": "ja"})
        assert r.status_code == 200 and "Indtast koden" in r.text
        kode = re.search(r"er (\d{6})", app.state.klub.udbakke()[0]["tekst"]).group(1)
        r = c.post("/k/kode", data={"csrf": csrf(r.text), "formaal": "tilmeld", "kode": kode})
        assert "Velkommen" in r.text and "0 klip" in r.text

        # Personale logger ind, giver klip og indløser
        c2 = TestClient(app)
        r = c2.get("/loyalitet")
        assert "Log ind" in r.text
        r = c2.post("/login", data={"csrf": csrf(r.text), "brugernavn": "brian", "kodeord": "hemmeligt-kodeord", "videre": "/loyalitet"})
        assert "Find kunde" in r.text
        r = c2.get("/loyalitet?q=11223344")
        mid = int(re.search(r"/loyalitet/kunde/(\d+)", r.text).group(1))
        r = c2.post(f"/loyalitet/kunde/{mid}/koeb", data={"csrf": csrf(r.text), "beloeb": "3500"})
        assert "Nyt gavekort" in r.text and "Indløs gavekort" in r.text
        gid = int(re.search(r"/loyalitet/gavekort/(\d+)/indloes", r.text).group(1))
        token = app.state.klub.gavekort_via_id(gid)["token"]
        assert "Brian Test" in c.get(f"/g/{token}").text
        assert c.get(f"/g/{token}.pdf").content.startswith(b"%PDF")
        r = c2.post(f"/loyalitet/gavekort/{gid}/indloes", data={"csrf": csrf(r.text)})
        assert "Husk nu trin 2" in r.text
        assert "BRUGT" in c.get(f"/g/{token}").text
        # Uden login: ingen adgang
        assert "Log ind" in TestClient(app).get(f"/loyalitet/kunde/{mid}").text


def test_bekraeftelse_og_status_paa_mail(klub):
    mid = klub.opret_medlem("Mette Mail", "50607080", "mette@example.com", status="afventer", oprettet_af="test")
    klub.send_bekraeftelse(klub.hent(mid), "mail")
    b = klub.udbakke()[0]
    assert b["kanal"] == "mail" and b["modtager"] == "mette@example.com" and "/bekraeft" in b["tekst"]
    klub.aktiver(mid, {"medlem": True, "mail_status": True}, "test")
    klub.registrer_koeb(mid, 40000, "test")
    b = klub.udbakke()[0]
    assert b["kanal"] == "mail" and "1 klip" in b["emne"]
    assert not any(x["kanal"] == "sms" for x in klub.udbakke())


def test_tilmelding_med_kode_paa_mail(ind):
    from src.app import lav_app
    app = lav_app(ind)
    with TestClient(app) as c:
        side = c.get("/k/tilmeld").text
        t = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
        r = c.post("/k/tilmeld", data={"csrf": t, "navn": "Mail Test", "mobil": "22334455", "email": "mt@example.com",
                                       "medlem": "ja", "mail_status": "ja", "kode_via": "mail"})
        assert "mt@example.com" in r.text
        b = app.state.klub.udbakke()[0]
        assert b["kanal"] == "mail"
        kode = re.search(r"<b>(\d{6})</b>", b["tekst"]).group(1)
        r = c.post("/k/kode", data={"csrf": t, "formaal": "tilmeld", "kode": kode})
        assert "Velkommen" in r.text
        # Et nummer, der allerede er medlem, kan ikke overtages via en anden e-mail
        r = c.post("/k/tilmeld", data={"csrf": t, "navn": "Fremmed Person", "mobil": "22334455", "email": "fremmed@example.com",
                                       "medlem": "ja", "kode_via": "mail"})
        assert "allerede tilmeldt" in r.text, re.findall(r"class=\"besked[^>]*>[^<]*", r.text)


def test_plakat_pdf(ind):
    from src.loyalitet.plakat_pdf import lav_plakat
    assert lav_plakat("https://livogstiil.closio.cloud/k/tilmeld").startswith(b"%PDF")


def test_kundeaften_tilmelding_pladser_og_afmelding(ind):
    from src.app import lav_app
    app = lav_app(ind)
    app.state.brugere.opret("anette", "Anette", "personale", "hemmeligt-kodeord")
    with TestClient(app) as c:
        def csrf(html):
            return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        r = c.get("/login")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "anette", "kodeord": "hemmeligt-kodeord", "videre": "/loyalitet/kundeaftener"})
        r = c.post("/loyalitet/kundeaftener", data={"csrf": csrf(r.text), "titel": "Forårsnyheder", "start": "2099-03-12T18:30", "max_pladser": "3"})
        assert "Forårsnyheder" in r.text and "torsdag d. 12. marts kl. 18.30" in r.text
        assert c.get("/loyalitet/kundeaftener/del/billede.png").content[:4] == b"\x89PNG"
        aid = app.state.kundeaftener.kommende()[0]["id"]

        k = TestClient(app)
        side = k.get("/k/kundeaften").text
        assert "Forårsnyheder" in side
        r = k.post("/k/kundeaften", data={"csrf": csrf(side), "navn": "Helle Jensen", "mobil": "20304050", "antal": "2",
                                          "aften": str(aid), "samtykke": "ja", "klub": "ja"})
        assert "Du er tilmeldt" in r.text
        token = r.url.path.rsplit("/", 1)[1]
        r2 = k.post("/k/kundeaften", data={"csrf": csrf(r.text), "navn": "Pia Holm", "mobil": "40506070", "antal": "2",
                                           "aften": str(aid), "samtykke": "ja"})
        assert "ikke plads" in r2.text
        assert app.state.klub.hent_via_mobil("4520304050")["status"] == "afventer"
        tid = app.state.kundeaftener.gruppe(token)[0]["id"]
        r = k.post(f"/k/kundeaften/{token}/afmeld/{tid}", data={"csrf": csrf(r.text)})
        assert "afmeldt" in r.text
        assert app.state.kundeaftener.hent(aid)["tilmeldte"] == 0
        assert "Helle Jensen" in c.get(f"/loyalitet/kundeaftener/{aid}/deltagere.csv").text


def test_ingen_dubletter_profil_opdateres(ind):
    from src.app import lav_app
    app = lav_app(ind)
    k = app.state.klub
    mid = k.opret_medlem("Brian R", "40457277", None, status="afventer", oprettet_af="personale: test")
    with pytest.raises(KlubFejl):
        k.opret_medlem("Brian igen", "40 45 72 77", None, status="afventer", oprettet_af="test")
    k.opret_medlem("Anden", "11112222", "fælles@example.com", status="afventer", oprettet_af="test")
    with pytest.raises(KlubFejl, match="E-mailadressen bruges"):
        k.opret_medlem("Tredje", "33334444", "FÆLLES@example.com", status="afventer", oprettet_af="test")
    with TestClient(app) as c:
        side = c.get("/k/tilmeld").text
        t = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
        c.post("/k/tilmeld", data={"csrf": t, "navn": "Brian Rasmussen", "mobil": "40457277", "email": "brian@example.com",
                                   "medlem": "ja", "sms_status": "ja", "kode_via": "sms"})
        kode = re.search(r"er (\d{6})", k.udbakke()[0]["tekst"]).group(1)
        r = c.post("/k/kode", data={"csrf": t, "formaal": "tilmeld", "kode": kode})
        assert "Du findes allerede" in r.text and "Brian R" in r.text
        r = c.post("/k/tilmeld/findes", data={"csrf": t, "valg": "opdater", "accepter": "ja"})
        assert "godkendt vilkårene" in r.text
    m = k.hent(mid)
    assert m["status"] == "aktiv" and m["navn"] == "Brian Rasmussen" and m["email"] == "brian@example.com"
    with k.db.forbindelse() as con:
        assert con.execute("SELECT COUNT(*) FROM medlemmer WHERE mobil='4540457277'").fetchone()[0] == 1


def test_mine_oplysninger_er_laesbare(ind):
    from src.app import lav_app
    app = lav_app(ind)
    k = app.state.klub
    mid = aktivt_medlem(k)
    k.registrer_koeb(mid, 45000, "test")
    with TestClient(app) as c:
        r = c.get(f"/k/{k.hent(mid)['side_token']}/oplysninger")
        assert "Det har vi gemt om dig" in r.text and "Helle Jensen" in r.text and "450 kr" in r.text


def test_kundeaften_kun_medlemmer_eget_link_ret_og_slet(ind):
    from src.app import lav_app
    app = lav_app(ind)
    app.state.brugere.opret("anette", "Anette", "personale", "hemmeligt-kodeord")
    klub = app.state.klub
    medlem = aktivt_medlem(klub, "Helle Jensen", "20304050")
    with TestClient(app) as c:
        def csrf(html):
            return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        r = c.get("/login")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "anette", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/loyalitet/kundeaftener"})
        r = c.post("/loyalitet/kundeaftener", data={"csrf": csrf(r.text), "titel": "VIP-aften", "start": "2099-05-01T18:00",
                                                     "maalgruppe": "medlemmer"})
        assert "kun medlemmer" in r.text
        a = app.state.kundeaftener.kommende()[0]
        assert c.get(f"/loyalitet/kundeaftener/{a['id']}/qr.png").content[:4] == b"\x89PNG"
        assert c.get(f"/loyalitet/kundeaftener/{a['id']}/billede.png").content[:4] == b"\x89PNG"
        assert c.get("/loyalitet/kundeaftener/del/qr.png").status_code == 200

        k = TestClient(app)
        assert "VIP-aften" not in k.get("/k/kundeaften").text  # ikke på den fælles side
        side = k.get(f"/k/kundeaften/aften/{a['link_token']}").text
        assert "VIP-aften" in side and "kun for medlemmer" in side
        r = k.post(f"/k/kundeaften/aften/{a['link_token']}", data={"csrf": csrf(side), "navn": "Pia Holm", "mobil": "40506070",
                                                                    "antal": "1", "aften": str(a["id"]), "samtykke": "ja"})
        assert "kun for medlemmer" in r.text and app.state.kundeaftener.hent(a["id"])["tilmeldte"] == 0
        r = k.post(f"/k/kundeaften/aften/{a['link_token']}", data={"csrf": csrf(side), "navn": "Helle Jensen", "mobil": "20304050",
                                                                    "antal": "2", "aften": str(a["id"]), "samtykke": "ja"})
        assert "Du er tilmeldt" in r.text
        assert app.state.kundeaftener.deltagere(a["id"])[0]["medlem"] == 1

        side = c.get(f"/loyalitet/kundeaftener/{a['id']}").text
        r = c.post(f"/loyalitet/kundeaftener/{a['id']}/ret", data={"csrf": csrf(side), "titel": "VIP-aften med bobler",
                                                                    "start": "2099-05-02T19:00", "maalgruppe": "medlemmer"})
        assert "VIP-aften med bobler" in r.text and "2099-05-02T19:00" in r.text
        r = c.post(f"/loyalitet/kundeaftener/{a['id']}/slet", data={"csrf": csrf(r.text), "giv_besked": "ja"})
        assert "Sæt flueben" in r.text
        r = c.post(f"/loyalitet/kundeaftener/{a['id']}/slet", data={"csrf": csrf(r.text), "giv_besked": "ja", "bekraeft": "ja"})
        assert "1 tilmeldte har fået besked" in r.text
        assert app.state.kundeaftener.hent(a["id"]) is None
        assert any("aflyse" in b["tekst"] for b in klub.udbakke())
    assert medlem


def test_mail_ikke_sat_op_giver_sms(ind):
    ind.testtilstand = False
    ind.gatewayapi_token = ""  # sms lander i udbakken, intet sendes
    klub = Klub(ind)
    assert not klub.afsender.mail_klar
    mid = klub.opret_medlem("Helle Jensen", "20304050", "helle@example.com", status="afventer", oprettet_af="test")
    klub.send_bekraeftelse(klub.hent(mid), "mail")
    assert klub.udbakke()[0]["kanal"] == "sms"


def test_kundeportal_kodeord_profil_mobil_og_aftener(ind):
    from src.app import lav_app
    app = lav_app(ind)
    klub = app.state.klub
    mid = aktivt_medlem(klub, "Helle Jensen", "20304050", "helle@example.com")
    klub.registrer_koeb(mid, 40000, "Anette", bon_nr="12345")
    klub.registrer_koeb(mid, 36000, "Anette")
    aid = app.state.kundeaftener.opret("Forårsaften", "2099-03-12T18:30", "", "")
    vip = app.state.kundeaftener.opret("VIP", "2099-04-12T18:30", "", "", "medlemmer")
    app.state.kundeaftener.tilmeld("Helle Jensen", "20304050", "", 2, [aid])
    m = klub.hent(mid)
    with TestClient(app) as c:
        def csrf(html):
            return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
        side = c.get(f"/k/{m['side_token']}").text
        assert "Forårsaften" in side and "Butikken, bon 12345" in side and "tilført manuelt" in side
        assert "VIP" in side  # medlemsaften vises med tilmeldingslink
        # Kodeord
        r = c.post(f"/k/{m['side_token']}/kodeord", data={"csrf": csrf(side), "kodeord": "hemmelig1", "kodeord2": "hemmelig2"})
        assert "ikke ens" in r.text
        r = c.post(f"/k/{m['side_token']}/kodeord", data={"csrf": csrf(r.text), "kodeord": "hemmelig1", "kodeord2": "hemmelig1"})
        assert "kodeord er gemt" in r.text
        ny = TestClient(app)
        log = ny.get("/k/login").text
        r = ny.post("/k/login/kodeord", data={"csrf": csrf(log), "login": "helle@example.com", "kodeord": "forkert!!"})
        assert "Forkert" in r.text
        r = ny.post("/k/login/kodeord", data={"csrf": csrf(log), "login": "20 30 40 50", "kodeord": "hemmelig1"})
        assert "Hej Helle" in r.text
        # Profil
        r = c.post(f"/k/{m['side_token']}/profil", data={"csrf": csrf(side), "navn": "Helle B. Jensen", "email": "helle@example.com",
                                                          "adresse": "Houmeden 1, 8900 Randers C"})
        assert klub.hent(mid)["adresse"] == "Houmeden 1, 8900 Randers C" and klub.hent(mid)["navn"] == "Helle B. Jensen"
        # Afmeld kundeaften
        tid = app.state.kundeaftener.for_mobil("4520304050")[0]["id"]
        c.post(f"/k/{m['side_token']}/kundeaften/{tid}/afmeld", data={"csrf": csrf(side)})
        assert not app.state.kundeaftener.for_mobil("4520304050")
        # Skift mobil med kode
        r = c.post(f"/k/{m['side_token']}/mobil", data={"csrf": csrf(side), "mobil": "60708090"})
        kode = re.search(r"\b(\d{6})\b", klub.udbakke()[0]["tekst"]).group(1)
        assert klub.udbakke()[0]["modtager"] == "4560708090"
        c.post(f"/k/{m['side_token']}/mobil/kode", data={"csrf": csrf(r.text), "kode": "000000" if kode != "000000" else "111111"})
        assert klub.hent(mid)["mobil"] == "4520304050"
        r = c.post(f"/k/{m['side_token']}/mobil/kode", data={"csrf": csrf(r.text), "kode": kode})
        assert klub.hent(mid)["mobil"] == "4560708090" and "60 70 80 90" in r.text


def test_kvittering_paa_mail_i_stedet_for_sms(klub):
    mid = klub.opret_medlem("Helle Jensen", "20304050", "helle@example.com", status="afventer", oprettet_af="test")
    klub.aktiver(mid, {"medlem": True, "mail_status": True, "sms_status": True}, "test")
    res = klub.registrer_koeb(mid, 75000, "Anette", bon_nr="4711")
    assert res["besked"] == "mail"
    sendt = klub.udbakke()
    assert [b["kanal"] for b in sendt] == ["mail"]
    assert "750 kr" in sendt[0]["tekst"] and "bon 4711" in sendt[0]["tekst"] and "2 af 10" in sendt[0]["tekst"]


def test_soegning_fra_3_tegn_i_navn_mobil_og_email(klub):
    aktivt_medlem(klub, "Anette Rasmussen", "41817277", "anette@livogstiil.dk")
    aktivt_medlem(klub, "Brian Rasmussen", "40457277")
    aktivt_medlem(klub, "Helle Jensen", "20304050")
    navne = lambda q: [m["navn"] for m in klub.soeg(q)]  # noqa: E731
    assert navne("") == [] and navne("an") == []
    assert navne("ras") == ["Anette Rasmussen", "Brian Rasmussen"]
    assert navne("sen") == ["Anette Rasmussen", "Brian Rasmussen", "Helle Jensen"]
    assert navne("tte") == ["Anette Rasmussen"]
    assert navne("an ras") == ["Anette Rasmussen", "Brian Rasmussen"]
    assert navne("ane ras") == ["Anette Rasmussen"]
    assert navne("40 45") == ["Brian Rasmussen"]
    assert navne("7277") == ["Anette Rasmussen", "Brian Rasmussen"]
    assert navne("livogstiil") == ["Anette Rasmussen"]
    with pytest.raises(KlubFejl):
        klub.opret_testkunder()  # kun i testmiljøet


def test_fornavn_og_efternavn(ind, klub):
    mid = klub.opret_medlem(None, "20304050", None, status="afventer", oprettet_af="test",
                            fornavn=" Anne  Marie ", efternavn="Hansen")
    m = klub.hent(mid)
    assert (m["navn"], m["fornavn"], m["efternavn"]) == ("Anne Marie Hansen", "Anne Marie", "Hansen")
    with pytest.raises(KlubFejl, match="efternavn"):
        klub.opret_medlem(None, "20304051", None, status="afventer", oprettet_af="test", fornavn="Helle", efternavn="")
    klub.opdater_kontakt(mid, None, None, "test", fornavn="Anne-Marie", efternavn="Hansen Berg")
    assert klub.hent(mid)["navn"] == "Anne-Marie Hansen Berg"
    # Gamle kunder med ét navnefelt deles automatisk
    with klub.db.forbindelse() as c:
        c.execute("UPDATE medlemmer SET fornavn=NULL, efternavn=NULL, navn='Brian Rasmussen' WHERE id=?", (mid,))
    k2 = Klub(ind)
    assert (k2.hent(mid)["fornavn"], k2.hent(mid)["efternavn"]) == ("Brian", "Rasmussen")


def test_kundeaftener_aktuelle_og_tidligere(ind):
    from datetime import timedelta
    from src.app import lav_app
    from src.db import DK, iso, nu
    app = lav_app(ind)
    ka = app.state.kundeaftener
    idag = nu().astimezone(DK).replace(hour=0, minute=30, second=0, microsecond=0)
    with ka.db.forbindelse() as c:
        for titel, t in (("Gammel aften", idag - timedelta(days=40)), ("I aftes", idag - timedelta(hours=2)),
                         ("I dag tidligt", idag), ("Næste uge", idag + timedelta(days=7))):
            c.execute("INSERT INTO kundeaftener (titel, start, aktiv, oprettet, link_token) VALUES (?,?,1,?,?)",
                      (titel, iso(t), iso(nu()), titel))
    assert [a["titel"] for a in ka.alle()] == ["I dag tidligt", "Næste uge"]
    assert [a["titel"] for a in ka.alle("tidligere")] == ["I aftes", "Gammel aften"]
    assert len(ka.alle("alle")) == 4
    app.state.brugere.opret("anette", "Anette", "personale", "hemmeligt-kodeord")
    with TestClient(app) as c:
        r = c.get("/login")
        c.post("/login", data={"csrf": re.search(r'name="csrf" value="([^"]+)"', r.text).group(1),
                               "brugernavn": "anette", "kodeord": "hemmeligt-kodeord"})
        side = c.get("/loyalitet/kundeaftener").text
        assert "Næste uge" in side and "Gammel aften" not in side and 'id="ny-aften" hidden' in side
        side = c.get("/loyalitet/kundeaftener?vis=tidligere").text
        assert "Gammel aften" in side and "Næste uge" not in side


def test_kundeklubnummer_fortloebende_8_cifre_genbruges_aldrig(ind, klub):
    a = klub.opret_medlem("Anne Hansen", "20304050", None, status="afventer", oprettet_af="test")
    b = klub.opret_medlem("Bo Jensen", "20304051", None, status="afventer", oprettet_af="test")
    na, nb = klub.hent(a)["klubnr"], klub.hent(b)["klubnr"]
    assert (na, nb) == (10000001, 10000002)
    with klub.db.forbindelse() as c:
        c.execute("DELETE FROM medlemmer WHERE id=?", (b,))
    c_ = klub.opret_medlem("Cille Holm", "20304052", None, status="afventer", oprettet_af="test")
    assert klub.hent(c_)["klubnr"] == 10000003
    assert [m["navn"] for m in klub.soeg("10000003")] == ["Cille Holm"]
    # Gamle kunder uden nummer får et ved opstart
    with klub.db.forbindelse() as c:
        c.execute("UPDATE medlemmer SET klubnr=NULL WHERE id=?", (a,))
    assert Klub(ind).hent(a)["klubnr"] == 10000004


def test_min_side_viser_sociale_feed(ind, monkeypatch):
    import sys, types
    from src.app import lav_app
    app = lav_app(ind)
    m = aktivt_medlem(app.state.klub, "Helle Jensen", "20304050")
    with TestClient(app) as c:
        side = c.get(f"/k/{app.state.klub.hent(m)['side_token']}").text
        assert 'id="foelg-os"' in side and "https://www.instagram.com/livogstiil/" in side
        modul = types.ModuleType("src.sociale_medier")
        modul.feed_blok = lambda app: '<div class="feed">Seneste opslag</div>'
        monkeypatch.setitem(sys.modules, "src.sociale_medier", modul)
        side = c.get(f"/k/{app.state.klub.hent(m)['side_token']}").text
        assert 'id="foelg-os"' in side and '<div class="feed">Seneste opslag</div>' in side
        modul.feed_blok = lambda app: 1 / 0
        assert c.get(f"/k/{app.state.klub.hent(m)['side_token']}").status_code == 200


def test_hjemmeskaerm_ikon_og_manifest(ind):
    import io
    import json
    from PIL import Image
    from src.app import lav_app
    app = lav_app(ind)
    m = aktivt_medlem(app.state.klub)
    token = app.state.klub.hent(m)["side_token"]
    app.state.brugere.opret("brian", "Brian", "ejer", "hemmeligt-kodeord")
    with TestClient(app) as c:
        for s in (180, 192, 512):
            assert Image.open(io.BytesIO(c.get(f"/app-ikon-{s}.png").content)).size == (s, s)
        assert c.get("/app-ikon-77.png").status_code == 404
        assert "attachment" in c.get("/app-ikon.png").headers["content-disposition"]
        mf = json.loads(c.get(f"/k/{token}/manifest.webmanifest").text)
        assert mf["start_url"] == f"/k/{token}" and mf["display"] == "standalone"
        assert c.get("/k/forkert-token/manifest.webmanifest").status_code == 404
        side = c.get(f"/k/{token}").text
        assert f'/k/{token}/manifest.webmanifest' in side and 'id="hjemmeskaerm"' in side
        mf = json.loads(c.get("/manifest.webmanifest").text)
        assert mf["start_url"] == "/" and mf["name"] == mf["short_name"] == "Liv & Stiil Portal"
        # kundernes genvej beholder navnet
        assert json.loads(c.get(f"/k/{token}/manifest.webmanifest").text)["short_name"] == "Liv & Stiil"
        assert 'apple-mobile-web-app-title" content="Liv &amp; Stiil"' in side
        r = c.get("/login")
        c.post("/login", data={"csrf": re.search(r'name="csrf" value="([^"]+)"', r.text).group(1),
                               "brugernavn": "brian", "kodeord": "hemmeligt-kodeord"})
        side = c.get("/indstillinger/billeder").text
        assert 'id="app-ikon"' in side
        mf = json.loads(c.get("/dashboard.webmanifest").text)
        assert mf["start_url"] == "/dashboard" and mf["short_name"] == "Dashboard" and mf["id"] != "/"
        assert mf["icons"][0]["src"].startswith("/app-ikon-dashboard-192.png")
        assert json.loads(c.get("/manifest.webmanifest").text)["icons"][0]["src"].startswith("/app-ikon-portal-192.png")
        assert json.loads(c.get(f"/k/{token}/manifest.webmanifest").text)["icons"][0]["src"].startswith("/app-ikon-192.png")
        assert 'href="/app-ikon-180.png"' in c.get(f"/k/{token}").text
        for v in ("portal", "dashboard"):
            assert Image.open(io.BytesIO(c.get(f"/app-ikon-{v}-512.png").content)).size == (512, 512)
        assert c.get("/app-ikon-loyalty-512.png").status_code == 404 and c.get("/app-ikon-ukendt-512.png").status_code == 404
        dash = c.get("/dashboard").text
        assert 'href="/app-ikon-dashboard-180.png"' in dash
        assert 'href="/dashboard.webmanifest"' in dash and 'href="/manifest.webmanifest"' not in dash
        assert 'apple-mobile-web-app-title" content="Dashboard"' in dash and "Læg Dashboard på hjemmeskærmen" in dash
        konto = c.get("/konto").text
        assert 'id="hjemmeskaerm" data-altid="1"' in konto and "Læg Liv &amp; Stiil Portal på hjemmeskærmen" in konto
        assert 'apple-mobile-web-app-title" content="Liv &amp; Stiil Portal"' in konto
        csrf = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
        buf = io.BytesIO()
        Image.new("RGB", (300, 200), (200, 0, 0)).save(buf, "PNG")
        c.post("/indstillinger/billeder/app-ikon", data={"csrf": csrf}, files={"billede": ("i.png", buf.getvalue(), "image/png")})
        assert app.state.appikon.eget()
        assert Image.open(io.BytesIO(c.get("/app-ikon-192.png").content)).getpixel((96, 96)) == (200, 0, 0)
        c.post("/indstillinger/billeder/app-ikon/nulstil", data={"csrf": csrf})
        assert not app.state.appikon.eget()
        assert 'id="hjemmeskaerm"' in c.get("/").text


def test_postnr_og_by_og_raekkefoelge_paa_min_side(ind, klub):
    mid = aktivt_medlem(klub)
    klub.opdater_kontakt(mid, None, None, "test", adresse="Houmeden 6", postnr="8900", bynavn=" Randers  C ",
                         fornavn="Helle", efternavn="Jensen")
    m = klub.hent(mid)
    assert (m["adresse"], m["postnr"], m["bynavn"]) == ("Houmeden 6", "8900", "Randers C")
    with pytest.raises(KlubFejl, match="4 cifre"):
        klub.opdater_kontakt(mid, None, None, "test", postnr="89", fornavn="Helle", efternavn="Jensen")
    from src.app import lav_app
    app = lav_app(ind)
    with TestClient(app) as c:
        side = c.get(f"/k/{m['side_token']}").text
        orden = [side.index(x) for x in ('id="kundeaftener"', 'id="oplysninger"', 'id="samtykker"', 'id="dine-data"')]
        assert orden == sorted(orden)
        assert 'name="postnr"' in side and 'value="Randers C"' in side
        assert "8900 Randers C" in c.get(f"/k/{m['side_token']}/oplysninger").text


def test_hjemmeskaerm_boks_oeverst_til_genvejen_er_lagt_ind(ind, klub):
    from src.app import lav_app
    app = lav_app(ind)
    m = klub.hent(aktivt_medlem(app.state.klub))
    with TestClient(app) as c:
        side = c.get(f"/k/{m['side_token']}").text
        assert side.index('id="hjemmeskaerm"') < side.index('id="kundeaftener"')
        csrf = re.search(r'data-csrf="([^"]+)"', side).group(1)
        assert c.post(f"/k/{m['side_token']}/hjemmeskaerm", data={"csrf": csrf}).status_code == 204
        side = c.get(f"/k/{m['side_token']}").text
        assert side.index('id="hjemmeskaerm"') > side.index('id="samtykker"') and 'data-bund="1"' in side


def test_min_side_kundeaftener_kommende_og_tilmeldte(ind, klub):
    from datetime import timedelta
    from src.app import lav_app
    from src.db import iso, nu
    app = lav_app(ind)
    m = klub.hent(aktivt_medlem(app.state.klub))
    ka = app.state.kundeaftener
    aid = ka.opret("Forårsnyheder", iso(nu() + timedelta(days=10))[:16], "Bobler", "2", "alle")
    with TestClient(app) as c:
        side = c.get(f"/k/{m['side_token']}").text
        csrf = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
        assert f"/kundeaften/tilmeld/{aid}" in side and "Du er ikke tilmeldt" in side
        c.post(f"/k/{m['side_token']}/kundeaften/tilmeld/{aid}", data={"csrf": csrf, "antal": "2"})
        assert [t["antal"] for t in ka.for_mobil(m["mobil"])] == [2]
        side = c.get(f"/k/{m['side_token']}").text
        assert f"/kundeaften/tilmeld/{aid}" not in side and "&#10003; Forårsnyheder" in side


def test_glemt_kodeord_link_paa_mail_og_sms(ind):
    from src.app import lav_app
    app = lav_app(ind)
    k = app.state.klub
    m = k.hent(aktivt_medlem(k, email="helle@example.com"))
    k.saet_kodeord(m["id"], "gammeltkode1")
    with TestClient(app) as c:
        side = c.get("/k/login").text
        assert 'href="/k/glemt"' in side
        csrf = re.search(r'name="csrf" value="([^"]+)"', side).group(1)
        # Ukendt e-mail: samme svar, intet sendt
        foer = len(k.udbakke())
        assert "Hvis det hører til et medlem" in c.post("/k/glemt", data={"csrf": csrf, "login": "ukendt@example.com"}).text
        assert len(k.udbakke()) == foer
        for login, kanal in (("Helle@Example.com", "mail"), ("20 30 40 50", "sms")):
            c.post("/k/glemt", data={"csrf": csrf, "login": login, "kanal": kanal})
        # Mobilnummer skrevet, men mail valgt: linket går til kundens e-mail
        c.post("/k/glemt", data={"csrf": csrf, "login": "20304050", "kanal": "mail"})
        assert k.udbakke()[0]["kanal"] == "mail" and k.udbakke()[0]["modtager"] == "helle@example.com"
        nyeste = k.udbakke()[:3]
        assert {b["kanal"] for b in nyeste} == {"mail", "sms"}
        link = re.search(r"/k/nulstil/([\w-]+)", nyeste[0]["tekst"]).group(1)
        assert "Lav et nyt kodeord" in c.get(f"/k/nulstil/{link}").text
        r = c.post(f"/k/nulstil/{link}", data={"csrf": csrf, "kodeord": "nytkodeord9", "kodeord2": "nytkodeord9"}, follow_redirects=False)
        assert r.headers["location"] == f"/k/{m['side_token']}"
        assert k.log_ind_kodeord("20304050", "nytkodeord9") and not k.log_ind_kodeord("20304050", "gammeltkode1")
        # Begge links er nu brugt
        assert "udløbet eller allerede brugt" in c.get(f"/k/nulstil/{link}").text
