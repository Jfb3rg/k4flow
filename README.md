<img src="app/static/ikon.png" width="96" alt="K4Flow">

# K4Flow

Svensk kryptojournal för BTC och SOL. Den första testversionen har manuell registrering, årsöversikt, löpande genomsnittsberäkning och preliminärt K4-underlag. Använd syntetiska testdata. Separata kryptoavgifter, import, kedjesynk, säkerhetskopiering och slutlig export återstår.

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
