# Installera K4Flow 0.1.0 på Unraid

Första testversionen för x86-64. Använd påhittade affärer och ett unikt testlösenord. Öppna aldrig porten mot internet. HTTP skickar inloggningen okrypterad. Använd bara ett isolerat testnät eller HTTPS via en betrodd proxy. Unraids sparade mall och Docker-konfiguration kan innehålla lösenord i klartext. Skydda även appdata och säkerhetskopior.

## Ny installation

1. Starta arrayen och Docker. Kontrollera att port 8787 är ledig och att du inte har en annan K4Flow-installation.
2. Öppna terminalen i Unraid. Kör följande för att hämta den färdigbyggda versionen från [GitHub](https://github.com/Jfb3rg/k4flow/releases/tag/v0.1.0). Du kan [läsa skriptet](install.sh) först.

   ```bash
   curl -fsSL https://github.com/Jfb3rg/k4flow/releases/download/v0.1.0/install.sh -o /tmp/k4flow-install.sh && bash /tmp/k4flow-install.sh
   ```

3. Välj **Docker → Add Container**. Välj **K4Flow** under användarmallar i **Template**. Ange ditt lösenord och välj **Apply**.
4. Välj **K4Flow → WebUI** eller öppna `http://SERVER-IP:8787` med serverns IP-adress. Logga in som `k4flow`.
5. Kontrollera att version 0.1.0 visas. Lägg in ett påhittat köp, starta om containern och kontrollera att köpet finns kvar.

Skriptet verifierar SHA-256 för mallen och Docker-arkivet, läser in imagen lokalt och sparar mallen på USB-minnet. Det skapar vid behov `/mnt/user/appdata/k4flow` för UID 99 och GID 100. Befintlig mall, container eller data avbryter installationen. En befintlig tom katalog måste vara skrivbar för UID 99. Skriptet startar ingen container. Ingen GitHub-inloggning behövs för filerna.

## Felsökning

- **Ikonen saknas** – öppna [originalikonen](https://raw.githubusercontent.com/Jfb3rg/k4flow/main/app/static/ikon.png) och kontrollera att även servern når raw.githubusercontent.com. Ladda om Docker-vyn.
- **WebUI svarar inte** – kontrollera loggen, porten, lösenordet och skrivrättigheterna för appdata. `/health` ger HTTP 204 när appen kan låsa databasen för skrivning.
- **Registret nekar åtkomst** – om Apply försöker hämta imagen och misslyckas kan du starta den redan hämtade versionen i terminalen. Kör bara om ingen K4Flow-container skapats och port 8787 är ledig.

  ```bash
  read -rs -p "Välj testlösenord " K4FLOW_PASSWORD
  export K4FLOW_PASSWORD
  docker run --pull=never -d --name K4Flow -p 8787:8080 -v /mnt/user/appdata/k4flow:/data -e K4FLOW_PASSWORD ghcr.io/jfb3rg/k4flow:0.1.0
  unset K4FLOW_PASSWORD
  ```

Stoppa och ta bort containern för att avsluta testet. Behåll appdata och ta en separat säkerhetskopia före versionsbyte. Installationsskriptet är endast avsett för nyinstallation.
