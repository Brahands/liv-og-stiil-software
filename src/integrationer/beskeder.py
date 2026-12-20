"""Integrationer: sms via GatewayAPI og mail via Microsoft 365 (Graph).

I testtilstand sendes intet rigtigt. Alle beskeder gemmes i tabellen 'udbakke',
som personalet kan se i appen. Udbakken ligger i det område, der sender
(Loyalitets egen database), så persondata bliver i området.
"""
import base64
import logging

import httpx

from ..config import Indstillinger
from ..db import Database, nu_iso

log = logging.getLogger(__name__)

UDBAKKE_SKEMA = """
CREATE TABLE IF NOT EXISTS udbakke (
    id INTEGER PRIMARY KEY,
    kanal TEXT NOT NULL,             -- sms / mail
    modtager TEXT NOT NULL,
    emne TEXT,
    tekst TEXT NOT NULL,
    status TEXT NOT NULL,            -- test / sendt / fejl
    fejl TEXT,
    oprettet TEXT NOT NULL
);
"""


class Afsender:
    def __init__(self, ind: Indstillinger, db: Database):
        self.ind = ind
        self.db = db
        self._graph_token: str | None = None

    def _gem(self, kanal, modtager, emne, tekst, status, fejl=None):
        with self.db.forbindelse() as c:
            c.execute(
                "INSERT INTO udbakke (kanal, modtager, emne, tekst, status, fejl, oprettet) VALUES (?,?,?,?,?,?,?)",
                (kanal, modtager, emne, tekst, status, fejl, nu_iso()),
            )

    # ---------- SMS ----------
    def sms(self, mobil: str, tekst: str) -> bool:
        """mobil er i formatet 45XXXXXXXX."""
        if self.ind.testtilstand or not self.ind.gatewayapi_token:
            self._gem("sms", mobil, None, tekst, "test")
            return True
        try:
            r = httpx.post(
                self.ind.gatewayapi_url,
                headers={"Authorization": f"Token {self.ind.gatewayapi_token}", "Accept": "application/json"},
                json={"sender": self.ind.sms_afsender, "message": tekst, "recipient": int(mobil)},
                timeout=15,
            )
            if r.status_code >= 400:
                # GatewayAPI forklarer fejlen i svaret (fx konto ikke verificeret eller afsendernavn afvist)
                raise RuntimeError(f"GatewayAPI svarede {r.status_code}: {r.text[:400]}")
            self._gem("sms", mobil, None, tekst, "sendt")
            return True
        except Exception as e:  # noqa: BLE001
            log.exception("Sms kunne ikke sendes")
            self._gem("sms", mobil, None, tekst, "fejl", str(e)[:500])
            return False

    @property
    def mail_klar(self) -> bool:
        """Kan mail komme ud til kunden? Ikke før Microsoft 365 (Graph) er sat op i .env.
        I testtilstand lander mail i udbakken, så der tæller den som klar."""
        return self.ind.testtilstand or bool(self.ind.graph_client_id)

    # ---------- MAIL ----------
    def _hent_graph_token(self) -> str:
        r = httpx.post(
            f"https://login.microsoftonline.com/{self.ind.graph_tenant_id}/oauth2/v2.0/token",
            data={
                "client_id": self.ind.graph_client_id,
                "client_secret": self.ind.graph_client_secret,
                "scope": "https://graph.microsoft.com/.default",
                "grant_type": "client_credentials",
            },
            timeout=15,
        )
        r.raise_for_status()
        return r.json()["access_token"]

    def mail(self, til: str, emne: str, html: str, vedhaeft: tuple[str, bytes] | None = None) -> bool:
        """Sendes fra MAIL_FRA (info@). Svar går til MAIL_SVAR_TIL (anette@)."""
        if self.ind.testtilstand or not self.ind.graph_client_id:
            self._gem("mail", til, emne, html, "test")
            return True
        besked = {
            "subject": emne,
            "body": {"contentType": "HTML", "content": html},
            "toRecipients": [{"emailAddress": {"address": til}}],
            "replyTo": [{"emailAddress": {"address": self.ind.mail_svar_til}}],
        }
        if vedhaeft:
            navn, data = vedhaeft
            besked["attachments"] = [{
                "@odata.type": "#microsoft.graph.fileAttachment",
                "name": navn,
                "contentType": "application/pdf",
                "contentBytes": base64.b64encode(data).decode(),
            }]
        try:
            token = self._graph_token or self._hent_graph_token()
            r = httpx.post(
                f"https://graph.microsoft.com/v1.0/users/{self.ind.mail_fra}/sendMail",
                headers={"Authorization": f"Bearer {token}"},
                json={"message": besked, "saveToSentItems": True},
                timeout=30,
            )
            if r.status_code in (401, 403):  # fx ny tilladelse i Entra: hent en frisk adgangsbillet næste gang
                self._graph_token = None
            r.raise_for_status()
            self._graph_token = token
            self._gem("mail", til, emne, html, "sendt")
            return True
        except Exception as e:  # noqa: BLE001
            log.exception("Mail kunne ikke sendes")
            self._gem("mail", til, emne, html, "fejl", str(e)[:500])
            return False
