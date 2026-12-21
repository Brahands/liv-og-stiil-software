"""Integration: læser PDF-bilag fra én postkasse i Microsoft 365 (Graph, app-login).

Bruges til leverandørfakturaer, som betalingssystemet videresender til info@livogstiil.dk.
Kræver applikationstilladelsen Mail.ReadWrite med admin-samtykke på app-registreringen "Liv og Stiil Software".
Appen læser bilag og flytter en behandlet mail ned i undermappen "Behandlet". Den sletter aldrig mails.
"""
from __future__ import annotations

import base64
import logging
from dataclasses import dataclass

import httpx

log = logging.getLogger(__name__)
GRAPH = "https://graph.microsoft.com/v1.0"


class PostkasseFejl(Exception):
    pass


@dataclass
class Bilag:
    noegle: str          # mail-id + bilag-id (entydigt)
    modtaget: str        # ISO-tid fra Graph
    afsender: str
    emne: str
    filnavn: str
    data: bytes


class Postkasse:
    def __init__(self, tenant: str, client_id: str, secret: str, postkasse: str, mappe: str,
                 klient: httpx.Client | None = None):
        self.tenant, self.client_id, self.secret = tenant, client_id, secret
        self.postkasse, self.mappe = postkasse, mappe
        self.http = klient or httpx.Client(timeout=30)
        self._token: str | None = None

    @property
    def klar(self) -> bool:
        return bool(self.tenant and self.client_id and self.secret and self.postkasse)

    def _hent_token(self) -> str:
        r = self.http.post(f"https://login.microsoftonline.com/{self.tenant}/oauth2/v2.0/token", data={
            "client_id": self.client_id, "client_secret": self.secret,
            "scope": "https://graph.microsoft.com/.default", "grant_type": "client_credentials"})
        if r.status_code != 200:
            raise PostkasseFejl(f"Login til Microsoft 365 fejlede ({r.status_code}).")
        return r.json()["access_token"]

    def _get(self, sti: str, params: dict | None = None) -> dict:
        for forsoeg in range(2):
            self._token = self._token or self._hent_token()
            r = self.http.get(sti if sti.startswith("http") else GRAPH + sti, params=params,
                              headers={"Authorization": f"Bearer {self._token}"})
            if r.status_code == 401 and not forsoeg:
                self._token = None
                continue
            if r.status_code == 403:
                raise PostkasseFejl("Appen må ikke læse postkassen endnu. Giv app-registreringen 'Liv og Stiil "
                                    "Software' tilladelsen Mail.ReadWrite (Application) med admin-samtykke i Entra.")
            if r.status_code == 404:
                raise PostkasseFejl(f"Postkassen {self.postkasse} blev ikke fundet.")
            if r.status_code >= 400:
                raise PostkasseFejl(f"Microsoft 365 svarede {r.status_code}.")
            return r.json()
        raise PostkasseFejl("Login til Microsoft 365 fejlede.")

    def _send(self, metode: str, sti: str, json_: dict) -> dict:
        self._token = self._token or self._hent_token()
        r = self.http.request(metode, GRAPH + sti, json=json_, headers={"Authorization": f"Bearer {self._token}"})
        if r.status_code == 403:
            raise PostkasseFejl("Appen må ikke flytte mails. Giv app-registreringen tilladelsen Mail.ReadWrite "
                                "(Application) med admin-samtykke i Entra.")
        if r.status_code >= 400:
            raise PostkasseFejl(f"Microsoft 365 svarede {r.status_code}.")
        return r.json() if r.content else {}

    def flyt_til_behandlet(self, mail_id: str, undermappe: str = "Behandlet") -> None:
        """Flytter mailen fra fakturamappen ned i dens undermappe (oprettes første gang)."""
        mappe = self._mappe_id()
        navn = undermappe.replace("'", "''")
        d = self._get(f"/users/{self.postkasse}/mailFolders/{mappe}/childFolders",
                      {"$filter": f"displayName eq '{navn}'", "$select": "id"})
        dest = d["value"][0]["id"] if d.get("value") else self._send(
            "POST", f"/users/{self.postkasse}/mailFolders/{mappe}/childFolders", {"displayName": undermappe})["id"]
        self._send("POST", f"/users/{self.postkasse}/messages/{mail_id}/move", {"destinationId": dest})

    def _mappe_id(self) -> str:
        """Mappen findes på navn: øverst i postkassen eller under Indbakke. 'inbox' = selve indbakken."""
        if self.mappe.lower() in ("inbox", "indbakke"):
            return "inbox"
        navn = self.mappe.replace("'", "''")
        for sti in (f"/users/{self.postkasse}/mailFolders", f"/users/{self.postkasse}/mailFolders/inbox/childFolders"):
            d = self._get(sti, {"$filter": f"displayName eq '{navn}'", "$select": "id,displayName"})
            if d.get("value"):
                return d["value"][0]["id"]
        raise PostkasseFejl(f"Mappen '{self.mappe}' findes ikke i {self.postkasse}. Opret den i Outlook "
                            "(fx under Indbakke) og lav en regel, der flytter fakturamails derind.")

    def nye_bilag(self, kendte: set[str], siden: str = "") -> list[Bilag]:
        """PDF-bilag i mappen, der ikke er i 'kendte'. siden: ISO-tid, ældre mails springes over."""
        mappe = self._mappe_id()
        params = {"$select": "id,subject,from,receivedDateTime,hasAttachments", "$top": "50",
                  "$orderby": "receivedDateTime desc"}
        if siden:
            params["$filter"] = f"receivedDateTime ge {siden}"
        mails = self._get(f"/users/{self.postkasse}/mailFolders/{mappe}/messages", params).get("value", [])
        bilag = []
        for m in mails:
            if not m.get("hasAttachments"):
                continue
            vedh = self._get(f"/users/{self.postkasse}/messages/{m['id']}/attachments").get("value", [])
            for a in vedh:
                noegle = f"{m['id']}/{a.get('id')}"
                navn = a.get("name") or "bilag.pdf"
                if noegle in kendte or a.get("@odata.type") != "#microsoft.graph.fileAttachment":
                    continue
                if a.get("contentType") != "application/pdf" and not navn.lower().endswith(".pdf"):
                    continue
                data = base64.b64decode(a.get("contentBytes") or "")
                if not data.startswith(b"%PDF"):
                    continue
                afs = ((m.get("from") or {}).get("emailAddress") or {})
                bilag.append(Bilag(noegle, m.get("receivedDateTime") or "", afs.get("address") or afs.get("name") or "",
                                   m.get("subject") or "", navn, data))
        return bilag
