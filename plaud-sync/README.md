# Plaud Sync

Haalt opnames via Bluetooth van een Plaud Note Pro naar je eigen Windows-pc en zet ze daar om in
tekst. De opnames gaan niet langs de cloud van Plaud.

## Installeren

1. Open op GitHub **Actions → Plaud Sync**, kies de bovenste groene run en download onderaan
   `plaud-sync-windows`.
2. Pak de zip uit en start `PlaudSync-setup.exe`. Het programma is niet ondertekend, dus Windows
   waarschuwt: kies **Meer informatie → Toch uitvoeren**.

## Eerste keer

Zet in de Plaud-app eerst **Private Cloud Sync** en **Sync in idle** (automatisch overzetten) uit, en
sluit de app. De recorder praat met één apparaat tegelijk.

1. Klik op **Inloggen en koppelen** en log in bij Plaud. Dit gebeurt één keer: het programma haalt de
   sleutel van jouw recorder op en vergeet daarna je inlogcode.
2. Druk op de knop van de Note Pro zodat hij wakker is en klik op **Synchroniseren**.
3. Bij de eerste opname wordt het spraakmodel gedownload (1,6 GB, eenmalig).

Daarna is er geen internet meer nodig.

## Mapjes

Mappen in het programma zijn gewone Windows-mappen in `C:\Users\<jij>\Plaud opnames`. Nieuwe opnames
komen in **Nieuw**. Sleep ze naar een map, of kies een map boven het transcript. Ctrl+klik kiest er
meerdere. Elke opname is een `.ogg` (geluid) met een `.txt` (transcript) ernaast.

Kies liever geen map in OneDrive of Dropbox: dan staan de opnames alsnog in een cloud. Maak wel zelf
een back-up.

## Wat gaat er naar buiten?

| Wat | Waarheen | Wanneer |
|---|---|---|
| Je inlog en het serienummer van de recorder | Plaud | Alleen bij het koppelen |
| Niets (alleen een download van het spraakmodel) | huggingface.co | Eén keer per model |
| Opnames en transcripten | Nergens heen | Nooit |

Het programma wist nooit iets op de recorder. Het zet daar alleen de klok gelijk, zodat de datums kloppen.

## Goed om te weten

- **Werk de firmware van de recorder niet zomaar bij.** Het programma ondersteunt protocol 20; nieuwere
  firmware met protocol 30 werkt niet.
- De gebruikersvoorwaarden van Plaud lijken software van derden niet toe te staan.
- Het transcript geeft niet aan wie er spreekt.
- De sleutel staat versleuteld op je pc en werkt alleen onder jouw Windows-account. De opnames zelf
  zijn niet versleuteld; gebruik BitLocker.
- Gaat er iets mis? Het logboek staat in `%LOCALAPPDATA%\PlaudSync\logboek.txt`.

## Ontwikkelen

```
pip install bleak cryptography faster-whisper pywebview send2trash pytest playwright
python -m pytest
python -m plaud_sync
```

`tests/fake_device.py` bootst de recorder na, dus testen kan zonder apparaat. Bronnen: zie `NOTICE`.
