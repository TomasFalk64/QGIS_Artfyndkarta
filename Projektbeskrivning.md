# Artfyndskartor – automatiserad kartframställning i ChatGPT

## Bakgrund

Jag har tidigare utvecklat ett Pythonprogram för QGIS som automatiserar framställningen av kartor över artobservationer. Programmet läser in en bakgrundskarta och en Excel-fil med artfynd, numrerar arterna, symboliserar fyndpunkterna efter rödlistningsklass och skapar en kartlayout.

Originalprogrammet finns i GitHub-repositoryt:

https://github.com/TomasFalk64/QGIS_Artfyndkarta

Med hjälp av Codex i VS Code har en fristående version, `artfyndskarta.py`, utvecklats som inte är beroende av QGIS.

## Syfte och mål

Målet är att kunna skapa rapportfärdiga artfyndskartor och tillhörande artlistor direkt i ChatGPT, utan att behöva starta QGIS eller manuellt bearbeta geografiska data.

Kartframställningen ska vara reproducerbar och följa fördefinierade regler för numrering, sortering, symbolisering och etikettplacering.

Det ska samtidigt vara möjligt att anpassa kartans utseende och innehåll genom instruktioner i chatten, utan att behöva ändra programkoden.

## Arbetsflöde

Vid framställning av en karta bifogar jag två obligatoriska filer och eventuellt en polygon:

- En bakgrundskarta i GeoTIFF-format.
- En Excel-fil med artobservationer, exempelvis en export från Artportalen.
- Valfritt: en polygon som avgränsar undersökningsområdet, i GeoJSON- eller GeoPackage-format.

ChatGPT ska använda det bifogade Pythonprogrammet för att bearbeta filerna, skapa kartan och sammanställa artlistan.
Om polygon saknas ska ChatGPT automatiskt använda bakgrundskartans utbredning
och inte efterfråga en polygon. Detta stöds av både Python-API och kommandorad.

## Kartans innehåll

- Bakgrundskarta.
- Undersökningsområdets avgränsning, om polygon bifogas.
- Artfynd med färgsättning efter rödlistningsklass.
- Artnummer vid fyndpunkterna.
- Anpassad symbolstorlek och etikettplacering vid tätt liggande fynd.
- Eventuella buffertzoner kring särskilda arter, för närvarande knärot.
- Skalstock och nordpil nere till höger med diskret bakgrund.

Kartan fyller hela utdatafilen utan informationspanel, karttitel, teckenförklaring
eller observationsstatistik. Proportionerna följer undersökningsområdets
begränsningsruta med 25 meters marginal på varje sida. Standardupplösningen är
300 dpi, med samma kartinnehåll och layout i PNG och PDF.
Bakgrundens interna upplösning begränsas separat till normalt 200 effektiva dpi.
Gränsen kan ändras med `background_max_dpi`, exempelvis till 300 genom en
instruktion i chatten. Lägre källupplösning behålls och PDF behåller vektorobjekten.
Utan polygon följer utsnitt och proportioner GeoTIFF-filens geografiska
utbredning, transformerad till kartans koordinatsystem med förtätade kanter.
Ingen extra marginal eller röd områdesgräns läggs till.

Som standard inkluderas alla observationer inom kartutsnittet, även utanför
polygonen. Polygonurval är valbart. Saknad rastertäckning visas ljusgrå med
varning; undersökningsområdet beskärs inte för att dölja bristande täckning.
Utan polygon inkluderas också alla observationer inom det visade kartutsnittet,
med exakt samma urval i artlistan. `inside_only=True` utan polygon ger ett tydligt fel.

Artnumreringen ska följa reglerna i det befintliga programmet. Samma art ska ha samma nummer på kartan och i artlistan.

## Resultat

Programmet ska normalt leverera:

- `artfyndskarta.png` – högupplöst karta för användning i rapporter.
- `artfyndskarta.pdf` – karta i PDF-format.
- `artlista.xlsx` – numrerad artlista.
- `artlista.csv` – motsvarande artlista i textformat.

Kartan ska även visas direkt i chatten när det är möjligt.
Standardsvaret innehåller bara kartbild, de fyra nedladdningslänkarna, antal
observationer, arter och rödlistade arter, Pythonprogrammets totala körtid samt
eventuella varningar. Detaljerade tider, rasterinformation, prestandajämförelser
och tekniska detaljer redovisas endast på uttrycklig begäran. Visuell granskning
utförs alltid, men behöver inte redovisas separat när inga varningar finns.

Artlistan ska innehålla artnummer, svenskt artnamn, vetenskapligt namn, rödlistningsklass och antal observationer.
Rubrikerna är ArtNr, Artnamn, Vetenskapligt namn, Rödlista och Antal.
Artlistan omfattar samma observationer som kartan. Excel har dessutom en fet
summeringsrad med formler för antalet rödlistade arter (inklusive DD, exklusive
LC och S) och totalt antal arter. Numreringen görs före geografiskt urval.
Ny numrering prioriterar CR–EN–VU–NT–DD, därefter LC och S. Befintliga artnummer
bevaras. LC visas som tomt i artlistan; DD ingår i antalet rödlistade arter.
Excel har svagt blå rubrikrad och ArtNr-kolumn, inklusive summeringsraden.
Summeringsformlerna sparas tillsammans med beräknade värden som visas direkt.

## Anpassningar i chatten

Det ska vara möjligt att genom vanliga instruktioner anpassa exempelvis:

- Kartans format, storlek och upplösning.
- Kartutsnitt och marginaler.
- Symbolernas och artnumrens storlek.
- Etiketternas placering.
- Urval av observationer inom eller utanför polygonen.
- Buffertzoner.

Anpassningar ska i första hand göras genom programmets befintliga inställningar.

## Kvalitetssäkring

ChatGPT ska kontrollera att indata har rätt format och koordinatsystem samt att kartan och artlistan överensstämmer.

Den färdiga kartan ska granskas visuellt med särskild uppmärksamhet på etikettkollisioner, läsbarhet, rastertäckning och kartlayout.

Eventuella fel, varningar, bortfall av observationer eller andra begränsningar ska redovisas.
Etikettplaceringen söker även efter ledare utan korsningar och symbolpassager.
Identiska/närliggande fynd får behålla sina geografiska positioner. Kvarstående
kollisioner ger varningar. Dubbla oanvända Excelrubriker accepteras, medan dubbla
använda rubriker ger tydliga fel.

## Projektets källfiler

- `artfyndskarta.py` – det fristående Pythonprogrammet.
- `CHATGPT_INSTRUCTIONS.md` – instruktioner för hur ChatGPT ska använda programmet.
- `README_STANDALONE.md` – teknisk dokumentation, funktionalitet och inställningar.
- `requirements.txt` – nödvändiga Pythonbibliotek.
- `PROJEKTBESKRIVNING.md` – denna övergripande projektbeskrivning.

## Fortsatt utveckling

Projektet ska även användas för att testa och utvärdera programmet med verkliga artobservationer.

Särskilt viktiga områden att utvärdera är:

- Etikettplacering vid många tätt liggande observationer.
- Kartans läsbarhet och grafiska kvalitet.
- Artnumrering och sorteringsordning.
- Hantering av saknade eller avvikande uppgifter.
- Prestanda vid stora datamängder.
- Anpassning till olika rapportformat.

När förbättringsbehov identifieras ska ChatGPT hjälpa till att formulera tydliga utvecklingsinstruktioner till Codex i VS Code.

Den huvudsakliga programutvecklingen ska ske i GitHub-repositoryt. Uppdaterade versioner av programmet och dokumentationen läggs därefter in som källor i ChatGPT-projektet.

ChatGPT ska inte på eget initiativ ändra programkoden eller skapa alternativa program som ersätter det befintliga skriptet.
