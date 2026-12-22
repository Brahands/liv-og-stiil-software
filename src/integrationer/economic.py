"""e-conomic (bogføringen). Læser kun: her er med vilje ingen funktioner, der kan ændre noget.

Adgang sker med to nøgler fra .env, som sendes i headere (e-conomic tillader ikke nøgler i adressen):
X-AppSecretToken (appen) og X-AgreementGrantToken (jeres regnskabs godkendelse af appen).
Nøglerne skrives aldrig i logs, fejlbeskeder eller på siderne.
"""
from collections.abc import Iterator

import httpx

API = "https://restapi.e-conomic.com"
SIDE = 1000  # største sidestørrelse, e-conomic tillader


class EconomicFejl(Exception):
    pass


class IkkeFundet(EconomicFejl):
    pass


class Economic:
    def __init__(self, app_token: str, aftale_token: str, klient: httpx.Client | None = None):
        self.klar = bool(app_token and aftale_token)
        self._headere = {"X-AppSecretToken": app_token, "X-AgreementGrantToken": aftale_token,
                         "Content-Type": "application/json", "Accept": "application/json"}
        self._klient = klient or httpx.Client(timeout=60)

    def _svar(self, url: str, params: dict | None = None, accept: str = "application/json") -> httpx.Response:
        if not self.klar:
            raise EconomicFejl("Nøglerne til e-conomic mangler i .env.")
        if not url.startswith(API + "/"):
            raise EconomicFejl("e-conomic henviste til en anden adresse.")
        try:
            r = self._klient.get(url, headers={**self._headere, "Accept": accept}, params=params)
        except httpx.HTTPError as e:
            raise EconomicFejl(f"e-conomic svarer ikke ({type(e).__name__}).") from e
        if r.status_code == 401:
            raise EconomicFejl("e-conomic afviste nøglerne. Tjek ECONOMIC_APP_SECRET_TOKEN og "
                               "ECONOMIC_AGREEMENT_GRANT_TOKEN i .env, og at appen er godkendt i regnskabet.")
        if r.status_code == 403:
            raise EconomicFejl("Appen har ikke lov til at læse dette i e-conomic. Tjek appens rolle.")
        if r.status_code == 404:
            raise IkkeFundet("e-conomic fandt det ikke.")
        if r.status_code != 200:
            raise EconomicFejl(f"e-conomic svarede {r.status_code}.")
        return r

    def _hent(self, url: str, params: dict | None = None) -> dict:
        r = self._svar(url, params)
        try:
            return r.json()
        except ValueError as e:
            raise EconomicFejl("e-conomic svarede ikke med data.") from e

    def _alle(self, url: str, params: dict | None = None) -> Iterator[dict]:
        """Følger e-conomics sider (pagination.nextPage) til ende."""
        side = self._hent(url, {"pagesize": SIDE, **(params or {})})
        while True:
            yield from side.get("collection", [])
            naeste = (side.get("pagination") or {}).get("nextPage")
            if not naeste:
                return
            side = self._hent(naeste)

    def om_aftalen(self) -> dict:
        """Firmanavn, aftalenummer og app. Bruges til at vise, at forbindelsen virker."""
        d = self._hent(f"{API}/self")
        return {"firma": (d.get("company") or {}).get("name", ""),
                "aftalenummer": d.get("agreementNumber"),
                "app": (d.get("application") or {}).get("name", "")}

    def konti(self) -> list[dict]:
        return [{"nummer": k.get("accountNumber"), "navn": k.get("name", ""), "type": k.get("accountType", ""),
                 "saldo": k.get("balance")} for k in self._alle(f"{API}/accounts")]

    def regnskabsaar(self) -> list[dict]:
        return list(self._alle(f"{API}/accounting-years"))

    def posteringer(self, aar: dict, filter_: str | None = None) -> Iterator[dict]:
        """Bogførte posteringer i et regnskabsår (aar fra regnskabsaar()). filter_ er e-conomics filter,
        fx 'account.accountNumber$eq:1010'."""
        url = aar.get("entries")
        if not url:
            raise EconomicFejl("e-conomic gav ikke et link til årets posteringer.")
        yield from self._alle(url, {"filter": filter_} if filter_ else None)

    # ---------- Kassekladder (kun læsning) ----------

    def kladder(self) -> list[dict]:
        return [{"nummer": k.get("journalNumber"), "navn": k.get("name", "")} for k in self._alle(f"{API}/journals")]

    def leverandoernavne(self) -> dict[int, str]:
        return {x.get("supplierNumber"): x.get("name", "") for x in self._alle(f"{API}/suppliers")}

    def kontonavne(self) -> dict[int, str]:
        return {k["nummer"]: k["navn"] for k in self.konti()}

    def kladde_linjer(self, nummer: int) -> list[dict]:
        """Ikke-bogførte linjer i en kladde, i e-conomics rækkefølge."""
        ud = []
        for e in self._alle(f"{API}/journals/{int(nummer)}/entries"):
            bilag = e.get("voucher") or {}
            valuta = e.get("currency")
            ud.append({
                "bilag": bilag.get("voucherNumber"),
                "bilag_link": bilag.get("self", ""),
                "dato": e.get("date", ""),
                "type": e.get("entryType", ""),
                "tekst": (e.get("text") or "").strip(),
                "beloeb": e.get("amount"),
                "valuta": (valuta or {}).get("code", "") if isinstance(valuta, dict) else (valuta or ""),
                "konto": (e.get("account") or {}).get("accountNumber"),
                "leverandoer": (e.get("supplier") or {}).get("supplierNumber"),
                "kunde": (e.get("customer") or {}).get("customerNumber"),
                "modkonto": (e.get("contraAccount") or {}).get("accountNumber"),
                "moms": (e.get("vatAccount") or e.get("contraVatAccount") or {}).get("vatCode", ""),
                "fakturanr": e.get("supplierInvoiceNumber", ""),
                "forfald": e.get("dueDate", ""),
            })
        return ud

    def bilag_pdf(self, bilag_link: str) -> bytes:
        """Det vedhæftede bilag (PDF) for et bilag i en kladde. bilag_link er bilagets self-link fra e-conomic."""
        if not bilag_link.startswith(API + "/journals/"):
            raise EconomicFejl("Ukendt bilag.")
        # e-conomic svarer 406 på Accept: application/pdf
        r = self._svar(bilag_link.rstrip("/") + "/attachment/file", accept="*/*")
        if not r.content.startswith(b"%PDF"):
            raise EconomicFejl("Bilaget fra e-conomic er ikke en PDF.")
        return r.content
