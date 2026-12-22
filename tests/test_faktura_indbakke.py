import base64
import json
import re

import httpx
import pytest
from fastapi.testclient import TestClient

from src.butiksdata import faktura_ai
from src.butiksdata.faktura_indbakke import FakturaIndbakke, dato_iso, find_leverandoer, match_filter
from src.butiksdata.varemodtagelse import Fejl, Varemodtagelser
from src.config import hent_indstillinger
from src.integrationer.postkasse import Postkasse, PostkasseFejl

PDF = b"%PDF-1.4 faktura"


@pytest.fixture
def ind(tmp_path, monkeypatch):
    monkeypatch.setenv("DATA_DIR", str(tmp_path / "data"))
    monkeypatch.setenv("TESTTILSTAND", "1")
    monkeypatch.setenv("BASE_URL", "http://test")
    return hent_indstillinger()


class FalskGraph:
    """Microsoft Graph i hukommelsen: én mappe 'Faktura' med mails, der kan flyttes til 'Behandlet'."""
    def __init__(self, mails, laese_ret=True):
        self.mails, self.laese_ret, self.flyttet, self.undermapper = mails, laese_ret, [], {}

    def __call__(self, req: httpx.Request) -> httpx.Response:
        u = req.url.path
        if "oauth2" in u:
            return httpx.Response(200, json={"access_token": "t"})
        if not self.laese_ret:
            return httpx.Response(403, json={})
        if u.endswith("/mailFolders") and req.method == "GET":
            return httpx.Response(200, json={"value": [{"id": "F1", "displayName": "Faktura"}]})
        if u.endswith("/mailFolders/F1/childFolders"):
            if req.method == "POST":
                self.undermapper["Behandlet"] = "B1"
                return httpx.Response(201, json={"id": "B1"})
            return httpx.Response(200, json={"value": [{"id": v} for v in self.undermapper.values()]})
        if u.endswith("/mailFolders/F1/messages"):
            return httpx.Response(200, json={"value": [{k: v for k, v in m.items() if k != "bilag"} for m in self.mails]})
        m = re.search(r"/messages/([^/]+)/(attachments|move)$", u)
        if m and m.group(2) == "attachments":
            mail = next(x for x in self.mails if x["id"] == m.group(1))
            return httpx.Response(200, json={"value": mail["bilag"]})
        if m and m.group(2) == "move":
            self.flyttet.append((m.group(1), json.loads(req.content)["destinationId"]))
            return httpx.Response(201, json={"id": "ny"})
        return httpx.Response(404, json={})


def mail(mid, afsender, *filer):
    return {"id": mid, "subject": "Faktura", "receivedDateTime": "2026-12-21T14:00:00Z", "hasAttachments": True,
            "from": {"emailAddress": {"address": afsender}},
            "bilag": [{"@odata.type": "#microsoft.graph.fileAttachment", "id": f"a{i}", "name": n,
                       "contentType": "application/pdf" if n.endswith(".pdf") else "image/png",
                       "contentBytes": base64.b64encode(PDF if n.endswith(".pdf") else b"x").decode()}
                      for i, n in enumerate(filer)]}


def svar(doktype="faktura", lev="DK Company A/S", nr="20556686"):
    return {"dokumenttype": doktype, "leverandoer": lev, "fakturanr": nr, "dato": "03-12-2026", "valuta": "DKK",
            "fragt": 0, "advarsler": [], "varer": [{"varenr": "777", "navn": "ny bluse", "kost": 100, "rrp": 299,
                                                   "varegruppe_nr": 212, "sortiment_nr": 4,
                                                   "farver": [{"farve": "black", "antal": [{"str": "S", "antal": 2}]}]}]}


def opsaet(ind, graph, svar_fra_ai):
    vm = Varemodtagelser(ind.data_dir)
    vm.gem_leverandoerer([(67, "b.young"), (3, "Continue")])
    vm.gem_liste("varegruppe", [(212, "Bluse")])
    vm.gem_liste("sortiment", [(4, "us str. XS-XXL")])
    pk = Postkasse("t", "c", "s", "info@livogstiil.dk", "Faktura", klient=httpx.Client(transport=httpx.MockTransport(graph)))
    ib = FakturaIndbakke(vm, ind.data_dir, pk, "sk-ant-test")
    ib.gem_regler({}, filter_aktiv=False)  # filteret testes for sig
    kø = list(svar_fra_ai)
    faktura_ai_laes = lambda pdf, n, vg, so: faktura_ai.tilpas(kø.pop(0), {212}, {4})  # noqa: E731
    return vm, ib, faktura_ai_laes


def test_hjaelpere():
    lev = [{"nr": 67, "navn": "b.young", "aktiv": 1}, {"nr": 3, "navn": "Continue", "aktiv": 0}]
    assert find_leverandoer("Continue ApS", lev) == 3 and find_leverandoer("B.Young", lev) == 67
    assert find_leverandoer("DK Company", lev) is None and find_leverandoer("DK Company", lev, {"dkcompany": 67}) == 67
    assert dato_iso("3-12-2026") == "2026-12-03" and dato_iso("2026-12-03") == "2026-12-03" and dato_iso("?") == ""


def test_indbakke_flow(ind, monkeypatch):
    g = FalskGraph([mail("M1", "faktura@dkcompany.dk", "f1.pdf", "logo.png"), mail("M2", "kredit@continue.dk", "k.pdf")])
    vm, ib, laes = opsaet(ind, g, [svar("kreditnota", "Continue", "K1"), svar()])  # ældste mail læses først
    monkeypatch.setattr(faktura_ai, "laes", laes)
    assert "2 nye bilag" in ib.hent_nye()
    assert "0 nye bilag" in ib.hent_nye()  # samme mails hentes ikke igen
    f1, k1 = sorted(ib.liste(), key=lambda f: f["noegle"])
    assert (f1["status"], f1["dokumenttype"], f1["levnr"], f1["stk"], f1["dato"]) == ("laest", "faktura", None, 2, "2026-12-03")
    assert (k1["dokumenttype"], k1["levnr"]) == ("kreditnota", 3)
    with pytest.raises(Fejl):
        ib.indlaes(k1["id"], 3, "", "", "Claude", "test")  # kreditnota kan ikke indlæses
    mid = ib.indlaes(f1["id"], 67, "", "", "Claude", "test")
    m = vm.hent(mid)
    assert (m["levnr"], m["fakturanr"], m["dato"], len(m["linjer"]), m["linjer"][0]["status"]) == (67, "20556686", "2026-12-03", 1, "tjek")
    assert g.flyttet == [("M1", "B1")]  # mailen flyttes til Faktura/Behandlet
    ib.slet(k1["id"], "test")
    assert g.flyttet[-1] == ("M2", "B1") and ib.liste() == []
    # næste faktura fra samme afsender får leverandøren af sig selv
    g.mails = [mail("M3", "faktura@dkcompany.dk", "f2.pdf")]
    monkeypatch.setattr(faktura_ai, "laes", lambda *a: faktura_ai.tilpas(svar(lev="Noget helt andet", nr="2"), {212}, {4}))
    ib.hent_nye()
    assert ib.liste()[0]["levnr"] == 67


def test_uden_rettigheder(ind):
    g = FalskGraph([], laese_ret=False)
    vm, ib, _ = opsaet(ind, g, [])
    assert "Mail.ReadWrite" in ib.hent_nye()
    assert "Mail.ReadWrite" in vm.indstilling("indbakke_status")
    with pytest.raises(PostkasseFejl):
        ib.postkasse.nye_bilag(set())


def test_siderne(ind, monkeypatch):
    from src.app import lav_app
    app = lav_app(ind)
    t = app.state.varemodtagelse
    g = FalskGraph([mail("M1", "faktura@dkcompany.dk", "f1.pdf")])
    vm, ib, laes = opsaet(ind, g, [svar()])
    monkeypatch.setattr(faktura_ai, "laes", laes)
    t.vm, t.indbakke = vm, ib
    ib.hent_nye()
    fid = ib.liste()[0]["id"]
    app.state.brugere.opret("ansat", "Ansat", "personale", "hemmeligt-kodeord")

    def csrf(html):
        return re.search(r'name="csrf" value="([^"]+)"', html).group(1)
    with TestClient(app) as c:
        r = c.get("/butiksdata/varemodtagelse")
        r = c.post("/login", data={"csrf": csrf(r.text), "brugernavn": "ansat", "kodeord": "hemmeligt-kodeord",
                                   "videre": "/butiksdata/varemodtagelse/indbakke"})
        assert "Faktura-indbakke" in r.text and "20556686" in r.text and "ikke koblet til DDD" in r.text
        assert c.get(f"/butiksdata/varemodtagelse/indbakke/{fid}/pdf").content == PDF
        r = c.get(f"/butiksdata/varemodtagelse/indbakke/{fid}")
        assert "Indlæs som varemodtagelse" in r.text and "ny bluse" in r.text
        assert 'name="v0_kost"' in r.text and "Leverandør i DDD" in r.text and 'class="klik aktiv"' in r.text
        # ret: navn, varegruppe, salgspris og antal (M tilføjes), og gem
        felter = {"csrf": csrf(r.text), "levnr": "67", "fakturanr": "20556686", "dato": "2026-12-03", "fragt": "59,00",
                  "maskine": "Claude", "antal_varer": "1", "v0_dessin": "nova bluse", "v0_levvarenr": "777",
                  "v0_varegruppe": "212", "v0_sortiment": "4", "v0_kost": "100,00", "v0_salg": "299,95",
                  "v0_str": "S|M", "v0_nf": "1", "v0_f0": "black", "v0_a0_0": "2", "v0_a0_1": "3"}
        r = c.post(f"/butiksdata/varemodtagelse/indbakke/{fid}/gem", data={**felter, "handling": "gem"})
        assert "Ændringerne er gemt" in r.text and 'value="nova bluse"' in r.text and ib.hent(fid)["stk"] == 5
        r = c.post(f"/butiksdata/varemodtagelse/indbakke/{fid}/gem", data={**felter, "csrf": csrf(r.text), "handling": "indlaes"})
        assert "Fakturaen er indlæst" in r.text and 'value="20556686"' in r.text
        assert ib.hent(fid)["behandlet_af"] == "Ansat"
        mid = ib.hent(fid)["modtagelse_id"]
        linjer = vm.hent(mid)["linjer"]
        assert [(l["dessin"], l["farve"], l["stoerrelse"], l["antal"], l["salg_oere"]) for l in linjer] == [
            ("nova bluse", "BLACK", "S", 2, 29995), ("nova bluse", "BLACK", "M", 3, 29995)]
        assert vm.forslag(67, "nova bluse")["varegruppe"] == 212  # valgt på fakturaen = huskes
        vm.saet_aktiv(67, True)
        # opsætningen af indbakken er kun for administratorer
        assert c.get("/butiksdata/varemodtagelse/indbakke/opsaetning").status_code == 403
        ansat = next(b for b in app.state.brugere.alle() if b["brugernavn"] == "ansat")
        app.state.brugere.saet_adgang(ansat["id"], "admin", [])
        r = c.get("/butiksdata/varemodtagelse/indbakke/opsaetning")
        assert "b.young" in r.text and "Continue" not in r.text  # kun aktive leverandører
        r = c.post("/butiksdata/varemodtagelse/indbakke/opsaetning", data={
            "csrf": csrf(r.text), "filter": "1", "modtag_67": "1", "adresser_67": "faktura@dkcompany.dk; @dk.dk",
            "kendetegn_67": "b.young"})
        assert "1 leverandør(er)" in r.text and ib.filter_aktiv
        assert ib.regler() == [{"levnr": 67, "adresser": "faktura@dkcompany.dk, @dk.dk", "kendetegn": "b.young"}]


def test_match_filter():
    regler = [{"levnr": 67, "adresser": "faktura@dkcompany.dk, @bestseller.com", "kendetegn": "DK Company, 25788420"},
              {"levnr": 3, "adresser": "", "kendetegn": "Continue"}]
    assert match_filter(regler, "Faktura@DKCompany.dk", "") == 67
    assert match_filter(regler, "noreply@bestseller.com", "") == 67
    assert match_filter(regler, "betaling@corpay.com", "Faktura 39103 fra CONTINUE ApS") == 3
    assert match_filter(regler, "betaling@corpay.com", "CVR 25 78 84 20") == 67  # mellemrum ignoreres
    assert match_filter(regler, "nyhed@shop.dk", "Nyhedsbrev december") is None


def test_filter_springer_ukendte_over(ind, monkeypatch):
    g = FalskGraph([mail("M1", "faktura@dkcompany.dk", "f1.pdf"), mail("M2", "nyhed@shop.dk", "tilbud.pdf")])
    vm, ib, laes = opsaet(ind, g, [svar()])
    kald = []
    monkeypatch.setattr(faktura_ai, "laes", lambda *a: kald.append(1) or laes(*a))
    ib.gem_regler({67: ("faktura@dkcompany.dk", "b.young")}, filter_aktiv=True)
    assert "1 læst, 1 fra ikke godkendte" in ib.hent_nye()
    assert len(kald) == 1  # kun den godkendte afsender koster et AI-kald
    (f1,) = ib.liste()
    assert f1["afsender"] == "faktura@dkcompany.dk" and f1["levnr"] == 67 and f1["status"] == "laest"
    (u,) = ib.ukendte()
    assert u["afsender"] == "nyhed@shop.dk" and u["data"] == ""
    # godkend afsenderen fra bilaget: adressen huskes og bilaget læses
    monkeypatch.setattr(faktura_ai, "laes", lambda *a: faktura_ai.tilpas(svar(lev="Continue", nr="9"), {212}, {4}))
    ib.godkend_afsender(u["id"], 3)
    assert ib.hent(u["id"])["status"] == "laest" and ib.hent(u["id"])["levnr"] == 3
    assert {r["levnr"]: r["adresser"] for r in ib.regler()}[3] == "nyhed@shop.dk"
    ib.slet(u["id"], "test")
    assert g.flyttet[-1] == ("M2", "B1")
