"""SUMOshop (webshoppen livogstiil.dk). Læser kun: her er med vilje ingen funktioner, der kan ændre noget.

API'et giver varerne med DDD's EDB-nummer på hver farve/størrelse (items[].externalid) og siden 23-12-2026 adresserne på
varens billeder i fuld størrelse (images, mangler på varer uden). Står der ingen, ses der efter på varens side, hvor
hovedbilledet er det første i størrelsen 580x580c.
"""
import re
import time
from collections.abc import Iterator

import httpx

SHOP = "https://www.livogstiil.dk"
SIDE = 200  # varer pr. kald; uden limit svarer SUMOshop ikke
HOVEDBILLEDE = re.compile(r"/shared/\d+/\d+/[^\"'\s<>()]+?_580x580c\.(?:jpe?g|png|webp)", re.I)


class SumoFejl(Exception):
    pass


class IkkeFundet(SumoFejl):
    pass


class SumoShop:
    def __init__(self, bruger: str, noegle: str, klient: httpx.Client | None = None, pause: float = 0.3):
        self.klar = bool(bruger and noegle)
        self._login = (bruger, noegle)
        self._klient = klient or httpx.Client(timeout=60, follow_redirects=True)
        self.pause = pause

    def _hent(self, url: str, **kw) -> httpx.Response:
        try:
            r = self._klient.get(url, **kw)
            if r.status_code >= 500:  # sker af og til på en enkelt side af varelisten
                time.sleep(self.pause * 20)
                r = self._klient.get(url, **kw)
        except httpx.HTTPError as e:
            raise SumoFejl(f"Webshoppen svarer ikke ({type(e).__name__}).") from e
        if r.status_code in (401, 403):
            raise SumoFejl("SUMOshop afviste login. Tjek SUMOSHOP_BRUGER og SUMOSHOP_NOEGLE i .env.")
        if r.status_code == 404:
            raise IkkeFundet("Webshoppen svarede 404.")
        if r.status_code != 200:
            raise SumoFejl(f"Webshoppen svarede {r.status_code}.")
        if r.url.host != httpx.URL(SHOP).host:
            raise SumoFejl("Webshoppen sendte videre til en anden adresse.")
        time.sleep(self.pause)
        return r

    def varer(self) -> Iterator[dict]:
        """Alle varer, også de deaktiverede. Stopper med fejl, hvis siderne ikke hænger sammen."""
        set_, offset = set(), 0
        while True:
            try:
                side = self._hent(f"{SHOP}/restapi/commodities", auth=self._login,
                                  headers={"Accept": "application/json"},  # ellers svarer SUMOshop med XML
                                  params={"limit": SIDE, "offset": offset}).json()
            except ValueError as e:
                raise SumoFejl("SUMOshop svarede ikke med en vareliste.") from e
            if not isinstance(side, list):
                raise SumoFejl("SUMOshop svarede ikke med en vareliste.")
            if not side and not offset:
                raise SumoFejl("SUMOshop sendte en tom vareliste.")
            nye = [v for v in side if v["id"] not in set_]
            if side and not nye:
                raise SumoFejl("SUMOshop sendte de samme varer to gange.")
            set_.update(v["id"] for v in nye)
            yield from nye
            if len(side) < SIDE:
                return
            offset += SIDE

    def vare(self, vare_id: int) -> dict | None:
        """Én vare med alle felter, også når den er slået fra. None, hvis den ikke findes i SUMOshop."""
        try:
            # "id" i ental bliver ignoreret af SUMOshop, og /commodities/{id} svarer ikke
            svar = self._hent(f"{SHOP}/restapi/commodities", auth=self._login, headers={"Accept": "application/json"},
                              params={"ids": int(vare_id)}).json()
        except ValueError as e:
            raise SumoFejl("SUMOshop svarede ikke med en vare.") from e
        if not isinstance(svar, list) or any(not isinstance(v, dict) or v.get("id") != int(vare_id) for v in svar):
            raise SumoFejl("SUMOshop svarede med en anden vare end den, der blev spurgt om.")
        return {n: x for n, x in svar[0].items() if n != "cost"} if svar else None

    def billedsti(self, vare_id: int) -> str:
        """Adressen på varens hovedbillede, eller '' hvis varen ikke har et."""
        try:
            fundet = HOVEDBILLEDE.search(self._hent(f"{SHOP}/vare/{int(vare_id)}").text)
        except IkkeFundet:
            return ""
        return fundet.group(0) if fundet else ""

    @staticmethod
    def foerste_billede(vare: dict) -> str:
        """Stien til varens første billede i API'et, eller '' hvis der ikke står et."""
        for adr in vare.get("images") or []:
            u = httpx.URL(str(adr))
            if u.host == httpx.URL(SHOP).host and u.path.startswith("/shared/"):
                return u.path
        return ""

    def billede(self, vare_id: int, sti: str = "") -> bytes | None:
        """Varens hovedbillede, eller None hvis varen ikke har et. sti: fra foerste_billede, hvis den er kendt."""
        sti = sti or self.billedsti(vare_id)
        return self._hent(SHOP + sti).content if sti else None
