# Rasteroptimering: jämförelse före/efter

Historisk jämförelse med bakgrundsgränsen 300 dpi. Nuvarande standard är
`background_max_dpi=200`. Benchmarkverktyget anger uttryckligen 300 för att
behålla jämförbarheten; tabellerna nedan är inte mätningar med den nya standarden.

Mätning 2026-12-17 i Windows 11, Python 3.13.2, rasterio 1.5.2,
NumPy 2.4.2, matplotlib 3.10.8 och geopandas 1.1.3.

## Metod

`tests/benchmark_background.py` skapar fyra syntetiska RGB-GeoTIFF med färgfält,
vägar och en sjö. Samma raster, polygon, observationer och inställningar används
före och efter ändringen. Kartan är 203,2 × 203,2 mm, PNG-exporten 300 dpi
(2400 × 2400 pixlar), marginalen noll. Kartan innehåller fem observationer,
inklusive täta/sammanfallande fynd, polygon, etiketter, skalstock och nordpil.

Varje version körs tre gånger per fall i nya Pythonprocesser. Ordningen mellan
versionerna växlas. Tiderna nedan är medianer. Total tid avser `create_map`, utan
processuppstart och biblioteksimport. Minneskolumnen är den **högsta uppmätta
processminnestoppen bland de tre körningarna**, inte bara Python-allokeringar.
Windows `GetProcessMemoryInfo.PeakWorkingSetSize` används och omfattar också
importerade bibliotek, GDAL, Matplotlib, bildrendering och export. Ingen
diskcachetömning görs; resultaten är en lokal jämförelse, inte ett universellt löfte.

Referensversionens SHA-256:
`3d779d8a30259d75d81fd3c78abbffdbe71e66f4760fc3cbf1e70c79e19ae50a`.
Referensen sparades före optimeringen; det ursprungliga QGIS-skriptet ändrades inte.

## Resultat

Alla raster bearbetades tidigare till 2400 × 2400 pixlar i float64-RGBA.
Den nya versionen använde uint8-RGBA i samtliga mätfall.

| Fall | Källpixlar → nya bearbetade pixlar | Effektiv dpi efter | Bakgrund, före → efter (s) | Hela körningen, före → efter (s) | Max processminne, före → efter (MiB) |
|---|---|---|---|---|---|
| Låg upplösning, samma CRS | 800² → 800² | 100 | 1,671 → 0,122 | 7,834 → 4,176 | 817,5 → 337,6 |
| Ursprunglig upplösning, samma CRS | 2000² → 2000² | 250 | 1,227 → 0,236 | 6,629 → 4,019 | 817,5 → 350,3 |
| Hög upplösning, samma CRS | 4800² → 2400² | 300 | 2,123 → 0,987 | 7,714 → 4,650 | 870,0 → 321,7 |
| WGS84 → SWEREF 99 TM | 2000² → 1999² | 249,875 | 1,248 → 0,626 | 6,646 → 4,482 | 817,1 → 280,5 |

Bakgrundsmomentet blev cirka 50–93 % snabbare och processens maximala minne
minskade cirka 57–66 %. Hela kartframställningen blev cirka 33–47 % snabbare.
Andra indata, komprimeringar, GDAL-overviews, lagringsmedia och antal etiketter
kan ge andra resultat.

## Visuell kvalitet och geografisk överensstämmelse

Jämförelsen kontrollerar att vektorgeometrier, punktpositioner, etikettpositioner,
ledarlinjer och kartutsnitt är identiska före/efter. CSV är byte-identisk och
Excel har identiskt innehåll, formler och format bortsett från tidsmetadata.
PNG har samma storlek och PDF behåller text-/vektorobjekten; bakgrunden är raster.

| Fall | Medelabsolut RGB-skillnad (0–255) | PSNR (dB) |
|---|---|---|
| 100 dpi | 0,237 | 39,14 |
| 250 dpi | 0,099 | 43,27 |
| 600 → 300 dpi | 0,001 | 81,06 |
| Omprojektering | 0,111 | 43,30 |

Måtten jämför hela PNG-bilden och är inte i sig ett bevis för läsbarhet.
Före/efter-bilderna vid 250 dpi granskades också visuellt: samma innehåll och
geografiska placering, med små skillnader vid rasterkanter från omsamplingen.
Ingen märkbar kvalitetsförsämring sågs i denna granskning. Källupplösningen är
oförändrad i 100/250-dpi-fallen; färre uppskalningssteg kan ge skarpare/pixligare
kanter vid kraftig inzoomning. Verkliga bakgrundskartor med fin text eller andra
bildtyper har inte visuellt verifierats här eftersom sådana indata saknas i repositoryt.

Enhetstester kontrollerar dessutom pixelregistrering vid delpixelutsnitt,
rotation, nedskalning och omprojektering mot kända koordinater. RGB, RGBA,
palett, interna masker, uint16/float32, NaN/nodata och ofullständig rastertäckning
testas separat. Ingen förändring görs av kartutsnitt, skala, symbolisering,
etikettalgoritm, artnumrering eller artlistans urval.

## Upprepa mätningen

Spara en kopia av versionen som ska användas som referens och kör:

```bash
python tests/benchmark_background.py --before /sokvag/artfyndskarta_fore.py --output /sokvag/benchmark --repeats 3
```

Utdata innehåller indata, PNG/PDF/Excel/CSV per körning, profiler, snapshots av
vektorobjekt och `benchmark.json` med samtliga mätningar. På Linux/macOS används
`resource.getrusage` för processens minnestopp; jämför alltid versioner på samma
plattform. Verktyget kräver inga paket utöver programmets befintliga beroenden.
