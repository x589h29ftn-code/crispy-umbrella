# Naslag

Haalt opnames via Bluetooth van een Plaud Note Pro naar je eigen Windows-pc en zet ze daar om in
tekst, met sprekers. De opnames gaan niet langs de cloud van Plaud. Wie wil, koppelt zijn
Claude-abonnement voor samenvattingen, mindmaps en vragen.

## Installeren

1. Open op GitHub **Actions → Naslag**, kies de bovenste groene run en download onderaan
   `naslag-windows`.
2. Pak de zip uit en start `Naslag-setup.exe`. Het programma is niet ondertekend, dus Windows
   waarschuwt: kies **Meer informatie → Toch uitvoeren**.

## Eerste keer

Zet in de Plaud-app eerst **Private Cloud Sync** en **Sync in idle** (automatisch overzetten) uit, en
sluit de app. De recorder praat met één apparaat tegelijk.

1. Klik op **Inloggen en koppelen** en log in bij Plaud. Dit gebeurt één keer: het programma haalt de
   sleutel van jouw recorder op en vergeet daarna je inlogcode.
2. Druk op de knop van de Note Pro zodat hij wakker is en klik op **Synchroniseren**.
3. Bij de eerste opname wordt het spraakmodel gedownload (1,6 GB, eenmalig). Het blijft staan als je later een nieuwe versie installeert.

Daarna is er voor ophalen en transcriberen geen internet meer nodig.

## Mapjes, labels en transcripten

- Mappen zijn gewone Windows-mappen in `C:\Users\<jij>\Plaud opnames`. Nieuwe opnames komen in
  **Nieuw**. Sleep ze naar een map; Ctrl+klik kiest er meerdere.
- Klik op een regel om die te beluisteren, op een spreker om de naam te geven en op het potlood om
  tekst te verbeteren. Een verbeterd woord kan het programma onthouden voor volgende transcripten.
- Te veel sprekers gevonden? Geef er twee dezelfde naam. Te weinig? Kies **Opnieuw transcriberen** en
  vul in hoeveel mensen er praten.
- In de woordenlijst (**Instellingen**) staat een eerste aanzet met accountantstermen. Zet je eigen
  klantnamen erbij; die krijgen voorrang. Bij **Transcriberen** kun je de kwaliteit op Maximaal zetten.
- Een bestaand geluidsbestand (mp3, m4a, wav, video, …) voeg je toe met de knop naast
  **Synchroniseren**. Het origineel blijft staan.
- Onder **Samenvatting** kun je zelf schrijven of een versie verbeteren; de versie van Claude blijft
  bewaard. Onder **Acties** houd je bij wat er moet gebeuren, per opname of voor een hele map.
- Met het Word-knopje bovenin sla je samenvatting, acties en transcript op als document.
- Met de pijltjes boven de mappen sorteer je mappen en opnames op alfabet of datum. Sleep je een map omhoog
  of omlaag, dan geldt je eigen volgorde. Die volgorde zie je alleen in Naslag, niet in Verkenner.
- Laat je een map midden op een andere map los, dan gaat hij daarin. Laat hem los op **Alle opnames** om er weer
  een hoofdmap van te maken. Dit verplaatst ook de echte map in Windows.
- Sleep de randen tussen de kolommen om ze breder of smaller te maken. Met de knopjes linksboven en onder
  de tabbladen klap je een kolom in (of Ctrl+B voor de mappen). Dubbelklik op een rand zet hem terug.
- Bij elke opname (`.ogg`) horen een `.txt` (transcript), een `.md` (gekozen samenvatting) en een
  `.json` (labels, versies, acties, mindmap en vragen). Ze verhuizen samen mee. Verplaats ze in Verkenner dus
  ook samen.

Kies liever geen map in OneDrive of Dropbox: dan staan de opnames alsnog in een cloud. Maak wel zelf
een back-up: **Instellingen → Back-up maken** kopieert alles wat nieuw is naar bijvoorbeeld een
USB-schijf en verwijdert daar nooit iets.

## Wachtwoord of pincode

**Instellingen → Wachtwoord instellen** versleutelt opnames, transcripten, samenvattingen en acties met
AES-256. Daarna vraagt Naslag bij het openen om je wachtwoord, en opnieuw als je een tijdje niets doet.

- **Bewaar de herstelcode op papier.** Zonder wachtwoord én herstelcode is niets meer terug te halen.
- **Wel beschermd:** iemand die je bestanden kopieert, je laptop of je USB-schijf heeft, of achter je
  onvergrendelde pc gaat zitten terwijl Naslag dicht is.
- **Niet beschermd:** een virus dat al op de pc draait terwijl jij werkt. Dat kan meekijken met wat je typt
  en ziet. Houd Windows en de virusscanner bij en vergrendel Windows (Windows-toets + L).
- **Blijft leesbaar:** de namen van mappen en opnames, de woordenlijst, Word-documenten die je opslaat, wat
  al in de Prullenbak zat en oude back-ups. Maak na het instellen een nieuwe back-up en wis de oude.
- **Wachtwoord gelekt?** Kies **Alles opnieuw versleutelen**. Alleen **Wijzigen** is dan niet genoeg:
  daarbij blijft de sleutel hetzelfde, dus wie een oudere kopie en het oude wachtwoord heeft, kan ook nieuwere
  bestanden openen.
- Na het instellen of opnieuw versleutelen begint **Back-up maken** een nieuwe map. De vorige krijgt
  “oud” in de naam; wis die zelf als de nieuwe goed is.
- Een back-up openen op een andere pc: **Instellingen → Andere map kiezen**, kies de gekopieerde map en typ
  je wachtwoord. Het bestand `syncer-kluis.json` hoort erbij; gooi het niet weg.

## Claude koppelen (mag, hoeft niet)

Open **Instellingen → Claude**, installeer Claude Code en log in met je Claude-account (Pro, Max, Team
of Enterprise; het gratis account werkt niet). Inloggen gebeurt bij Anthropic zelf. Dit programma ziet
je wachtwoord niet en start alleen het programma van Anthropic op jouw pc. Het gebruik telt mee voor
de limieten van je abonnement.

- Per opname vraagt het programma één keer toestemming voordat de tekst naar Claude gaat. Het geluid
  gaat nooit mee.
- Zet je een opname op **Gevoelig**, dan gaat die nooit naar Claude.
- **Klantgegevens?** Bij Pro en Max mag Anthropic gesprekken voor training gebruiken als die keuze
  aan staat. Zet hem uit op <https://claude.ai/settings/data-privacy-controls>. Bij Team en Enterprise
  gebeurt dat standaard niet; die passen beter bij kantoorgebruik.
- Controleer een samenvatting altijd; klik op een tijdstip om het na te luisteren.

## Wat gaat er naar buiten?

| Wat | Waarheen | Wanneer |
|---|---|---|
| Je inlog en het serienummer van de recorder | Plaud | Alleen bij het koppelen |
| Niets (alleen een download van het spraakmodel) | huggingface.co | Eén keer per model |
| De tekst van een transcript en je vraag | Anthropic (Claude) | Alleen na jouw toestemming |
| Geluid | Nergens heen | Nooit |

Het programma wist nooit iets op de recorder. Het zet daar alleen de klok gelijk, zodat de datums kloppen.

## Goed om te weten

- **Werk de firmware van de recorder niet zomaar bij.** Het programma ondersteunt protocol 20; nieuwere
  firmware met protocol 30 werkt niet.
- De gebruikersvoorwaarden van Plaud lijken software van derden niet toe te staan.
- Sprekers heten eerst "Spreker 1, 2, …". Het programma onthoudt bewust geen stemmen: dat zijn
  biometrische gegevens.
- De sleutel staat versleuteld op je pc en werkt alleen onder jouw Windows-account. Zet voor de opnames
  een wachtwoord aan, en gebruik daarnaast BitLocker.
- Gaat er iets mis? Het logboek staat in `%LOCALAPPDATA%\PlaudSync\logboek.txt`.

## Ontwikkelen

```
pip install -e . pytest playwright
python haal_modellen.py
python -m pytest
python -m plaud_sync
```

`tests/fake_device.py` bootst de recorder na en `tests/fake_claude.py` Claude Code, dus testen kan
zonder apparaat en zonder account. Bronnen: zie `NOTICE`.
