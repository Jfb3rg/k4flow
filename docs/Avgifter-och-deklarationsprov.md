# Avgifter och deklarationsprov för K4Flow 0.22.3

Granskningen gäller privatpersoner, BTC och SOL. Provåret är 2024 med ingående affärer från 2023 och överföring av saldon till 2025. Provet använder påhittade affärer. Ingen deklaration skickas in.

## Vad som har kontrollerats

[Skatteverket om kryptovalutor](https://www.skatteverket.se/privat/skatter/vardepapper/andratillgangar/kryptovalutor) beskriver genomsnittsmetoden, betalning för tjänster och förenklad redovisning på K4 avsnitt D. K4Flow räknar varje kryptovaluta för sig och särredovisar vinster och förluster. Hela förlusten visas på K4. Skatteuppskattningen räknar med 70 procent av förlusten.

[Inkomstskattelagen, 44 kap. 13–14 §§](https://www.riksdagen.se/sv/dokument-och-lagar/dokument/svensk-forfattningssamling/inkomstskattelag-19991229_sfs-1999-1229/) ligger till grund för att skilja anskaffningsutgifter från utgifter för avyttring. Namnet på en avgift räcker inte för att avgöra om den hör till en affär.

| Avgift | Så behandlar K4Flow beloppet | Kontroll mot originalet |
|---|---|---|
| Handelsavgift vid köp | Totalt betalt ingår i omkostnaden. En specificerad avgift i pengar är en anteckning. | Kontrollera att anskaffningsutgiften bara ingår en gång. |
| Handelsavgift vid sälj | Använd det belopp du fått efter försäljningsutgifter i pengar, före separat kryptoavgift. | Dra inte av en avgift som redan ingår i nettot igen. |
| Växlingsavgift | En specificerad avgift ändrar inte bokfört belopp. | Stäm av valutaväxlingen, faktiskt SEK-belopp och sambandet med affären. |
| Uttagsavgift eller nätverksavgift i pengar | Ingen extra automatisk justering. | Kontrollera om kostnaden verkligen hör till köpet eller försäljningen. En privat flytt är inte i sig en försäljning. |
| Nätverksavgift i krypto vid försäljning | Vid separat försäljningsavgift minskar avgiftens värde försäljningspriset. Betalningen för tjänsten får en egen avyttring. | Ange sålt antal utan avgift och försäljningsbelopp före denna avgift. Kontrollera tjänstens värde i SEK. |
| Egen flytt med oförändrat ägande | Flyttat antal påverkar inte totalt innehav. En kryptoavgift minskar innehavet och får ett eget resultat. Inget extra försäljningsavdrag för flytten. | Kontrollera båda plånböckerna. Om mottagaren får förfoga över tillgången kan transaktionen ha en annan innebörd. |
| Fristående avgift betald med krypto | Behandlas som betalning för en tjänst. | Kontrollera värdet och att samma avgift inte redan finns vid en försäljning. |
| Historisk Krypto-K4 | En samlad säljavgift ligger kvar i avyttringen. En historisk justering räknas inte som verifierad avgift. | Kontrollera fördelningen mellan försäljning och avgift mot originalet. Den kan påverka vinst- och förlustgrupperna. |

**Begränsning.** Skatteverkets [särskilda vägledning om transaktionsavgifter](https://www4.skatteverket.se/rattsligvagledning/409288.html) gick inte att läsa vid granskningen. [Divlys svenska genomgång](https://divly.com/sv/guides/sweden) ger stöd för programmets behandling av flyttavgifter. Det är en sekundärkälla. Kontrollera särskilt avgifter utan tydlig koppling till en affär och reglerna för respektive inkomstår med Skatteverket. Provet verifierar beräkningen enligt angivna antaganden. Det avgör inte avdragsrätten i ett enskilt fall.

## Import

- Revoluts avgift visas för jämförelse. Kontrollera om den redan ingår i köpbeloppet. Ett uttag kan vara en egen flytt.
- För MoonPay-köp summeras grundbelopp och angivna avgiftsfält. För sälj används utbetalningen. Ramp använder filens belopp i pengar. Jämför med faktisk debitering eller utbetalning.
- En vanlig tabell med separat avgift i pengar kräver att totalbeloppet förtydligas. Exodus och nätverksdata kan sakna affärens pris.
- Olika belopp för samma specificerade avgift kräver kontroll. Ett extra likadant köp efter samlad Krypto-K4-import ska gå till inkorgen för granskning. Vid möjliga dubbletter mellan två historikformat ska originalen jämföras.
- För nätverkets transaktions-ID i egna tabeller används rubriken `Txid`. `Transaktions-ID` behandlas som en referens som även kan vara ett ordernummer.

## Reproducerbara prov

Kör `python -m unittest tests.test_reference_calculation tests.test_declaration_audit tests.test_import_audit` med projektets beroenden. Installera även `pdftotext` för kontroll av texten i PDF-filer.

1. Skatteverkets räkneexempel med samma antal och priser för respektive testvaluta gav 15 620 kr i vinst, 5 000 kr i förlust och 3 500 kr i avdragsgill förlust.
2. Köp av två enheter för 200,01 kr ger exakt 100,005 kr per enhet. Vid försäljning av en enhet för 150 kr visas 100,01 kr i omkostnad och 49,99 kr i vinst. Kvarvarande omkostnad är fortfarande exakt 100,005 kr. Två lika försäljningar summeras före avrundning.
3. I deklarationsprovet ger BTC 49,99 kr i vinst och SOL 10,01 kr i förlust. Resultatet före skatt är 39,98 kr. Provet omfattar återimport, klarmarkering, webbsida, K4-PDF, årsrapport, Excel, CSV, ZIP, lokal inlämningsanteckning, återställning och ändring av en tidigare affär.
4. I avgiftsprovet ger fyra köp om 100 kr vardera, en försäljning och tre avgifter i krypto ett slutsaldo på 2,7 BTC. Vinsten är 40 kr och förlusten 2 kr. De fyra avgifterna i pengar är redan inräknade i köpen.

## Plånboksflöden i 0.23.4

Kontroll 25 december 2026. Skatteverkets sida [Kryptovalutor](https://www.skatteverket.se/privat/skatter/vardepapper/andratillgangar/kryptovalutor) beskriver genomsnittsmetoden över samtliga plånböcker för samma valuta samt betalning med krypto för tjänster och hur dessa värderas. Sidan hänvisar till en [särskild vägledning om transaktionsavgifter](https://www4.skatteverket.se/rattsligvagledning/409288.html). Den var fortfarande inte åtkomlig vid kontrollen. Den specifika tolkningen för avgift vid egen flytt har stöd i [Divlys genomgång](https://divly.com/sv/guides/sweden), en sekundärkälla. En saldoavstämning kan inte fastställa avdragsrätt, ägande, ersättning i kronor eller om en viss differens var en nätverksavgift.

Programmet behåller separata vinst- och förlustgrupper i K4. Den gamla justeringen tas ur beräkningen samtidigt som avgifterna läggs in. Samma slutsaldo kan ge ändrat omkostnadsbelopp och påverka flera år. Kontrollera särskilt transaktionsordning, tidszoner, köpavgifter, tidigare innehav och överföringar till andra personer. Uppskattade värden märks i avgiftsöversikten.
