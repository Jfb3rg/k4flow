# Installera K4Flow 0.24.16 på Unraid

Testversion för x86-64. Använd påhittade affärer och ett unikt testlösenord. Öppna aldrig porten mot internet. HTTP skickar inloggningen okrypterad. Använd bara ett isolerat testnät eller HTTPS via en betrodd proxy. Unraids sparade mall och Docker-konfiguration kan innehålla lösenord i klartext. Skydda även appdata och säkerhetskopior.

## Uppdatera med latest

Skapa en kopia i K4Flow och ladda ner den. I Unraids Docker-vy väljer du **Check for Updates → Update** för K4Flow. Behåll appdata och eventuell backupmapp. Kontrollera efteråt att 0.24.16 visas och att saldot stämmer. Säkerhetskopior finns nu under **Inställningar**.

## Revolut X

[Anslut med enbart läsbehörighet](../release-notes/0.23.2.md). Använd ett starkt, unikt K4Flow-lösenord och en skyddad anslutning. De krypterade filerna `/data/.revolut-v1` och `/data/.revolut-history-v1` ligger utanför journalens säkerhetskopior. Skydda appdata och Docker-inställningarna. Vid ändring av `K4FLOW_PASSWORD` behöver du ansluta igen.

## Plånbokssynk

I **Mina plånböcker** ser du vilken typ av nod som används. Standardintervallet är 600 sekunder. Ändra `SYNC_SECONDS` för ett annat intervall, minst 60 sekunder. Ange en egen Esplora-basadress i `BTC_API` eller Solana RPC-adress i `SOL_RPC` i containerns inställningar. Använd en betrodd nod för rätt nätverk och skydda eventuella nycklar i konfigurationen. [Läs om synk och begränsningar](../release-notes/0.19.0.md).

## Frivilligt dokumentarkiv

Standardplatsen är `/data/arkiv` i appdata. För en annan disk, lägg till **Path** med container path `/data/arkiv` och en egen privat, skrivbar värdmapp för UID 99 före första uppladdningen. Behåll kopplingen vid uppdateringar. Använd separata mappar för import, arkiv och säkerhetskopior. [Hantera och reparera original](../release-notes/0.18.0.md).

## Uppdatera från en versionslåst installation

1. Välj **Säkerhetskopior → Skapa kopia nu** i K4Flow. Öppna kopian och välj **Ladda ner**. Spara filen privat.
2. Välj **Docker → K4Flow → Edit** i Unraid. Ändra **Repository** till `ghcr.io/jfb3rg/k4flow:latest`. Låt appdata, lösenord och portar vara kvar. Hoppa över installationsskriptet vid uppdatering.
3. Lägg eventuellt till sökvägen nedan. Välj **Apply**. Öppna WebUI och kontrollera versionsnummer, journal och tidigare kopior. Välj tema högst upp.

### Kommande uppdateringar

Med `latest` följer du den senaste publicerade testversionen. Använd **Check for Updates** och sedan **Update** i Unraids Docker-vy när du vill installera en ny version. En omstart hämtar ingen ny image. Kontrollera versionsnumret i K4Flow efteråt. Vill du stanna på en bestämd version kan du ange `ghcr.io/jfb3rg/k4flow:0.24.16` i stället.

## Kryptering och provåterställning

För en enda krypterad kopia väljer du **Inställningar → Säkerhetskopior → Skapa kopia med egen lösenfras**. För automatisk kryptering skapar du en privat textfil med en unik lösenfras på en rad, 16–512 tecken, i UTF-8. Säkerhetskopiera lösenfrasen separat. Montera filen skrivskyddat som `/run/secrets/k4flow_backup` med läsrättighet för UID 99. Ange sökvägen till den befintliga filen som Host Path i Unraid. Aktivera sedan **Automatisk kryptering** i K4Flow. Behåll monteringen vid uppdateringar.

Skapa en kopia och välj **Provåterställ** innan du förlitar dig på den. [Guide till filerna, utrymmet och återställning på en ny server](../release-notes/0.22.0.md).

## Välj egen backupmapp

Standard är `/data/backups` i appdata. För en separat plats behöver du göra en koppling i Unraid en gång.

1. Skapa en privat katalog för just den här journalen, gärna på en annan fysisk enhet. Den måste vara läs- och skrivbar för UID 99 och GID 100. Kopiorna är okrypterade som standard. Dela aldrig katalogen mellan flera installationer.
2. Under **Docker → K4Flow → Edit** väljer du **Egen backupmapp**. Om du har kvar mallen från 0.1.0 väljer du i stället **Add another Path, Port, Variable, Label or Device → Path**. Ange **Container Path** `/backups`, **Host Path** din privata katalog, exempelvis `/mnt/user/Privat/K4Flow`, och **Access Mode** Read/Write. Välj **Apply**.
3. I K4Flow väljer du **Inställningar → Säkerhetskopior → Egen mapp i Unraid → Testa och spara**. Välj **Skapa kopia nu** och kontrollera att filen finns i den valda katalogen.

Valet sparas med appdata. Alla nya manuella kopior, dagliga kopior och skyddskopior går till vald plats. Växla tillbaka till **Appdata** för att se gamla kopior. Flytta inga filer medan kopiering pågår. Om `/backups` saknas i containern stoppas kopieringen tills du återansluter mappen eller väljer Appdata. Skrivtestet kan inte avgöra vilken fysisk disk som finns bakom en sökväg.

## Ny installation

1. Starta arrayen och Docker. Kontrollera att port 8787 är ledig och att du inte har en annan K4Flow-installation.
2. Öppna terminalen i Unraid. Kör följande för att hämta den färdigbyggda versionen från [GitHub](https://github.com/Jfb3rg/k4flow/releases/tag/v0.24.16). Du kan [läsa skriptet](install.sh) först.

   ```bash
   curl -fsSL https://github.com/Jfb3rg/k4flow/releases/download/v0.24.16/install.sh -o /tmp/k4flow-install.sh && bash /tmp/k4flow-install.sh
   ```

3. Välj **Docker → Add Container**. Välj **K4Flow** under användarmallar i **Template**. Ange ditt lösenord och välj **Apply**.
4. Välj **K4Flow → WebUI** eller öppna `http://SERVER-IP:8787` med serverns IP-adress. Logga in som `k4flow`.
5. Kontrollera att version 0.24.16 visas. Lägg in ett påhittat köp, starta om containern och kontrollera att köpet finns kvar.

Skriptet verifierar SHA-256 för mallen och Docker-arkivet, läser in imagen lokalt och sparar mallen på USB-minnet. Det skapar vid behov `/mnt/user/appdata/k4flow` för UID 99 och GID 100. Befintlig mall, container eller data avbryter installationen. En befintlig tom katalog måste vara skrivbar för UID 99. Skriptet startar ingen container. Ingen GitHub-inloggning behövs för filerna.

## Felsökning

- **Ikonen saknas** – öppna [originalikonen](https://raw.githubusercontent.com/Jfb3rg/k4flow/main/app/static/ikon.png) och kontrollera att även servern når raw.githubusercontent.com. Ladda om Docker-vyn.
- **WebUI svarar inte** – kontrollera loggen, porten, lösenordet och skrivrättigheterna för appdata. `/health` ger HTTP 204 när appen kan låsa databasen för skrivning.
- **Registret nekar åtkomst** – om Apply försöker hämta imagen och misslyckas kan du starta den redan hämtade versionen i terminalen. Kör bara om ingen K4Flow-container skapats och port 8787 är ledig.

  ```bash
  read -rs -p "Välj testlösenord " K4FLOW_PASSWORD
  export K4FLOW_PASSWORD
  docker run --pull=never -d --name K4Flow -p 8787:8080 -v /mnt/user/appdata/k4flow:/data -e K4FLOW_PASSWORD ghcr.io/jfb3rg/k4flow:0.24.16
  unset K4FLOW_PASSWORD
  ```

Stoppa och ta bort containern för att avsluta testet. Behåll appdata och ta en separat säkerhetskopia före versionsbyte. Installationsskriptet är endast avsett för nyinstallation.

## Valfri importmapp

Öppna **Inställningar → Automatisk importmapp**. Välj **Appdata** för att skapa undermappen `import` i K4Flows datamapp. Med standardinställningarna blir det `/mnt/user/appdata/k4flow/import`. Du behöver inte ändra containern för detta alternativ.

För en separat privat katalog öppnar du **Docker → K4Flow → Edit**. Lägg till en sökväg (Path) om din befintliga mall saknar fältet. Välj en egen Host Path för import, sätt Container Path till `/imports` och välj **Read Only**. UID 99 behöver kunna läsa katalogen och filerna. Välj sedan **Egen mapp** i appen. Använd aldrig backupplatsen eller exportkatalogen som importmapp.

Lägg bara färdigskrivna filer i mappen. K4Flow kontrollerar mappen ungefär var 30:e sekund och läser en fil först när den varit oförändrad vid två kontroller. Originalen lämnas kvar. Flytta undan tidigare filer innan du återaktiverar mappen efter rensning eller återställning.

## Användarnamn

Standardnamnet är `k4flow`. Du kan [byta eller återställa användarnamnet](../release-notes/0.14.1.md) utan att ändra lösenordet.

## Bitpanda och Firi

Lägg till en maskerad variabel per tjänst i Docker → K4Flow → Edit. Använd `BITPANDA_API_KEY` för Bitpanda och `FIRI_API_KEY` för Firi. Välj endast läsbehörighet. Variablerna är valfria och kan behöva läggas till manuellt i befintliga installationer. Välj Apply och öppna **Underlag** i K4Flow.
Med en Bitpanda-nyckel läser K4Flow även historiken när du öppnar en ny insättning i inkorgen och när du försöker bokföra den som köp. Se [kontrollen av egna överföringar](../release-notes/0.24.14.md).

Nycklarna finns i containerns miljö och kan sparas i Unraids mall. Skydda åtkomsten till Docker och mallen. Läs [anvisningarna för första köpet](../release-notes/0.24.5.md).

### NBX · avstängt som standard

[NBX-nycklar kan användas för handel](https://support.nbx.com/hc/en-us/articles/54185826916881-Can-I-use-AI-agents-and-trading-bots-with-NBX). Lämna fälten tomma om du vill ha enbart läsbehörighet. K4Flow kan visa SEK för andra tjänster utan NBX.

Om du accepterar risken finns fyra maskerade variabler i de avancerade inställningarna. I en befintlig mall kan du lägga till `NBX_ACCOUNT_ID` (konto), `NBX_KEY_ID` (nyckel-ID), `NBX_SECRET` (base64) och `NBX_PASSPHRASE` (lösenfras). Skydda mallen och Docker. Återkalla nyckeln hos NBX efter testet och ta bort värdena ur mallen.

### Integritet i 0.24.7

- Använd ett betrott nät. För HTTPS via en egen proxy kan du sätta `K4FLOW_HTTPS=1` när du har kontrollerat att du kan nå tjänsten via HTTPS. Då kräver sessionskakan HTTPS. Behåll standardinställningen om du använder lokal HTTP. Variabeln installerar inget certifikat.
- Använd den slutliga HTTP- eller HTTPS-adressen för egna noder. K4Flow följer inga omdirigeringar vid kedje- och kursuppslag. Noden ser de publika adresser som efterfrågas.
- Kontrollera original före uppladdning. K4Flow letar efter vissa nyckelformat och engelska återställningsord i text. Bilder, PDF-filer och dolda uppgifter kan innehålla hemligheter som kontrollen missar. Arkiverade original följer med i säkerhetskopian.
- Begränsa åtkomst till appdata, Docker och Unraids mallar. Maskerade inställningar kan fortfarande läsas av den som administrerar servern. Vid återgång, behåll en separat säkerhetskopia från före uppdateringen och använd motsvarande version i en egen datamapp.

### Filskydd från 0.24.9

Kontrollera **Inställningar → Dokumentarkiv** efter uppdatering. Filskydd aktivt betyder att både nätverksspärren och filisoleringen fungerar. Vid begränsat filskydd fungerar bara nätverksspärren. Använd då enbart betrodda filer. [Läs om skyddet](../release-notes/0.24.9.md).

### Bild- och PDF-stöd i 0.24.8

libvips, Cairo, teckensnitt, Tesseract och Poppler ingår i containern. Inga extra paket behöver installeras på Unraid. För lokal utveckling på Debian behövs bland annat `libcairo2`, `fonts-liberation`, `fonts-dejavu-core`, `util-linux`, `poppler-utils`, `tesseract-ocr-eng` och `tesseract-ocr-swe` samt paketen i `requirements.txt`.
