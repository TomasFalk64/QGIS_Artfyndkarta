# Fristående artfyndskarta

`artfyndskarta.py` skapar karta och artlista utan QGIS, dialogrutor eller
internetåtkomst. Originalet `QGIS_Artfynd_ på_karta.py` är oförändrat.
Python 3.10 eller senare krävs. Installera biblioteken i förväg:

```bash
python -m pip install -r requirements.txt
python artfyndskarta.py bakgrund.tif observationer.xlsx omrade.geojson --output-dir resultat
```

Polygonen är valfri. Utan polygon används GeoTIFF-filens geografiska utbredning,
utan extra marginal eller röd områdesgräns:

```bash
python artfyndskarta.py bakgrund.tif observationer.xlsx --output-dir resultat
```

GeoPackage stöds också:

```bash
python artfyndskarta.py bakgrund.tif observationer.xlsx omrade.gpkg --polygon-layer inventeringsomrade --sheet Test --dpi 300
```

Utdata i vald katalog (befintliga filer med dessa namn ersätts):

- `artfyndskarta.png`: normalt 300 dpi, proportioner efter området och marginalen.
- `artfyndskarta.pdf`: samma layout, rasterbakgrund och vektorobjekt/text.
- `artlista.xlsx`: en rad per art, sorterad efter ArtNr, samt en summeringsrad med formler.
- `artlista.csv`: samma artrader och rubriker, utan summeringsrad; UTF-8 med BOM och semikolon som avskiljare.

## Användning via import

```python
from artfyndskarta import Settings, create_map

filer = create_map(
    "bakgrund.tif", "observationer.xlsx", "omrade.geojson", "resultat",
    settings=Settings(dpi=300, margin_min_m=25),
)
print(filer["png"])
print(filer.timings["total"])  # sekunder
print(filer.summary)           # antal observationer, arter och rödlistade arter
```

Utan polygon utelämnas `polygon_path` eller sätts till `None`. Ange då
utdatakatalogen som namngivet argument för att inte förväxla den med polygonen:

```python
filer = create_map("bakgrund.tif", "observationer.xlsx", output_dir="resultat")
```

Anrop med polygon fungerar som tidigare. `Settings(inside_only=True)` utan
polygon ger ett tydligt fel, liksom `--inside-only` utan polygon på kommandoraden.

## Tidmätning

Varje lyckad `create_map`-körning skriver en tidrapport till terminalen, även vid
användning via import. Mätningen använder `time.perf_counter()` och ändrar inte
kartinnehåll, layout, numrering eller etikettalgoritm.

| Nyckel i `filer.timings` | Moment |
|---|---|
| imports | Import av Pythonbibliotek |
| excel_numbering | Inläsning av Excel och artnumrering |
| polygon_transform | Inläsning av polygon eller rasterutbredning, utsnitt och koordinattransformation |
| selection | Geografiskt urval |
| background | Bearbetning av bakgrundskartan |
| density_buffers | Täthetsanalys samt skapande och inritning av buffertzoner |
| symbols | Symbolisering av fyndpunkter |
| labels | Etikettplacering och ledarlinjer |
| png | PNG-export |
| pdf | PDF-export |
| species_export | Sammanställning och export av artlista till Excel och CSV |
| other | Övrig layout, validering och administration |
| total | Total körtid |

Tiderna anges i sekunder som flyttal. Polygoninläsning och punkttransformation
sker på sina ursprungliga platser i programflödet, men deras tider summeras i
samma moment. Moment som inte körs, exempelvis avstängda etiketter, har tiden noll.
Matplotlib ritar delar av figuren först vid canvasritning/export: den tiden
belastar det moment som faktiskt utför ritningen. Layout och skalstock/nordpil
inklusive deras canvasritning ingår i `other`; etikettfunktionens canvasritning
ingår i `labels`. Ingen extra ritning görs för mätningens skull.

Biblioteksimport mäts en gång när modulen laddas, från strax efter `import time`
till sista biblioteksimporten. Värdet finns även som `LIBRARY_IMPORT_SECONDS`.
Det räknas in i `imports` och `total` vid första `create_map`-anropet. Efterföljande
anrop i samma process har `imports=0`, så importtiden inte räknas flera gånger.
Totalen är anropets förflutna tid plus eventuell första importtid. Den inkluderar
övrig administration men inte Pythonprocessens uppstart, väntetid mellan import
och anrop, installationer, utskrift av rapporten eller arbete i chatten. Vid fel
avbryts anropet som tidigare; ingen fullständig tidrapport returneras då.

Returvärdet är en `MapResult`, en dict-underklass. Befintlig kod som använder
`filer["png"]`, `.items()` eller `.values()` fungerar som tidigare: dictionaryn
innehåller fortfarande bara de fyra filvägarna. Rapporten finns separat som
`filer.timings` och kan exempelvis serialiseras med `json.dumps(filer.timings)`.
`filer.summary` innehåller `observations`, `species` och `redlisted_species` för
samma geografiska urval som karta och artlista. Inga extra resultatfiler skapas.

Bakgrundens delmoment skrivs indragna i tidrapporten och finns i
`filer.background_timings`:

- `read`: öppning, metadata/upplösningsberäkning samt läsning utan omsampling.
- `resample`: omprojektering/omsampling och den läsning som GDAL utför samtidigt.
- `color`: färger, kontraststräckning, palett och transparens.
- `matplotlib`: skapande av Matplotlibs bildobjekt, inklusive dess interna kopia.

GDAL utför läsning och omsampling tillsammans; deras körtider går därför inte
att separera utan en extra läsning. Sådan tid ligger i `resample`, även vid
nedskalning i samma CRS. Ingen extra läsning görs enbart för att mäta. Delmomenten
ingår redan i `timings['background']` och ska inte adderas till totalen igen.
Senare canvasritning och PNG/PDF-export ligger som tidigare i respektive moment.

`filer.raster_info` redovisar `original_pixels` (hela GeoTIFF-filens bredd/höjd),
`read_window_pixels` (källfönstrets storlek, eller None när GDAL väljer block vid
warp), `processed_pixels` (bildmatrisens bredd/höjd), `native_dpi`, `effective_dpi`
(båda som x/y-par), `reprojected` och `image_dtype`. Pixelmått och dpi skrivs också
till terminalen. Effektiv dpi avser bakgrundsbilden i kartans fysiska layout,
inte PNG-filens export-dpi. Vid noll rasteröverlapp används en transparent pixel.

```python
from artfyndskarta import TIMING_LABELS

print(f"Total körtid: {filer.timings['total']:.2f} s")
moment = [(k, v) for k, v in filer.timings.items() if k != "total"]
for namn, sekunder in sorted(moment, key=lambda par: par[1], reverse=True)[:3]:
    print(f"{TIMING_LABELS[namn]}: {sekunder:.2f} s")
```

## Inställningar

Alla inställningar finns i dataklassen `Settings`. Den kan ändra kartmått,
upplösning, marginal, symboler, etiketter, täthet, kolumnnamn och koordinatsystem.
Från kommandoraden kan samtliga inställningar läsas från JSON:

```json
{
  "width_mm": 297,
  "height_mm": 297,
  "dpi": 300,
  "background_max_dpi": 200,
  "margin_fraction": 0,
  "margin_min_m": 25,
  "point_size_mm": 3.4,
  "dense_point_size_mm": 3.0,
  "label_size_pt": 8,
  "label_offset_mm": 2,
  "label_search_mm": 35,
  "labels": true,
  "density": true,
  "density_radius_m": 10,
  "dense_min": 2,
  "knaerot_buffer_m": 50,
  "inside_only": false
}
```

Spara exempelvis som `installningar.json`, använd `--config installningar.json`.
Uttryckliga kommandoradsflaggor åsidosätter JSON. `--help` visar tillgängliga flaggor.
Sätt `knaerot_buffer_m` till 0 för att stänga av Knärotzoner.

`width_mm` och `height_mm` är maximala fysiska bildmått, normalt 297 × 297 mm.
Bilden skalas proportionellt inom dessa mått; utsnittet utökas aldrig för att
passa ett pappersformat. Äldre inställningar `map_width_mm` och `title` accepteras
för kompatibilitet men används inte längre. Det finns ingen informationspanel,
karttitel, legend eller statistik i kartbilden. Skalstock och nordpil ligger
nere till höger på en diskret halvtransparent bakgrund. Kartan fyller hela filen
utan extra sidmarginaler; PNG och PDF exporteras från samma figur.

## Indata och koordinater

Excel ska innehålla `Ost`, `Nord`, `Artnamn` och `Rödlistade`. Rubrikraden söks
bland de första 30 raderna. Kolumnmatchning ignorerar skiftläge och omgivande
blanksteg. `ArtNr` och `Vetenskapligt namn` är valfria. Bladet `Test` används om
det finns, annars första bladet; välj annat med `--sheet`.

Dubbla rubriker för oanvända kolumner (till exempel två `Substrat`) accepteras.
Dubbla använda rubriker, inklusive valfria `ArtNr` och `Vetenskapligt namn`, ger
ett fel som anger de tvetydiga kolumnerna. Detta gäller även egna fältnamn i Settings.

Rader med ogiltiga/icke ändliga koordinater hoppas över med varning. Tom
rödlistningsklass hanteras internt som LC för kartans färgsättning, men visas
tom i artlistans Rödlista-kolumn. Art utan namn ger fel. Rätta data i källfilen
eller ändra fältnamnen i `Settings` om exporten har andra rubriker.

Observationer antas vara EPSG:3006 (SWEREF 99 TM). Ange annat med
`--observations-crs`, exempelvis EPSG:4326 med longitud i Ost och latitud i Nord.
Polygon och raster transformeras från sina egna CRS. GeoJSON utan CRS följer
formatets standard WGS84; en äldre fil med SWEREF-koordinater behöver uttryckligt
`--polygon-crs EPSG:3006`. Denna inställning **ersätter** polygonens CRS-definition.
Raster utan CRS och ogiltiga polygoner avvisas. Flera polygoner slås samman;
polygonhål bevaras. För GeoPackage med flera lager, välj `--polygon-layer`.

Kartans CRS är normalt EPSG:3006 och måste vara projicerat med meter som enhet.
För andra geografiska områden ska lämpligt lokalt CRS väljas med `--map-crs`.
Kartutsnittet är polygonens begränsningsruta med **25 meter på varje sida**.
Bildens proportioner följer detta utsnitt, med samma skala i x- och y-led.
Marginalen kan ändras med `margin_min_m`; om `margin_fraction` anges används det
största av metermarginalen och andelen av polygonens längsta utsträckning.
Skalstocken visar avstånd i kartprojektionen; nordpilen anger rutnätsnorr.

**Utan polygon** används i stället GeoTIFF-filens begränsningsruta, transformerad
till kartans CRS. Rasterkanterna förtätas med 101 mellanpunkter per kant vid
transformationen, så att utsnittet inte beräknas enbart från hörnen. Ingen
marginal läggs till: `margin_min_m` och `margin_fraction` används endast när
polygon finns. Bildens proportioner följer den transformerade utbredningen.
Ingen röd områdesgräns ritas. Alla observationer inom utsnittet, inklusive dess
gräns, ingår i både karta och artlista; numreringen görs fortfarande före urval.
GeoTIFF utan CRS avvisas även i detta läge. `polygon_crs` och `polygon_layer`
används inte när polygon saknas.

Rasterutbredning avser filens geografiska begränsningsruta, inte ett urval av
pixlar med giltiga värden. Nodata ändrar inte utsnittet. Vid rotation eller
omprojektering kan rektangeln innehålla ytor utanför själva rasterbilden; dessa
hanteras som saknad rastertäckning enligt samma regler som tidigare.

`--inside-only` inkluderar fynd i polygonen och på dess gräns. Fynd i hålens inre
exkluderas. Standard är `inside_only=False`: samtliga fynd inom det visade
kartutsnittet inkluderas, även utanför polygonen och i dess hål.
Artlistan innehåller endast dessa valda fynd och räknar observationsrader, inte
antal individer. Vid tomt urval skapas karta, CSV med rubriker och Excel med
rubriker samt en summeringsrad vars formler ger noll.

Bakgrund stöder gråskala, RGB, RGBA och palett. Nodata/alfakanal maskeras;
icke 8-bitarsbilder kontraststräcks mellan 2:a och 98:e percentilen.
Ingen karttjänst eller extern font behövs.
Saknad rastertäckning visas ljusgrå och ger varning, även vid delvis täckning.
Ingen geografisk yta läggs till för A4-anpassning. Varken polygonen eller dess
25-metersmarginal beskärs för att dölja brister i rastertäckningen. Ljusgrå ytor
är alltså saknade kartdata, inte en utfyllnad med påhittad bakgrund.

### Bakgrundens upplösning och minneshantering

Bakgrundens interna upplösning styrs av källans geografiska pixelstorlek och
kartans fysiska storlek. Effektiv dpi per riktning beräknas som
`kartans utsträckning i meter / kartans storlek i tum / pixelstorlek i meter`.
Samma beräkning används oavsett vald PNG-upplösning:

- Gränsen styrs av `Settings.background_max_dpi`, normalt **200 effektiva dpi**.
- Under gränsen behålls källans upplösning; ingen intern uppskalning görs.
- Över gränsen reduceras bilden till högst cirka angivet dpi per riktning.

Välj exempelvis 300 dpi för bakgrunden med `Settings(background_max_dpi=300)`,
JSON-fältet `"background_max_dpi": 300` eller kommandoradsflaggan
`--background-max-dpi 300`. Parametern måste vara positiv och ändlig.
I chatten räcker en instruktion som ”Använd 300 dpi för bakgrunden”.

PNG exporteras fortfarande i 300 dpi som standard. Dess rasteriserare anpassar
bakgrundsbilden till PNG-pixlarna, men en stor uppskalad arbetsmatris skapas inte
i `_background`. Artpunkter, etiketter, polygon, ledare, skalstock och nordpil
förblir vektorobjekt i PDF; bara bakgrundskartan är en rasterbild.

När CRS redan stämmer läses bara det heltalsfönster som överlappar kartutsnittet,
inklusive nödvändiga kantpixlar. Pixelkanterna får behålla sina riktiga geografiska
koordinater; kartutsnittet ändras inte för att passa pixelgränserna. Ingen warp
används i detta fall. Rotation/skjuvning visas genom en affin bildtransform.
Om nedskalning behövs görs den direkt vid fönsterläsningen. RGB/gråskala använder
bilinjär omsampling, palettbilder närmaste granne och masker närmaste granne.

Vid olika CRS används en begränsad virtuell omprojektering (WarpedVRT) som läser
de källblock som behövs. Pixelstorleken i kartmeter uppskattas lokalt i utsnittets
centrum (närmaste källpixel om centrum ligger utanför rastret). Därför är native_dpi
en lokal uppskattning när projektionsskalan varierar över kartan. Det nya rutnätet
begränsas av denna upplösning och `background_max_dpi`; små avrundningar är nödvändiga.

8-bitars färger och paletter bearbetas i `uint8`; övriga bildmatriser använder
`float32`. Ingen float64-RGBA-matris eller extra trefaldig gråskalekopia skapas.
Alfa, nodata, interna masker och färgpalett bevaras. Den begränsade omsamplingen
kan ge små skillnader i bakgrundens pixlar mot äldre versioner, särskilt vid
låg källupplösning och högkontrastkanter. Geografisk placering och vektorobjekt
ändras inte. Se `RASTER_BENCHMARK.md` för mätmetod, resultat och begränsningar.

## Artlistans format och summeringar

| Kolumn | Innehåll | Justering i Excel |
|---|---|---|
| ArtNr | Samma nummer som på kartan | Vänster |
| Artnamn | Artens namn | Vänster |
| Vetenskapligt namn | Om tillgängligt | Vänster |
| Rödlista | En eller flera klasser; LC visas tomt | Centrerad |
| Antal | Antal valda observationsrader för arten | Centrerad |

Rubrikraden är låst och autofiltret omfattar bara rubrik- och artrader.
Rubrikraden A1:E1 och kolumn A till och med summeringsraden har svagt blå
bakgrund (#DDEBF7).
Kolumnbredderna följer innehållet (högst 100 tecken). Summeringsraden är fetstil:
`Antal arter` i Artnamn, antalet unika rödlistade arter i Rödlista och det totala
antalet arter i Antal. ArtNr och Vetenskapligt namn lämnas tomma.

Formlerna använder `SUMPRODUCT` och `COUNTA`. Rödlistesummeringen räknar RE, CR,
EN, VU, NT och DD, men inte LC, S eller okända klasser. En art med flera av dessa
klasser räknas bara en gång. Matchning sker på hela klasskoder, oberoende av
skiftläge. Summeringarna avser alla exporterade artrader, även när Excel-filtret
döljer vissa rader. CSV innehåller ingen summeringsrad, så den kan läsas som ren artdata.

Programmet sparar både formler och beräknade resultat för summeringarna.
Antalen visas därför direkt även i förhandsvisningar och vid läsning med
`data_only=True`. Excel/LibreOffice räknar om formlerna när data ändras;
arbetsboken begär också fullständig omräkning vid öppning. Om filen senare
skrivs om med enbart openpyxl kan resultatcachen försvinna igen.

## Överensstämmelse med QGIS-originalet

| Regel | Fristående version |
|---|---|
| Ny numrering | CR, EN, VU, NT, DD, LC, S, därefter okända klasser; sedan artnamn med Pythons strängsortering, inte svensk lokalsortering. DD har avsiktligt flyttats före LC och S jämfört med originalet. |
| Flera klasser för samma art | Sista giltiga observationsraden styr rang vid ny numrering, precis som originalets dictionary |
| Befintliga ArtNr | Bevaras om något värde finns; inga nya nummer fylls i automatiskt |
| Ritordning, nederst först | S, LC, DD, NT, VU, EN, CR |
| CR / EN / VU | RGB (220,0,0) / (255,90,0) / (240,220,70) |
| NT / DD / LC / S | RGB (100,170,255) / (160,160,160) / (190,120,220) / (70,170,70) |
| Symboler | Cirklar, diameter 3,4 mm, tät grupp 3,0 mm, svart kontur 0,2 mm med alfa 120/255 |
| Täthet | Radie 10 m, minst 2 fynd inklusive sig själv; 8 segment per kvadrant som QGIS-bufferten |
| Etiketter | ArtNr, 8 punkter; täta fynd förskjuts med ledarlinje 0,2 mm, alfa 180/255 |
| Knärot | Exakt artnamn Knärot, 50 m sammanslagen buffert, 36 segment per kvadrant, originalets blå fyllning |
| Områdesgräns | Röd linje, 0,6 mm |

Numreringen görs på alla giltiga observationsrader **före** geografiskt urval;
luckor i den exporterade artlistans nummer är därför avsiktliga. Inga arter
numreras om bara för att polygonen eller kartmarginalen ändras. Vid olika
rödlistningsklasser/vetenskapliga namn per art redovisas samtliga värden separerade
med semikolon i samma tabellcell, förutom LC som utelämnas; observationspunkterna
behåller sin egen klass. DD räknas som rödlistad. S behåller sin beteckning för
signalart men räknas inte som rödlistad. Befintliga ArtNr bevaras även efter
ändringen av ny numrering. Karta och artlista använder alltid samma nummer.

Medvetna avvikelser och begränsningar:

- Originalet accepterar delvis tomma och motstridiga nummer. Här avvisas sådana
  data med fel, eftersom en entydig tabell med ett nummer per art annars inte kan
  garanteras. Befintliga heltal (även 0/negativa) bevaras, numeriska textvärden accepteras.
- Originalets uppslag kan missa artnamn med omgivande blanksteg. Här trimmas
  artnamn konsekvent. Klassernas skiftläge bevaras för symbolisering; okända eller
  felstavade klasser visas vita med varning i stället för att bli osynliga.
- QGIS PAL-motorn ersätts med deterministisk etikettplacering i bildkoordinater.
  Glesa etiketter centreras om möjligt; även dessa flyttas om de kolliderar.
  Två placeringssvep prioriterar fria etiketter, fria symboler och därefter ledare
  utan symbolpassager eller korsningar. Sökningen utgår från fyndgruppens riktning;
  identiska koordinater får olika sökriktningar. Ledarna klipps vid text- och
  symbolkanter. Symbolernas geografiska koordinater flyttas aldrig och varje
  observation behåller sin egen etikett, även när artnumren är lika.
  Vid extrema kluster kan överlapp återstå. Varningen redovisar etikettkollisioner,
  ledarkollisioner och ledare genom andra symboler separat. Korsningar nära
  nästan identiska punkter kan vara omöjliga att eliminera; exakt sammanfallande
  symbolers gemensamma ursprung räknas inte som en passage genom en annan symbol.
  Förstora kartan, öka sökradien eller minska etikettstorleken. Punktstorlekar är
  fysiska millimeter. Heuristiken garanterar inte en globalt optimal placering.
- Täthetsanalys och Knärotzoner beräknas på kartans valda observationer. Klassernas
  ritordning gäller globalt, även mellan täta och glesa fynd; originalet delar dem
  i två lager, vilket kan påverka överlapp mellan lagren.
- Artlistan levereras separat. Utsnittet följer polygonen, inte originalets
  QGIS-kartfönster. Skyddszoner som sträcker sig utanför utsnittet klipps vid kanten.
  Etiketter undviker skalstockens/nordpilens bakgrund; fyndsymboler ritas ovanpå
  bakgrunden så att fynd i hörnet inte försvinner. Vid mycket smala områden kan
  dekorationerna bli små; öka maximala bildmått för bättre fysisk läsbarhet.
- Programmet laddar inga nätresurser. Installationen av beroenden måste vara klar
  innan användning utan internet. Mycket många etiketter kan ta tid; använd
  `labels=false` för en snabb översikt.

## Tester

```bash
python -m unittest discover -s tests -v
```

Testerna använder standardbibliotekets unittest och syntetiska data i tillfälliga
kataloger. De kontrollerar numrering, konflikter, sortering, polygonhål och gränser,
EPSG-transformationer, täthetsbuffert, proportioner, GeoJSON/GeoPackage, Excel och
PNG/PDF/XLSX/CSV-export. Färger och ritordning jämförs direkt med originalets
AST utan att importera QGIS; numreringsalgoritmen jämförs med den avsiktligt nya
rangordningen. Det är ingen pixeljämförelse med en körd QGIS-layout.
Tester täcker även dubbla rubriker, 25-metersmarginal, identiska/närliggande fynd,
ledarhinder, kollisionsvarningar, saknad rastertäckning, matchning mellan renderade
observationer och artlista, Excel-formler, sparade beräkningsresultat och cellformat.
Polygonfri körning testas via både API och CLI, inklusive rasterutbredning i olika
CRS, gränsfynd, marginalfri layout och fel för polygonurval utan polygon.
Rastertesterna kontrollerar även upplösningsgränser, oberoende av export-dpi,
fönsterläsning, rotation, pixelregistrering, omsampling, alfa, palett, interna
masker och flyttals-nodata. `tests/benchmark_background.py` jämför två versioner
i separata processer med samma syntetiska data, tidmätning, operativsystemets
minnestopp, PNG-bildskillnader samt oförändrade vektorobjekt och artlistor.
Excel-formlernas struktur testas; testsystemet innehåller ingen Excel-beräkningsmotor.
