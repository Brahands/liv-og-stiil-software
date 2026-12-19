# Liv og Stiil Software

Intern app for Liv & Stiil. Python, FastAPI, SQLite og server-HTML. Mobilvenlig.

## Områder

| Mappe | Område | Status |
|---|---|---|
| `src/liv_og_stiil/` | Fælles fundament: brugere, roller og login | Første version |
| `src/loyalitet/` | Kundeklub med klippekort og gavekort | Første version |
| `src/integrationer/` | Sms (GatewayAPI) og mail (Microsoft 365) | Første version |

Sociale medier, Webshop, Butiksdata og Finans kommer som nye mapper under `src/`.
Hvert område har sin egen databasefil i `data/` (fx `loyalitet.db`).

## Kom i gang på Windows

1. Installer Python 3.12 eller nyere fra python.org (sæt flueben ved "Add to PATH").
2. Læg mappen i `C:\Udvikling\liv-og-stiil-software` (uden for OneDrive).
3. Dobbeltklik `start.bat`. Første gang installeres alt, og `.env` oprettes.
4. Dobbeltklik `opret_bruger.bat` og opret dig selv som ejer.
5. Åbn http://localhost:8870 og log ind.

Appen starter i **testtilstand** (`TESTTILSTAND=1` i `.env`). Så sendes ingen sms eller mail.
Alt vises i stedet under **Udbakke**, også sms-koden ved tilmelding.

## Kundeklubben

Regler:
- 1 klip pr. hele 350 kr i ét køb. Resten føres ikke videre.
- 10 klip giver automatisk et gavekort på 350 kr.
- Klip og gavekort gælder 12 måneder.
- Returvarer fjerner klippene igen.
- Hvert gavekort har et unikt nummer (fx `LS-VZAP-T4MY`) og kan kun indløses én gang.

Ved kassen: søg kunden frem, skriv købsbeløbet og tryk **Giv klip**.
Kunden får en sms med status. Gavekort indløses med **Indløs**, og bagefter modregnes beløbet på kassen i DDD Retail.

Kundesider (offentlige, uden login):
- `/k/tilmeld`: tilmelding fra QR-koden i butikken (side **QR-kode** kan udskrives)
- `/k/login`: kunden finder sine klip med en sms-kode
- `/k/<token>`: kundens egen side med klip, gavekort, valg af beskeder, download af data og slet mig
- `/g/<token>`: gavekortet som side og PDF

## GDPR

- Kunden giver selv samtykke: via QR-tilmelding med sms-kode, eller via et bekræftelseslink, når personalet opretter dem.
- Medlemskab, sms om klip, nyheder på sms og nyheder på mail er fire separate valg. Intet er krydset af på forhånd.
- Hver ændring logges med tid, kilde og version af vilkårene (`samtykke`-tabellen).
- Hver sms har et afmeldingslink. Kunden kan hente og slette sine data selv.
- Kunder uden aktivitet slettes automatisk efter `SLET_INAKTIVE_EFTER_MAANEDER` (24). Ubekræftede efter 30 dage.
- Ved sletning beholdes gavekort uden navn af hensyn til regnskabet.

## Gå i drift

1. Opret en konto hos GatewayAPI (EU) og indsæt token i `.env`.
2. Opret en app-registrering i Microsoft Entra, der kun må sende fra info@livogstiil.dk, og indsæt værdierne i `.env`.
3. Sæt `SECRET_KEY`, `BASE_URL=https://ls-software.closio.cloud` og `TESTTILSTAND=0`.
4. Tilføj en regel i Cloudflare-tunnellen: `ls-software.closio.cloud` -> `http://127.0.0.1:8870`. Den skal stå over `*.closio.cloud`.

## Test

```
.venv\Scripts\python -m pytest
```
