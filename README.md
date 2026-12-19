<img src="app/static/ikon.png" width="96" alt="K4Flow">

# K4Flow

Svensk kryptojournal för BTC och SOL. Den första testversionen har manuell registrering, årsöversikt, löpande genomsnittsberäkning och preliminärt K4-underlag. Använd syntetiska testdata. Separata kryptoavgifter, import från filer, säkerhetskopiering och slutlig export återstår.

[Öppna kravspecifikationen](docs/Kravspecifikation.md) · [Skärmbild med exempeldata](docs/journal.png)

## Testa lokalt med Docker

Kör i repots rot med Bash. Spara lösenordet i en lösenordshanterare. Logga in som `k4flow` på [localhost](http://127.0.0.1:8080). Bind bara till localhost. HTTP Basic kräver HTTPS vid användning över nätverk.

```bash
docker build -t k4flow:test .
read -rs -p "Välj lösenord: " K4FLOW_PASSWORD
export K4FLOW_PASSWORD
docker run --name k4flow-test -d -p 127.0.0.1:8080:8080 -v k4flow-test:/data -e K4FLOW_PASSWORD k4flow:test
unset K4FLOW_PASSWORD
```

Journalen finns i Docker-volymen. Ett startsaldo ersätter tidigare historik. Ange antal och kvarvarande omkostnadsbelopp i SEK. Registrera aldrig samma innehav två gånger. Ångrade poster utesluts från beräkningen men sparas i databasen.

USD och EUR omräknas med Riksbankens kurs för lokalt affärsdatum i Stockholm, på helg används fredagens kurs. Endast serie och datumintervall skickas. Vid saknad kurs, även på helgdag, avbryts registreringen. Försök igen eller använd faktiskt SEK-belopp. Ett angivet faktiskt SEK-belopp har företräde. Tvetydiga klockslag vid tidsomställning avvisas.

## Test och distribution

GitHub Actions kör `python -m unittest -v`, bygger containern och testar uppstart. Ingen stabil version är publicerad.

[Ikon för Unraid](https://raw.githubusercontent.com/Jfb3rg/k4flow/main/app/static/ikon.png) · Kontrollera även visningen i Docker-vyn före distribution.

## Bevakning av BTC och SOL

[Inkorgen med syntetiska testdata](docs/bevakning.png)

Välj BTC eller SOL, öppna **Bevakning** och spara publika adresser. För BTC krävs även egna växeladresser. Kontonycklar som xpub stöds ännu inte. Ange aldrig en privat nyckel eller återställningsord. Ta bort adresserna och spara för att stoppa bevakning. Historiska händelser och journalposter finns kvar.

Synken startar vid uppstart och när urvalet ändras. Den körs sedan var tionde minut. Välj **Synka nu** för en extra körning och ladda om sidan när den är färdig. Ange vid behov miljövariabeln `SYNC_SECONDS` (minst 60). Kör en Gunicorn-worker per databas.

Adresser lagras i den lokala SQLite-databasen och skickas till mempool.space respektive Solanas publika RPC. Egna tjänster kan väljas med `BTC_API` (Esplora-bas) och `SOL_RPC` (JSON-RPC). Använd bara betrodda tjänster. Inga adresser ska lagras i GitHub eller i Docker-imagen.

### Vad inkorgen gör

- Visar bekräftade BTC-händelser och finaliserade SOL-händelser. Tidpunkten är blocktid i Stockholm. Kontrollera affärstid mot kvitto.
- Håller händelser utanför K4 tills de bekräftas. Kontrollera att insättningen faktiskt är ett köp och inte exempelvis en egen flytt. Vid en enkel händelse utan separat nätverksavgift kan du ange belopp och valuta. Matchande journalposter med samma mängd och riktning inom tre dygn kan kopplas efter granskning.
- Blandade BTC-ägare, tokenhändelser, flyttar och separata avgifter kräver ytterligare granskning. Deras effekt på K4 ingår inte automatiskt. Att ignorera en rad ändrar inte journalen.
- Vid byte av adressurval markeras gamla händelser tills de återfunnits. Om ett kopplat belopp ändrats spärras ny bokföring. Kontrollera mot originalunderlag innan en journalpost ångras.

### Begränsningar i testversionen

En bekräftelse räcker för BTC. Redan sparade transaktioner kontrolleras inte mot kedjeomorganisationer vid ordinarie synk. Synken läser historiksidorna på nytt och kan ta tid. Vid nätfel sparas inte ofullständiga resultat för den berörda valutan. Testerna använder simulerade svar, ingen riktig plånbok. Använd inte inkorgen som enda underlag för deklarationen.
