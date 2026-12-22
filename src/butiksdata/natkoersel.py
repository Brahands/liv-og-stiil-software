"""Natkørslen: holder produktkataloget opdateret fra DDD, mens butikken er lukket. Den læser kun.

  1. Varelisten for alle leverandører bestilles én gang i døgnet (uden Nulskip) og læses, når SaClient har leveret den.
  2. Derefter læser robotten varerne lidt ad gangen i denne rækkefølge:
       varer, hvor lageret er ændret siden sidste vareliste (salg, modtagelse, regulering): vareopslag med alle tal
       varer på lager: webshop-flueben, EAN og rækkefølgen af farver og størrelser
       varer på lager: vareopslag, første gang og igen den 1. i måneden
       udsolgte varer, der stadig vises i webshoppen: købs- og salgsdatoer
       varer, der er klar til oprydning: webshop-flueben og EAN
       de øvrige udsolgte varer: datoer
Fluebenene bliver aldrig ændret herfra. Det kræver altid en godkendt kørsel på siden Oprydning i webshop.
Kører kun, når DDD-robotten er slået til, og aldrig i testmiljøet eller mens et DDD-login mangler.
"""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta
from pathlib import Path

from ..db import DK
from .produkter import Produkter
from .tjeneste import DddHentning
from .vareliste import IkkeVareliste, er_vareliste, laes_pdf
from .webshop_oprydning import OprydningFejl, WebshopOprydning

log = logging.getLogger(__name__)
FRA_KL, TIL_KL = (22, 0), (5, 40)  # sidste gang skal være færdig, før dagsrapporterne hentes 06:15
LAESER = 3                  # tælles op, når vareliste.py læser anderledes, så listerne i SaClients mappe læses igen
PR_GANG = 50                # varer pr. login i DDD, ca. et kvarter
MAKS_BESTILLINGER = 3       # pr. døgn
BESTIL_IGEN = timedelta(hours=2)
HEL_LISTE = 10              # en liste med så mange leverandører regnes som den fulde
MAKS_TOMME = 3              # så mange gange i træk uden læste varer, så stoppes der for i nat


class Natkoersel:
    def __init__(self, produkter: Produkter, oprydning: WebshopOprydning, ddd: DddHentning):
        self.produkter, self.oprydning, self.ddd = produkter, oprydning, ddd
        self.db = produkter.db
        oprydning.efter_session = ddd.efter_session

    # ---------- indstillinger ----------
    def _hent(self, noegle: str, standard: str = "") -> str:
        with self.db.forbindelse() as c:
            r = c.execute("SELECT vaerdi FROM nat_status WHERE noegle=?", (noegle,)).fetchone()
        return r[0] if r else standard

    def _gem(self, **v) -> None:
        with self.db.forbindelse() as c:
            c.executemany("INSERT OR REPLACE INTO nat_status VALUES (?,?)", [(k, str(x)) for k, x in v.items()])

    @property
    def til(self) -> bool:
        return self._hent("til", "1") == "1"

    def saet(self, til: bool) -> None:
        self._gem(til=int(til), tomme=0)

    def status(self) -> dict:
        return {"til": self.til, "besked": self._hent("besked"), "robot_til": self.ddd.robot_til, **self.produkter.fremdrift()}

    # ---------- varelisten ----------
    def scan(self) -> int:
        """Læser nye varelister fra SaClients mappe, også dem Brian selv bestiller. Returnerer antallet."""
        mappe: Path | None = self.ddd.ind.saclient_mappe
        if not mappe or not (mappe / "download").is_dir():
            return 0
        antal = 0
        for pdf in sorted((mappe / "download").glob("*.pdf"), key=lambda p: p.stat().st_mtime):
            try:
                st = pdf.stat()
                noegle = f"fil{LAESER}|{pdf.name}|{st.st_size}|{int(st.st_mtime)}"
                if 0 <= time.time() - st.st_mtime < 20 or self._hent(noegle):
                    continue
                data = pdf.read_bytes()
            except OSError:
                continue  # SaClient skriver stadig filen
            tekst = "ikke en vareliste"
            if er_vareliste(data):
                try:
                    liste = laes_pdf(data)
                    r = self.produkter.indlaes(liste)
                    tekst = f"Vareliste {liste.dato:%d-%m-%Y}: {r['varer']} varer, {r['nye']} nye."
                    if r["sprunget_over"]:
                        tekst += f" {r['sprunget_over']} linjer kunne ikke læses, og deres varer er sprunget over."
                    if len(liste.leverandoerer) >= HEL_LISTE:
                        self._gem(hel_liste=liste.dato.isoformat())
                        # Robotten bestiller altid for alle leverandører. En liste for færre er Brians og skal blive liggende
                        self.ddd.bd.marker_indlaest(pdf, "vareliste", liste.dato, liste.dato)
                    antal += 1
                except IkkeVareliste as e:
                    tekst = f"Varelisten {pdf.name} blev afvist: {e}"
                log.info("Natkørsel: %s", tekst)
                self._gem(besked=tekst)
            self._gem(**{noegle: tekst})
        return antal

    def _bestil(self, nu: datetime) -> bool:
        """Bestiller varelisten, hvis dagens mangler. Returnerer True, hvis der blev brugt et login på det."""
        dag = nu.date().isoformat()
        if self._hent("hel_liste") >= dag:
            return False
        antal, sidst = int(self._hent(f"bestilt|{dag}", "0")), self._hent("bestilt_tid")
        if antal >= MAKS_BESTILLINGER or (sidst and nu - datetime.fromisoformat(sidst) < BESTIL_IGEN):
            return False
        self._gem(**{f"bestilt|{dag}": antal + 1, "bestilt_tid": nu.isoformat(), "besked": "Varelisten er bestilt i DDD."})
        # Siden holdes åben lidt, for SaClient leverer kun, mens DDD er åben. Kommer listen senere, tages den ved næste login
        def bestil(robot, page):
            robot.bestil_vareliste(page)
            klik = datetime.now(DK)  # noteres, så netop robottens egen liste kan slettes i SaClient bagefter
            self.ddd.bd.ny_bestilling("vareliste", klik.date(), klik.date(), bestilt=klik.timestamp(), status="bestilt")
        self.ddd.koer_session([bestil],
                              lambda: self.scan() > 0 or self._hent("hel_liste") >= dag, 600)
        return True

    # ---------- varerne ----------
    def tik(self, nu: datetime | None = None) -> None:
        """Kaldes hvert andet minut fra appen."""
        nu = nu or datetime.now(DK)
        self.scan()
        if self.ddd.ind.er_test or not self.til or not self.ddd.maa_arbejde():
            return
        if TIL_KL <= (nu.hour, nu.minute) < FRA_KL:
            if self._hent("tomme", "0") != "0":
                self._gem(tomme=0)
            return
        # Varelisten hentes også under et langt oprydningsjob, så jobbet opdager varer, der er kommet på lager igen
        if int(self._hent("tomme", "0")) >= MAKS_TOMME or self._bestil(nu) or self.oprydning.koerer:
            return
        art, varer = self.produkter.naeste_til_natten(PR_GANG * (2 if self.oprydning.har_hjaelp() else 1))
        if not varer:
            return
        try:
            (self.oprydning.laes_status if art == "status" else self.oprydning.laes_datoer)(varer, faerdig=self._faerdig)
        except OprydningFejl:
            pass  # en anden er lige gået i gang

    def _faerdig(self, laest: int) -> None:
        # Et afvist login tæller ikke med: robotten logger selv ind igen lidt senere og fortsætter
        tomme = int(self._hent("tomme", "0")) + (0 if self.ddd.login_spaerrer() else 1)
        self._gem(tomme=0 if laest else tomme, besked=self.oprydning.status_besked)
