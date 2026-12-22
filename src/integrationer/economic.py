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


class Economic:
    def __init__(self, app_token: str, aftale_token: str, klient: httpx.Client | None = None):
        self.klar = bool(app_token and aftale_token)
        self._headere = {"X-AppSecretToken": app_token, "X-AgreementGrantToken": aftale_token,
                         "Content-Type": "application/json", "Accept": "application/json"}
        self._klient = klient or httpx.Client(timeout=60)

    def _hent(self, url: str, params: dict | None = None) -> dict:
        if not self.klar:
            raise EconomicFejl("Nøglerne til e-conomic mangler i .env.")
        if not url.startswith(API + "/"):
            raise EconomicFejl("e-conomic henviste til en anden adresse.")
        try:
            r = self._klient.get(url, headers=self._headere, params=params)
        except httpx.HTTPError as e:
            raise EconomicFejl(f"e-conomic svarer ikke ({type(e).__name__}).") from e
        if r.status_code == 401:
            raise EconomicFejl("e-conomic afviste nøglerne. Tjek ECONOMIC_APP_SECRET_TOKEN og "
                               "ECONOMIC_AGREEMENT_GRANT_TOKEN i .env, og at appen er godkendt i regnskabet.")
        if r.status_code == 403:
            raise EconomicFejl("Appen har ikke lov til at læse dette i e-conomic. Tjek appens rolle.")
        if r.status_code != 200:
            raise EconomicFejl(f"e-conomic svarede {r.status_code}.")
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
