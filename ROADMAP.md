# K4Flow – utvecklingsplan mot 1.0

Målet är att du normalt bara ska behöva ange verkligt köp- eller säljbelopp när underlag saknas. K4Flow ska bevaka BTC och SOL, matcha underlag, räkna om till SEK, följa omkostnadsbelopp och skapa årsrapporter. Osäkra händelser kräver ett beslut. Arbetet sker på GitHub och Unraid kör den färdiga containern.

[42 krav och sju acceptansprov](docs/Kravspecifikation.md) · [Versioner](https://github.com/Jfb3rg/k4flow/releases) · [Installation](unraid/README.md)

Versionsordningen är ett förslag. Uppdatera planen vid varje utgåva. Levererade testfunktioner behöver fortfarande verifieras inför deklarationsanvändning.

## Levererade testversioner

| Version | Innehåll |
|---|---|
| 0.1 | BTC, SOL, journal och K4-utkast |
| 0.2 | 15 teman, mobilanpassning och valfri backupmapp |
| 0.3 | Årsöversikt och automatisk omräkning av USD och EUR |
| 0.4 | Marknadsvärden, diagram och orealiserat resultat |
| 0.5–0.5.2 | Historiska värden, deklarationskontroll och BTC-konton |
| 0.6–0.6.5 | Namngivna plånböcker, äldre Excel-format, dubbletter och rensning |
| 0.7–0.7.2 | Kontoidentifiering och möjlighet att hoppa över oanvända konton |
| 0.8 | Klassificering och egna överföringar |
| 0.9 | Saldoavstämning |
| 0.10–0.10.1 | Klarmarkering per år och uppskattad skatt |
| 0.11 | Revolut, flexibel import och importmapp |
| 0.12 | Plånbokshantering, avgifter och lokal PDF- och bildtolkning. Fortsatt användartest av dokument återstår. |

## 0.13.0 – smartare automatisk matchning

[Användarguide och begränsningar](release-notes/0.13.0.md)

- Analysera befintlig historik utan rensning eller ny import. Matcha bevakning mot journal och underlag från Excel, CSV och granskade dokument.
- Identifiera möjliga dubbletter och visa varför två poster hör ihop eller behöver granskas. Beakta tidsskillnader, transaktions-ID, valuta, antal och avgifter.
- Föreslå egna överföringar efter nätverksavgift. En överföring mellan egna plånböcker ska inte skapa ett nytt köp.
- Låt användaren godkänna flera entydiga kopplingar samtidigt. Bevara korrigeringar och befintliga kopplingar. Radera aldrig dubbletter automatiskt.
- Kontrollfall med syntetiska data för köp hos Revolut, överföring till Exodus och överlappande Excel-historik. Ett köp ska påverka journalen en gång.

## 0.14.0 – saldoavstämning

[Användarguide och begränsningar](release-notes/0.14.0.md)

Jämför journal, kontoutdrag och plånböcker per år och sammanlagt. Hitta första avvikelsedatum, saknade transaktioner, dubbla avgifter och avrundningsfel. Visa differensen i BTC eller SOL med förklaring och länk till berörd händelse.

### 0.14.1 – inloggning och årsval

[Valfritt användarnamn, årsfilter i inkorgen och förklaringar vid ofullständig plånbokshistorik](release-notes/0.14.1.md).

### 0.14.2 – övriga nätverkshändelser på Solana

[Separat historik för händelser utan SOL-rörelse eller SOL-avgift](release-notes/0.14.2.md).

## 0.15.0 – transaktionshantering

[Redigering, förhandsgranskning och historik](release-notes/0.15.0.md). Rätta en affär, ändra plånboksnamn på flera poster, hantera kopplingar och dubbletter samt ångra ändringar. Se följderna för senare år innan du sparar.

Delning gäller fristående SEK-affärer utan separata avgifter. Betalning är en märkning vid försäljning. Gåvor och okända typer behöver egen granskning. Vidare stöd för specialfall och fördelning av avgifter vid delning återstår.

## 0.16.0 – översikt och design

[Personlig startsida och diagram](release-notes/0.16.0.md). Flytta eller dölj kort, välj accentfärg och använd Dölj för att täcka skärmen. Mobilens snabbval behåller år. Jämför totala köp med marknadsvärde och kvarvarande omkostnad i helskärm. Se innehav, realiserat och orealiserat resultat, marknadsandel per tillgång och saldoandel per bevakad plånbok.

## 0.17.0 – priser, valuta, inloggning och K4-underlag

[Kurshistorik, inloggningssida och K4 som PDF](release-notes/0.17.0.md). Automatisk jämförelse för köp och sälj i journalen, avvikelsevarningar, prisreserv och återförsök. Klarmarkerade år kan hämtas som ett K4-underlag för avsnitt D. Fortsatt arbete med deklarationscentral och samlad export ligger kvar i 0.20 och 0.21.

## 0.18.0 – dokumentarkiv och import

[Lokala original, dokumentläsning och kolumnmallar](release-notes/0.18.0.md). Koppla flera filer till journalen, hitta köp och sälj utan underlag och spara original från importmappen. Svenska och engelska läsförslag behöver granskas. Bankutdrag med egna format kan kräva manuell kolumnmappning eller komplettering.

## 0.19.0 – plånbokssynkronisering

[Synk per plånbok, paus och väntande transaktioner](release-notes/0.19.0.md). Automatisk synk med tillfälliga kontrollpunkter, löpande status och tidsstämplar för konton. Kontroll av tidigare bekräftelser vid full synk, varningar för misslyckade SOL-transaktioner och tydligare besked när BTC-sökningen saknar träffar. Egna noder konfigureras i Unraid.

## 0.20.0 – deklarationscentral

[Årsstatus, checklista och inlämningshistorik](release-notes/0.20.0.md). K4-rader och beräknad skatt visas separat. Inlämning antecknas lokalt med datum och kopia av K4-beloppen. Rättelser visar vilka markerade år som påverkas. Ifyllnadshjälp och programmets regelversion finns i deklarationscentralen.

## 0.21.0 – rapportering och export

[Årsrapport, Excel, CSV och deklarationspaket](release-notes/0.21.0.md) per tillgång och samlat. Välj original själv. Separat K4-PDF ingår efter klarmarkering. Rapporterna använder samma journal och beräkningar som webben.

## 0.22.0 – säkerhetskopior

[Schema, kryptering och återställningsguide](release-notes/0.22.0.md). Dagliga kopior kan behållas per vecka och månad. Separat provåterställning visar saldon och antal original. Komplett kopia, separat dokumenthämtning och skyddskopior inför större ändringar.

## 0.22.1 – rättningar efter kvalitetsgranskningen

[Nio rättningar](release-notes/0.22.1.md) för överlappande försäljningar och överföringar, Excel- och Exodus-import, dubblettkontroller, belopp och K4-PDF. Inga automatiska ombokningar av äldre poster.

## 0.22.2 – saldoavstämning per inkomstår

[Årsvy för BTC och SOL](release-notes/0.22.2.md) med ingående saldo, årets händelser, aktuellt eller utgående saldo och separat historik.

## 0.22.3 – K4, avgifter och återimport

[Avrundning och importkontroller](release-notes/0.22.3.md). [Deklarationsprov med testdata och kvarstående avgiftsfrågor](docs/Avgifter-och-deklarationsprov.md).

## 0.22.4 – avgifter och kryptobyten

Kontroll av dubbla och höga avgifter, säljbelopp före eller efter nätverksavgift, granskning av Excel-avgifter, växlingsdatum för EUR och USD samt kopplade BTC- och SOL-affärer. [Läs om kontrollerna](release-notes/0.22.4.md).

## 0.22.5 – tidigare konton och avgiftsgranskning

Tidigare handelsplatser utan bevakning, år för tömning, mottagande plånbok, saldon före och efter justeringar och sparad granskning. [Läs om versionen](release-notes/0.22.5.md).

## 0.23.0 – Revolut X

[Skrivskyddad förhandsvisning](release-notes/0.23.0.md) med lokal nyckelhantering, årsvis hämtning, valfri timvis uppdatering och jämförelse mot tidigare underlag. Kontrollera vanliga appens köp i SEK, avgifter och uttag mot original innan automatisk bokföring övervägs.

## 0.23.1 – en anslutning för alla år

Revolut X hämtar hela historiken vid anslutning och därefter nya och väntande händelser. Hämtningen kan återupptas efter avbrott. [Läs om versionen](release-notes/0.23.1.md).

## 0.23.2 – granska Revolut X

Sparade kopplingar till journalen, namngivna egna överföringar, försäljningar, betalningar, avgiftskontroll, rättelser med förhandsvisning och filter. [Läs om versionen](release-notes/0.23.2.md).

## 0.23.3 – avbryt förhandsgranskning

Avbryt i Revolut X går tillbaka till valt filter och stänger förhandsgranskningen utan att spara.

## 0.23.4 – plånboksflöden och saldojusteringar

Import av BTC-utdrag, jämförelse av köp, flyttar och avgifter, kursförslag och uppdelning med skyddskopia, K4-förhandsvisning och ångra. [Läs om versionen](release-notes/0.23.4.md).

## Föreslagna etapper

### Aviseringar (pausade, inget versionsnummer bestämt)

Valbara ntfy- och Home Assistant-meddelanden om nya transaktioner, saknade belopp, dubbletter, saldofel, synk, backup och deklaration. Daglig eller veckovis sammanfattning. Dölj adresser och belopp som standard.

### 0.24.4 – historiska valutakurser från köpunderlag

Journalen hämtar redan historiska kurser för EUR och USD och tar emot faktiskt debiterat SEK-belopp. [Valutakontroll i Underlag, import och Granskning](release-notes/0.24.4.md).

- Läs köpdatum, valuta, belopp och avgifter från kvitto, PDF eller import. Skilj köp från kortpåfyllning och koppla bara en växling som hör till just köpet.
- Vid styrkt växling på köpdagen, använd faktiskt SEK-belopp och visa den faktiska kursen. Räkna varje avgift en gång.
- Utan växling, hämta Riksbankens kurs för köpdatumet. Om dagen saknar notering, använd den senaste tidigare publicerade kursen, även över ett årsskifte. Kräv inget exakt klockslag för dagskursen. Skilj saknad notering från anslutningsfel.
- Visa originalbelopp, SEK, kurs, kursdatum, källa och skäl i samma vy. Lägg osäkra träffar i **Kvar att göra**. Visa förslag för äldre poster utan att skriva över sparade belopp eller verifieringar.
- Testa vardag, helg, nyår, saknad kurs, avbrott, två likadana köp och faktisk kortdebitering. Håll försäljning och senare växling separat.

Källor för kontroll inför leverans är [Skatteverkets kryptovägledning](https://www.skatteverket.se/privat/skatter/vardepapper/andratillgangar/kryptovalutor), [Skatteverkets regler för utländsk valuta](https://www.skatteverket.se/privat/skatter/vardepapper/omovrigavardepapper/utlandskvaluta.4.233f91f71260075abe8800098753.html) och [Riksbankens valutakurser](https://www.riksbank.se/sv/statistik/rantor-och-valutakurser/sok-rantor-och-valutakurser).

### Säkerhet och integritet inför 0.25.0

Granska inloggning, sessioner, externa anslutningar, adressmaskering, avvisning av privata nycklar och återställningsord, filhantering, diagnostik, container och beroenden. Kontrollera att privata data aldrig hamnar i publicerade filer.

### 0.25.0 – övergång från äldre projekt

Läs databaskopior från båda apparna. Jämför beräkningar, omkostnadsbelopp och samtliga år. Bevara korrigeringar, verifierade belopp och övriga tillgångars historik separat. Lämna originalen orörda.

## Slutprov

| Version | Prov |
|---|---|
| 0.90 | Gå igenom K01–K42 och dokumentera kvarstående avvikelser |
| 0.91 | Oberoende kontroll av genomsnittsmetod och beräkningsmotor |
| 0.92 | Verifiera avgifter och deklarationsregler per inkomstår |
| 0.93 | Stora importer, dubbletter och flerårig historik |
| 0.94 | Prestanda och stabilitet |
| 0.95 | Mobil, dator och samtliga teman |
| 0.96 | Säkerhetsgranskning |
| 0.97 | Backup, återställning och uppdateringar |
| 0.98 | Fullständigt deklarationsprov |
| 0.99 | Slutkandidat |
| 1.0 | Första stabila utgåvan efter godkända prov |

För 1.0 ska A01–A07 vara dokumenterade. Kontrollera historiska kurser, verkliga belopp, årsövergångar, avgifter, egna flyttar och upprepade importer. Förklara saldodifferenser. Verifiera K4 mot aktuell vägledning, jämför alla rapportformat och testa återställning, dataskydd och stabil Unraid-drift. Använd syntetiska testdata och oberoende granskning av kritiska beräkningar.

## Möjliga tillval efter 1.0

Ethereum, Litecoin, XRP, Cardano, Dogecoin och andra tillgångar. Skrivskyddade kopplingar där det går till Coinbase, Kraken, Binance, Safello, Trijo och Revolut. Utvärdera staking, kryptobyten, portföljanalys, försäljningssimulering, kvittoidentifiering, installerbar webbapp, utökad Home Assistant-integration och SRU-export.

## 0.23.5 – Safello och köpavgifter

[Total kostnad och dubblettskydd](release-notes/0.23.5.md) i Plånboksflöden.

## 0.23.6 – granskning i journalen

[Verifiering, avgifter, kvitton och kostnadsfria insättningar](release-notes/0.23.6.md) med ny granskning vid ändrat underlag.

## 0.23.7 – Ramp

[Automatisk tolkning av slutkvittot](release-notes/0.23.7.md), kontroll av belopp och matchning mot befintliga köp.

## 0.23.8 – Underlag i journalen

[Förhandsvisa bilder och PDF och hämta flera original samtidigt](release-notes/0.23.8.md).

## 0.23.9 – Granska och samla underlag

[Galleri, miniatyrer, PDF, ZIP, matchningsförslag, granskningsöversikt och komplett årsunderlag](release-notes/0.23.9.md).

## 0.23.10 – Kvittokopplingar

[Befintliga kopplingar och äldre Ramp-kvitton](release-notes/0.23.10.md).

## 0.24.0 – Granskning

[Lokal dokumentanalys, betalningskedjor, dubbletter, avgiftskontroll, saknade underlag, tidslinje, granskningsassistent, årskontroller, mobilvy och händelselogg](release-notes/0.24.0.md).


### Levererat efter 0.24.0

- [0.24.1 – journalnummer och underlag](release-notes/0.24.1.md)
- [0.24.2 – central uppladdning och automatisk matchning](release-notes/0.24.2.md)
- [0.24.3 – Kvar att göra, äldre avgifter och bilder per transaktion](release-notes/0.24.3.md)
- [0.24.4 – historiska kursuppslag för köp](release-notes/0.24.4.md)
- [0.24.5 – läs köp från Bitpanda och Firi](release-notes/0.24.5.md). Nästa verkliga köp används för att kontrollera belopp, avgift, tid och referens mot kvittot.
- [0.24.6 – SEK först och valfri hämtning från NBX](release-notes/0.24.6.md)
- [0.24.7 – säkerhetsgranskning inför migrering](release-notes/0.24.7.md).
- [0.24.8 – ersätt Pillow och ReportLab med libvips och Cairo](release-notes/0.24.8.md). Följ Debians uppdateringar av Cairo och libvips säkerhetsmeddelanden.
- [0.24.9 – nätverksspärr och begränsad filåtkomst för dokumentverktygen](release-notes/0.24.9.md).
- [0.24.10 – senaste uppladdningar och Ramps leveransbilder](release-notes/0.24.10.md).
- [0.24.11 – matcha kompletterande bilder med Ramps slutkvitto](release-notes/0.24.11.md).
- [0.24.12 – matcha Exodus-betalningar och skärmfoton](release-notes/0.24.12.md).

- 0.24.13 · Bitpandas tillgångstyp och förhandsvisning av möjliga uttag efter köp.

- 0.24.14 · Automatisk kontroll av egna överföringar från Bitpanda och varning vid dubbelköp.

- 0.24.15 · Samlad bekräftelse för köp och egen flytt från Bitpanda. Egen flik i Excel för bokförda flyttar.

- 0.24.16 · Historiska prisförslag med senast publicerad EUR-kurs och separat jämförelse för flyttavgifter.
