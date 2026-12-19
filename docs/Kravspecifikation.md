# K4Flow
## Mål och avgränsning

**Kravspecifikation 1.0 · Förslag för granskning · 19 december 2026**

En svensk privatperson ska kunna följa BTC och SOL från första köp till årligt K4-underlag. Efter grundinställningen ska användaren i normalfallet bara behöva ange verkligt köp- eller säljbelopp när underlag saknas. Valutan hämtas från underlaget eller väljs med ett tryck.

### Vad som ingår i första utgåvan

- **K01 · En app.** En användare, flera plånböcker och handelsplatser, en gemensam journal och en beräkningsmotor. Håll BTC och SOL åtskilda i beräkningen. Visa båda i årsrapporten.
- **K02 · Arbetsflöde.** Läs publika adresser, importera historik, matcha underlag, beräkna SEK och uppdatera rapporter automatiskt. Visa bara avvikelser som kräver ett beslut i inkorgen.
- **K03 · Drift.** Utveckling, tester, bygge och publicering sker på GitHub. Unraid kör den färdiga containern. Ingen kompilering eller utvecklingsmiljö krävs där.
- **K04 · Begränsningar.** Ingen handel, signering, automatisk deklarationsinlämning eller insamling av privata nycklar. SPL-token, NFT, DeFi, staking och komplexa byten ligger utanför automatisk hantering. Bevara upptäckta avvikelser för granskning.
- **K05 · Tidigare data.** Historik för andra valutor i BTC-Declaration ska kunna bevaras och exporteras separat. Redovisa tydligt vilka tillgångar årsrapporten omfattar.

### Beslut om namn, repo och design

K4Flow utvecklas i det egna repot fberg-dev/k4flow. De båda originalprojekten lämnas orörda. Använd BTC-Declaration v0.4.0 som främsta visuella förebild och hämta inspiration från krypto-k4 1.0.7 för teman och automatisering. Behåll originalikonen (K36).

Alla K-krav gäller första utgåvan om de inte uttryckligen är valfria. A-fallen på sista sidan avgör när utgåvan är klar. Senare tillval är fler tillgångar, direktkopplingar till handelsplatser och kvittotolkning.

---

## Från plånbok till journal

**K06 · Första starten.** Välj full historik eller ett verifierat startsaldo per tillgång. Startsaldot ska innehålla bryttid, antal och kvarvarande omkostnadsbelopp i SEK. Visa vilka äldre rader som täcks. Tillåt aldrig dubbelräkning mellan startsaldo och import.

### Bevakning

- **K07 · Bitcoin.** Stöd flera xpub, ypub och zpub samt enskilda adresser. Stöd BIP44, 49, 84 och 86 med val av adressformat. Kontrollera första adressen vid anslutning. Sök både mottagar- och växeladresser med justerbar sökgräns, förvalt 20 oanvända i följd.
- **K08 · Solana.** Bevaka flera publika adresser för inhemsk SOL. Sammanställ förändringen över alla egna adresser. Registrera avgiften en gång om användaren betalade den, även vid misslyckad transaktion. Flagga okända saldoförändringar.
- **K09 · Synkronisering.** Starta vid uppstart, därefter var tionde minut som standard. Tillåt manuellt anrop och ändrat intervall. Förhindra parallella körningar. Hämta alla sidor och återuppta efter nätfel utan luckor. Visa senaste lyckade synk och fel per nätverk.
- **K10 · Bekräftelse.** Visa väntande händelser separat. Bokför bara bekräftade händelser enligt dokumenterad regel per nätverk. Kontrollera nyligen bokförda transaktioner på nytt och flagga ändrad kedjehistorik utan att radera underlaget.

### Matchning och undantag

- **K11 · Identitet.** Använd nätverk, transaktions-ID och vid behov delpost som nyckel. Bevara råhändelse separat från tolkning. Samma transaktion från flera adresser ska få en ekonomisk effekt.
- **K12 · Egna flyttar.** Matcha kända egna adresser och överföringar till och från egna börskonton. Huvudbeloppet ska behålla sitt omkostnadsbelopp. Särredovisa nätverksavgiften och undvik att bokföra växel som köp.
- **K13 · Osäker typ.** En insättning kan vara köp, gåva eller flytt. Vid blandade avsändare, okänd motpart eller flera möjliga matchningar ska appen visa förslag, förklaring och snabbval. Låt övriga transaktioner synkas vidare.

---

## Verkliga belopp och valutakurser

**K14 · Minsta möjliga inmatning.** För en redan identifierad affär ska det räcka att skriva exempelvis 100 USD, 90 EUR eller 1 049 kr. Stöd svenskt decimalkomma och decimalpunkt. Visa om beloppet avser totalt betalt eller faktiskt mottaget och om avgifter ingår. Begär aldrig en manuell växelkurs i normalflödet.

### I vilken ordning väljs beloppet?

1. **K15 · Verifierat SEK-belopp.** Prioritera användarens bekräftade belopp eller matchad faktisk debitering eller utbetalning i SEK. Vid konflikt ska användaren få se båda värdena. Skriv aldrig över ett bekräftat värde vid synk.
2. **K16 · Faktisk affär i USD eller EUR.** Spara originalbelopp, valuta och affärstid. Om SEK-underlag saknas, föreslå omräkning med Riksbankens SEKUSDPMI eller SEKEURPMI för affärsdagen i Stockholm. Vid stängd bankdag används senast föregående publicerade observation. Visa kursdatum och markera att värdet är omräknat.
3. **K17 · Marknadsvärde.** När affärsbelopp saknas, hämta historiskt BTC- eller SOL-pris nära händelsen. Använd i första hand Binance i EUR och konvertera till SEK. Vid fel, använd exempelvis CoinGeckos dagspris i SEK. Visa prisets upplösning. Använd aldrig dagens kurs för en historisk affär.

### Spårbarhet och återhämtning

- **K18 · Kursjournal.** Spara faktiskt belopp, omräknat belopp och prisförslag separat. Visa källa, kurs, enhet, tidpunkt, hämtningstid och vald metod. Behåll tidigare värden vid rättelser. Likställ aldrig USD med USDT eller USDC.
- **K19 · Driftavbrott.** Mellanlagra kurser per tillgång, valuta och tidsintervall. Försök igen med växande väntetid efter fel, även för befintliga rader. Tillfälligt saknad bankkurs ska kontrolleras igen. Saknat belopp får aldrig bli noll kronor automatiskt.
- **K20 · Betalningar.** Vid köp av vara eller tjänst med krypto ska kvittots värde kunna hämtas eller anges. Visa kryptopris som uppskattning när kvitto saknas. Håll utförandetiden för affären åtskild från tidpunkten för bekräftelse på kedjan.

---

## Import och övergång från två appar

**K21 · Importformat.** Stöd Exodus CSV, MoonPay CSV, Ramp CSV, båda apparnas Excel-format samt flexibel Excel-import med val av blad, rubrikrad, valuta och kolumner. Stöd köp och försäljningar där källformatet innehåller uppgifterna. Visa okända format och överhoppade rader med orsak.

### Säker import

- **K22 · Förhandsgranskning.** Visa antal nya, matchade, tidigare inlästa och avvisade rader per tillgång. Visa datumintervall, avgifter, summor och differenser. Tillåt provimport utan att skriva i journalen.
- **K23 · Matchning.** Matcha först på säkert ID. Använd annars tillgång, riktning, antal, avgift och tid. Föreslagen tidsgräns är tre dygn. Acceptera endast entydiga träffar med tillräckligt underlag. Markera tvetydiga träffar för granskning.
- **K24 · Historik.** Beräkna slutdatum separat per tillgång och källa. Inkommande belopp före ett slutdatum får inte automatiskt bli egna flyttar. Bevara filens ordning när tider är lika. Markera saknade datumdelar och undvik påhittad precision.
- **K25 · Rättelser.** Importera som en sammanhållen databastransaktion. Återställ vid fel. En ändrad fil ska visa skillnader före godkännande. Bevara manuella korrigeringar och befintliga kopplingar. Ersätt aldrig all Excel-historik av misstag.
- **K26 · Automatik.** Tillåt valfri lokal importmapp. Läs bara färdigskrivna filer, identifiera tidigare importer och håll exportmappen separat. Importera entydigt underlag direkt efter att användaren aktiverat funktionen.

### Övergång till en app

**K27 · Migrering.** Läs kopior av båda apparnas SQLite-data och relevanta exporter. Skapa först en lokal säkerhetskopia. Visa överlapp och jämför antal, saldo, omkostnadsbelopp samt årsresultat per valuta före och efter. Stäm av differenser före byte. Gör en provåterställning. Lämna originalen orörda tills användaren godkänt övergången.

Ingen privat databas, plånboksadress eller personlig export får behöva skickas till GitHub för migrering eller felsökning.


---

## Beräkning, K4 och export

**K28 · En beräkningsmotor.** Använd heltal i satoshi och lamport samt exakt decimalaritmetik för pengar och kurser. Spara tidsstämplar i UTC och använd Europe/Stockholm för årstillhörighet. Räkna i stabil tidsordning. Rättelser ska uppdatera alla berörda efterföljande år.

### Beräkningsregler

- **K29 · Genomsnitt.** Samla alla plånböcker och handelsplatser för samma tillgång. Vid köp ökar antal och sammanlagt omkostnadsbelopp. Vid avyttring används genomsnittet omedelbart före händelsen. För över kvarvarande innehav och kostnad till nästa år.
- **K30 · Avgifter.** Spara handelsavgift, växlingsavgift och nätverksavgift var för sig med valuta och eventuell koppling till totalbeloppet. Dra aldrig en inkluderad avgift två gånger. Testa köp, sälj, betalning, egen flytt och avgift i annan valuta separat.
- **K31 · Regler före publicering.** Dokumentera vald behandling av varje avgiftstyp, avyttring, valutakurs och avrundning för aktuellt inkomstår mot Skatteverkets vägledning. Ange regelversion i rapporten. Olösta fall ska hindra slutmarkering och ha en tydlig förklaring.
- **K32 · Avstämning.** Visa beräknat och observerat saldo per tillgång med förklaring av skillnader. Negativt saldo, saknad historik, tvetydiga dubbletter eller omotiverad nollkostnad ska stoppa slutmarkering även när felet ligger i ett tidigare år.

### Rapport och filer

- **K33 · K4 avsnitt D.** Välj inkomstår. Visa ingående och utgående balans, antal, försäljningspris, omkostnadsbelopp och resultat per affär. Summera vinster och förluster separat per tillgång. Redovisa nollresultat i avstämningen. Visa eventuell skatteeffekt separat från beloppen som ska föras över.
- **K34 · Export.** Visa utkast även med öppna frågor och märk det tydligt. Erbjud granskat underlag först när kontrollerna passerats. Stöd utskrift till PDF och Excel med transaktionsblad, årsöversikt, källor och kontrollerbara formler. Uppdatera lokal Excel-kopia automatiskt efter ändring. Bevara senast fungerande fil vid fel.
- **K35 · Reproducerbarhet.** Webb, Excel och utskrift ska ge samma rapportbelopp. Spara rapportversion och avstämningsstatus. En ändrad äldre post ska markera berörda tidigare exporter som inaktuella.

---

## Gränssnitt, integritet och leverans

**K36 · Beslutad ikon.** Använd originalfilen ikon.png (512 × 512 pixlar) i appen och Unraid. Behåll färger, proportioner, mynt, kursgraf och K4-bricka i alla storlekar. Skala endast för visning. Kontrollera små storlekar på ljus och mörk bakgrund. För Unraid ska en separat ikonadress testas utan GitHub-inloggning från serverns nät. En privat raw-länk får inte användas. Kontrollera både HTTP 200, bildinnehåll och att ikonen visas i Docker-vyn.

### Daglig användning

- **K37 · Svenska på mobil och dator.** Översikt med saldo, genomsnitt, resultat, senaste synk och antal öppna frågor. Navigering till transaktioner, import, K4 och inställningar. Erbjud ljust och mörkt tema, tangentbordsstyrning och synlig fokusmarkering. Utgå från BTC-Declaration med valutaflikar, årsväljare, saldoavstämning och K4 sida vid sida på dator, följt av expanderbara transaktionsrader. Stapla korten på mobilen. Behåll krypto-k4:s möjlighet till temaval.
- **K38 · Inkorg.** Filtrera på år, tillgång, plånbok, typ och status. Visa källa, beräkning och ändringshistorik. Skilj på verifierad, uppskattad och behöver granskas med både text och symbol. Visa knapp för att rätta och ångra.
- **K39 · Aviseringar.** Erbjud valfri ntfy och Home Assistant. Meddela bara vid behov, samla upprepade fel och dölj belopp och adresser som standard.

### Drift och dataskydd

- **K40 · Privat som standard.** Kräv lokal aktivering och inloggning. Skydda sessioner och ändringsanrop. Avvisa privata nycklar och återställningsord. Maskera adresser och hemligheter i loggar. Visa vilka publika adresser som skickas till externa tjänster och tillåt egna noder.
- **K41 · Lagring.** Spara journal, kursdata, inställningar och rapporter i beständig lokal volym. Erbjud versionsmärkt säkerhetskopia och validerad återställning. Begränsa filstorlek och hantera importerad fritext som text vid Excel-export.
- **K42 · GitHub.** Testa varje ändring i GitHub Actions med syntetiska data. Kör enhets-, integrations-, migrations- och exporttester. Publicera godkänd version till GHCR med versionsnummer, latest och versionsanteckningar. Dokumentera återgång inklusive databasåterställning. Ingen automatisk uppdatering av användarens Unraid krävs.

---

## Acceptansprov för första utgåvan

**Godkännandekrav.** Kör samtliga fall på syntetiska data i GitHub Actions där det går. Dokumentera manuella kontroller, datakällor och resultat i versionsunderlaget. Belopp och kurser nedan är testvärden.

- **A01 · Valuta, K14–19.** 100 USD × 10,35 ger 1 035 SEK. 100 EUR × 11,20 ger 1 120 SEK. Verifierad betalning på 1 049 SEK ska vinna över beräknat värde och ligga kvar efter ny synk. Prova helg, kursavbrott och återhämtning.
- **A02 · Matchning, K06–13.** Samma BTC-händelse via två adresser, Excel och Exodus ska påverka saldot en gång. Egen flytt med växel ska bara minska totalantalet med avgiften. Blandade avsändare ska kräva granskning.
- **A03 · Import, K20–27.** Läs MoonPay och Ramp i tre valutor två gånger. Antal och summor ska vara oförändrade. Testa identiska köp samma dag, olika slutdatum för BTC och SOL, saknade datum och avbruten import.
- **A04 · Matematik, K28–31.** Köp 1 BTC för 100 000 kr och 1 BTC för 200 000 kr. Sälj 0,5 BTC för 90 000 kr utan avgift. Förväntad vinst är 15 000 kr. Kvar är 1,5 BTC med 225 000 kr i omkostnadsbelopp. Kör separata verifierade avgiftsfall.
- **A05 · År och export, K32–35.** En händelse 31 december kl. 23.30 UTC ska tillhöra nästa år i Stockholm. Prova vinst, förlust och nollresultat. Räkna om Excel i en kalkylmotor och jämför med appen. Bristande saldo eller saknat underlag ska hindra slutmarkering.
- **A06 · Användning, K01–05 och K36–39.** Slutför ett matchat köp utan inmatning. Komplettera en känd försäljning med enbart belopp och valuta. Kontrollera mobilbredd 360 px, båda teman och att en oklar insättning ger en enda avisering.
- **A07 · Återställning, K40–42.** Migrera båda testdatabaserna, starta om containern och återställ föregående version från kopia. Kontrollera saldo, belopp, historik och att inga privata data finns i loggar, bygge eller publicerad image.

### Referenser för genomförandet

[Skatteverket · Kryptovalutor](https://www.skatteverket.se/privat/skatter/vardepapper/andratillgangar/kryptovalutor) · [Riksbanken · Valutaserier](https://www.riksbank.se/sv/statistik/rantor-och-valutakurser/hamta-rantor-och-valutakurser-via-api/serier-for-apiet/)

[Källkod · BTC-Declaration](https://github.com/fberg-dev/BTC-Declaration/tree/c9a224da5ebd365e07624773a6ed74fca745896b) · [Källkod · krypto-k4](https://github.com/fberg-dev/krypto-k4/tree/24d16bbed309dadf5a81682d2da7c9ce760f6eaf)
