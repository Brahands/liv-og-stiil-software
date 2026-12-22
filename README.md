# Liv og Stiil Software

Intern app for Liv & Stiil. Python, FastAPI, SQLite og server-HTML. Mobilvenlig.

## Områder

| Mappe | Område | Status |
|---|---|---|
| `src/liv_og_stiil/` | Fælles fundament: brugere, roller og login | Første version |
| `src/loyalitet/` | Kundeklub med klippekort og gavekort | Første version |
| `src/integrationer/` | Sms (GatewayAPI) og mail (Microsoft 365) | Første version |
| `src/finans/` | El-afregninger fra Verdo | Første version |
| `src/butiksdata/` | Dagsrapporter fra DDD Retail, varemodtagelse, robot der taster i DDD | Første version |

Sociale medier og Webshop kommer som nye mapper under `src/`.
Hvert område har sin egen databasefil i `data/` (fx `loyalitet.db`).

## Kom i gang på Windows

1. Installer Python 3.12 eller nyere fra python.org (sæt flueben ved "Add to PATH").
2. Læg mappen i `C:\Udvikling\liv-og-stiil-software` (uden for OneDrive).
3. Dobbeltklik `start.bat`. Første gang installeres alt, og `.env` oprettes.
4. Dobbeltklik `opret_bruger.bat` og opret dig selv som ejer.
5. Åbn http://localhost:8870 og log ind.

Appen starter i **testtilstand** (`TESTTILSTAND=1` i `.env`). Så sendes ingen sms eller mail.
Alt vises i stedet under **Udbakke**, også sms-koden ved tilmelding.

## Test og produktion

Appen kører i to kopier på MSI'en:

| | Mappe | Port | Adresse | Data |
|---|---|---|---|---|
| Produktion | `C:\Udvikling\liv-og-stiil-software` | 8870 | ls-software.closio.cloud | de rigtige kunder |
| Test | `C:\Udvikling\liv-og-stiil-test` | 8871 | ls-test.closio.cloud | egne testdata |

Testen har `MILJOE=test` i `.env`. Så står der et rødt TESTMILJØ-bånd på alle sider, intet sms eller mail
sendes (alt lander i Udbakken), Wallet-kortene hedder "Liv & Stiil TEST", og robotten arbejder aldrig i DDD
(DDD har intet testmiljø, og to samtidige logins låser DDD-brugeren i 15 minutter).

Arbejdsgangen:
1. Ny kode lægges på `main` på GitHub.
2. **Opdater test.bat** (i testmappen eller produktionsmappen) henter den nyeste `main` til test og genstarter test.
3. Du prøver det af på ls-test.closio.cloud.
4. **Udgiv.bat** i produktionsmappen viser ændringerne, tager en sikkerhedskopi af produktionens databaser
   (`data\udgivelser\<tid>\`), sætter præcis testens version i produktion og genstarter den.
5. Går noget galt: **Fortryd udgivelse.bat** sætter den forrige version tilbage (data beholdes, medmindre du vælger andet).

Testmiljøet oprettes én gang med **Opsaet test.bat** i produktionsmappen.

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

## DDD Retail: rapporter fra kassesystemet

DDD Retail har ingen API for os. Rapporter bestilles i DDD-portalen (kun i Google Chrome), og DDD's
program SaClient lægger PDF'en i `C:\SaClient\download`. Appen:

- tjekker SaClient-mappen hvert 10. minut og gemmer nye finansrapporter (også dem, du selv bestiller),
- kopierer PDF'en til `...\DdD Kasse bilag\regnskabsår 2026-2027\2026-12\19-12-2026.pdf` i OneDrive
  (overskriver aldrig en fil, og lukkedage arkiveres ikke),
- læser ved første start alle eksisterende dagsrapporter i OneDrive ind (kun læsning),
- bestiller hver morgen kl. 06:15 de dage, der mangler, når robotten er slået til,
- bestiller samtidig "Liv & Stiil leverandør-report" på katalogniveau for måneden til dato
  (salg, bruttoavance og lager pr. artikel; gemmes kun i appen). Den 1. bliver det hele forrige måned,
- henter historik: én af de seneste 12 hele måneder hver anden time, til alle er hentet.

Artikelrapporten tager op til en time i DDD. SaClient kan kun levere, mens DDD er åben i Chrome,
så mens en rapport venter, åbner robotten portalen hvert 10. minut i et par minutter.

Opsætning på MSI'en (én gang):

1. Kør `start.bat`, så Playwright bliver installeret. Luk appen igen.
2. Dobbeltklik `ddd_opsaet.bat`. Log selv ind i DDD i Chrome-vinduet (vælg 180 dage), og luk vinduet.
3. Dobbeltklik `ddd_test.bat`. Den bestiller gårsdagens finansrapport med synligt vindue.
4. Skriv `DDD_BRUGER` og `DDD_KODE` i `.env` (DDD's brugerlogin, gerne en bruger kun til robotten),
   så robotten selv kan logge ind, når DDD spørger efter bruger og password.
5. Start appen, åbn **DDD Retail** og tryk **Slå til**. Sæt evt. `ADVARSEL_MAIL` i `.env`.
6. Dagens tal til dashboardet hentes hvert 5. minut kl. 9:00-18:30 af en robot med sin egen DDD-maskine
   (`DDD_LIVE_URL`, standard se.dddbackoffice.com) og sin egen Chrome. Log ind på den med `ddd_opsaet.bat live`, og
   prøv den med `ddd_test.bat live`. Uden det login hentes der ikke dagens tal.

Robotten kender aldrig adgangskoden. Logger DDD robotten af, logger den selv ind igen. Afviser DDD loginet, prøver den igen hver halve time (højst 8 gange i døgnet). Først derefter, eller hvis DDD beder om master-login, viser siden en advarsel, og der sendes en mail.

## Butiksdata: varemodtagelse i DDD

**Butiksdata → Varemodtagelse** (ejere og personale). Samme robot og Chrome-login som rapporterne.

1. **Leverandører**: tryk *Hent ... fra DDD* og tilknyt de leverandører, I handler med. Kun de kan vælges.
2. **Ny varemodtagelse**: leverandør, faktura-/følgeseddelnr., dato og maskinen, kladden ajourføres på
   (standard *Claude*, robottens maskine mask3, som tidligere hed Back office Kontor).
3. Tilføj varer: lev. varenr., dessin, kost/salg, varegruppe og størrelsessortiment (kun brugt til nye varer),
   farver som fri tekst og antal pr. farve/størrelse. Varegruppen huskes pr. leverandør og varetype.
4. **Send til DDD**: robotten søger hver vare frem, opretter nye katalogvarer (flueben i Botex Randers webshop)
   og skriver antal i kladden. Efter hver vare tjekker den kolonnen *Kladde* i DDD og stopper ved afvigelser.
   Den ajourfører aldrig: det gør du selv i DDD. Ingen billeder (DDD kan ikke have dem).

Nye farver (også på en vare, der findes) oprettes af robotten: DDD laver farven i alle sortimentets
størrelser med EAN. Størrelser uden for sortimentet markeres og tastes manuelt. Sortimenterne i DDD hører
til varegruppen; vælges et sortiment, der ikke findes for gruppen, stopper robotten med en besked.

**Faktura som PDF**: på en modtagelse kan man vælge leverandørens faktura (også scannede/billed-PDF'er).
Claude (Anthropic, `ANTHROPIC_API_KEY` i `.env`) læser varenr., navn, farver, antal pr. størrelse, kostpris og
vejl. udsalgspris og lægger dem som linjer mærket "tjek". Mangler udsalgsprisen, bruges kost x 2,5 (DDD's
faktor 250). Varegruppen tages fra det, appen har lært af jer, ellers AI'ens forslag (huskes ikke). Fragt og
andet usikkert vises som advarsler. Intet sendes til DDD, før man trykker Send. PDF'en gemmes i `data/fakturaer`.

**Faktura-indbakke**: betalingssystemet videresender fakturaer og kreditnotaer til info@ (`FAKTURA_POSTKASSE`),
og en regel i Outlook lægger dem i mappen `Faktura` (`FAKTURA_MAPPE`). Appen henter nye PDF'er hvert 10. minut,
AI'en læser dem (faktura/kreditnota/andet, leverandør, varer), og de venter under *Faktura-indbakke*.
**Indlæs** laver en varemodtagelse (kun fakturaer), **Slet** fjerner bilaget. Når alle PDF'er i en mail er behandlet,
flyttes mailen til `Faktura/Behandlet`. Leverandøren huskes pr. afsenderadresse. Kræver applikationstilladelsen
`Mail.ReadWrite` med admin-samtykke på app-registreringen (begræns den helst til info@ med en Exchange-politik).
Under *Faktura-indbakke → Opsætning* vælges de leverandører, hvis fakturaer skal læses (afsenderadresse eller
`@domæne`, eller kendetegn som navn/CVR i emne, filnavn eller PDF-tekst). Andre bilag læses ikke af AI'en (koster
intet) og ligger under "Ikke godkendte afsendere", hvor de kan godkendes for en leverandør eller slettes.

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

## Automatisk start på MSI'en

`autostart_skjult.vbs` starter `autostart.bat` uden vindue. En genvej til den ligger i Windows' Startup-mappe, så appen starter, når man logger på. `autostart.bat` holder øje med port 8870 og starter appen igen 15 sekunder efter, at den er stoppet. Output skrives til `data\app.log`.
For at slå det fra: slet genvejen "Liv og Stiil Software" i Startup-mappen (Win+R, `shell:startup`), og stop `cmd`/`python`-processerne for appen.
