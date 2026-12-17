import ast
import csv
import tempfile
import unittest
import warnings
import re
import json
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import geopandas as gpd
import numpy as np
import rasterio
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.transforms import Bbox
from PIL import Image
from openpyxl import Workbook, load_workbook
from rasterio.transform import from_bounds
from shapely.geometry import Point, Polygon, box

import artfyndskarta as a


def record(name="Art", status="LC", number=None, x=0, y=0):
    return {"Artnamn": name, "Rödlistningsklass": status, "ArtNr": number,
            "Vetenskapligt namn": "", "x": x, "y": y}


class RulesTest(unittest.TestCase):
    def test_timing_accumulates_and_accounts_for_total(self):
        timer = a._Timings()
        with patch.object(a.time, 'perf_counter', side_effect=[10, 12, 13, 16, 20]):
            with timer.measure('polygon_transform'):
                pass
            with timer.measure('polygon_transform'):
                pass
            timer.finish(started=5, import_seconds=2)
        self.assertEqual(timer.seconds['polygon_transform'], 5)
        self.assertEqual(timer.seconds['other'], 10)
        self.assertEqual(timer.seconds['total'], 17)
        self.assertEqual(sum(v for k, v in timer.seconds.items() if k != 'total'), 17)

    def test_constants_against_original_source(self):
        # Läs AST; importera aldrig originalet (kräver QGIS och har sidoeffekter).
        path = next(Path(__file__).resolve().parents[1].glob("QGIS*.py"))
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        assignments = {n.targets[0].id: n.value for n in ast.walk(tree)
                       if isinstance(n, ast.Assign) and isinstance(n.targets[0], ast.Name)
                       and n.targets[0].id in {"rank_map", "color_map", "levels", "code_order"}}
        # Avsiktlig ny rangordning; originalfilen ska fortfarande ha sin gamla regel.
        self.assertEqual(ast.literal_eval(assignments["rank_map"])["DD"], 7)
        self.assertEqual(list(sorted(a.RANK, key=a.RANK.get)), ['CR', 'EN', 'VU', 'NT', 'DD', 'LC', 'S'])
        self.assertEqual(a.DRAW_ORDER, ast.literal_eval(assignments["code_order"]))
        colors = assignments["color_map"]
        expected = {ast.literal_eval(k): tuple(ast.literal_eval(arg) for arg in v.args)
                    for k, v in zip(colors.keys, colors.values)}
        self.assertEqual(a.COLORS, expected)
        levels = ast.literal_eval(assignments["levels"])
        self.assertEqual(a.DRAW_ORDER, sorted(levels, key=levels.get))

    def test_numbering_unicode_and_last_status(self):
        records = [record("Ört", "NT"), record("Zebra", "NT"), record("Akut", "CR"),
                   record("Data", "DD"), record("Signal", "S"), record("Vanlig", "LC"),
                   record("Okänd", "XX"), record("Akut", "EN")]
        result = a.assign_species_numbers(records)
        self.assertEqual({r["Artnamn"]: r["ArtNr"] for r in result},
                         {"Akut": 1, "Zebra": 2, "Ört": 3, "Data": 4,
                          "Vanlig": 5, "Signal": 6, "Okänd": 7})
        self.assertIsNone(records[0]["ArtNr"])
        self.assertEqual(a.assign_species_numbers(list(reversed(records)))[:2][0]["Artnamn"], "Akut")

    def test_existing_numbers(self):
        result = a.assign_species_numbers([record("B", number="19"), record("A", number=3),
                                           record("B", number=19.0)])
        self.assertEqual([r["ArtNr"] for r in result], [3, 19, 19])
        self.assertEqual(a.assign_species_numbers([record(number=9007199254740993)])[0]["ArtNr"],
                         9007199254740993)
        for records in ([record(number=1), record("B")],
                        [record(number=1), record(number=2)],
                        [record(number=1), record("B", number=1)],
                        [record(number=1.5)]):
            with self.assertRaises(ValueError):
                a.assign_species_numbers(records)

    def test_numbering_against_original_algorithm(self):
        path = next(Path(__file__).resolve().parents[1].glob("QGIS*.py"))
        tree = ast.parse(path.read_text(encoding="utf-8-sig"))
        function = next(n for n in tree.body if isinstance(n, ast.FunctionDef)
                        and n.name == "clean_and_create_points")
        branch = next(n for n in function.body if isinstance(n, ast.If)
                      and isinstance(n.test, ast.Call)
                      and getattr(n.test.func, "id", "") == "layer_has_field_with_values")
        # Kör endast originalets fristående insamling/sortering, före QGIS-lagerbygget.
        end = next(i for i, n in enumerate(branch.orelse) if isinstance(n, ast.Assign)
                   and getattr(n.targets[0], "id", "") == "species_sorted")
        snippet = ast.Module(body=branch.orelse[:end+1], type_ignores=[])
        # Behåll originalalgoritmen men ersätt dess rang med den nya beslutade ordningen.
        snippet.body[0].value = ast.parse(repr(a.RANK), mode='eval').body
        ast.fix_missing_locations(snippet)
        data = [record("Ört", "NT"), record("Zebra", "NT"), record("Akut", "CR"),
                record("Data", "DD"), record("Signal", "S"), record("Vanlig", "LC"),
                record("Okänd", "XX"), record("Akut", "EN")]
        for records in (data, list(reversed(data))):
            scope = {"points_raw": SimpleNamespace(getFeatures=lambda: iter(records)),
                     "SPECIES_FIELD": "Artnamn", "REDLIST_FIELD": "Rödlistningsklass"}
            exec(compile(snippet, str(path), "exec"), scope)
            expected = {name: i for i, (name, _) in enumerate(scope["species_sorted"], 1)}
            actual = {r["Artnamn"]: r["ArtNr"] for r in a.assign_species_numbers(records)}
            self.assertEqual(actual, expected)

    def test_polygon_boundary_hole_and_viewport(self):
        poly = Polygon([(0, 0), (10, 0), (10, 10), (0, 10)],
                       holes=[[(4, 4), (6, 4), (6, 6), (4, 6)]])
        records = [record(str(i), x=x, y=y) for i, (x, y) in
                   enumerate([(0, 5), (2, 2), (5, 5), (12, 12)])]
        self.assertEqual([r["Artnamn"] for r in a.select_observations(records, poly, True)], ["0", "1"])
        self.assertEqual(len(a.select_observations(records, poly, False, (-1, -1, 11, 11))), 3)

    def test_crs_known_central_meridian_and_roundtrip(self):
        result = a.transform_observations([record(x=15, y=0)], "EPSG:4326", "EPSG:3006")
        self.assertAlmostEqual(result[0]["x"], 500000, places=5)
        self.assertAlmostEqual(result[0]["y"], 0, places=5)
        start = [record(x=18.0686, y=59.3293)]
        metric = a.transform_observations(start, 4326, 3006)
        end = a.transform_observations(metric, 3006, 4326)
        self.assertAlmostEqual(end[0]["x"], start[0]["x"], places=7)
        self.assertAlmostEqual(end[0]["y"], start[0]["y"], places=7)
        with self.assertRaises(ValueError):
            a.Settings(map_crs="EPSG:4326").validate()

    def test_density_matches_qgis_polygon_buffer(self):
        angle = np.pi/32
        records = [record(), record(x=10), record(x=9.99*np.cos(angle), y=9.99*np.sin(angle)),
                   record(x=50)]
        counts = a.density_counts(records)
        self.assertEqual(counts[0], 2)  # tredje punkten inom cirkeln men utanför 32-hörningen
        self.assertEqual(counts[-1], 1)
        self.assertEqual(list(a.density_counts([record(), record()])), [2, 2])

    def test_geographic_proportions_and_margins(self):
        settings = a.Settings()
        for poly in (box(0, 0, 10, 1000), box(0, 0, 1000, 10)):
            x0, y0, x1, y1 = a.map_bounds(poly, settings)
            self.assertEqual((x0, y0, x1, y1),
                             (poly.bounds[0]-25, poly.bounds[1]-25, poly.bounds[2]+25, poly.bounds[3]+25))
            w, h = a.figure_size_mm((x0, y0, x1, y1), settings)
            self.assertAlmostEqual(w/h, (x1-x0)/(y1-y0))
            self.assertAlmostEqual(max(w, h), 297)
            self.assertTrue(box(x0, y0, x1, y1).contains(poly))

    def test_coincident_and_nearby_labels(self):
        for delta in (0, .1):
            centers = np.array([[200+i*delta, 200] for i in range(8)])
            original = centers.copy()
            kwargs = dict(centers=centers, radii=np.full(8, 6), halves=np.full((8, 2), 5),
                          dense=np.ones(8, dtype=bool), viewport=Bbox.from_extents(0, 0, 400, 400),
                          offsets=np.arange(20, 100, 12))
            positions, lines, diagnostics = a.place_labels(**kwargs)
            self.assertEqual(diagnostics, dict(label_collisions=0, line_crossings=0, line_symbol_hits=0))
            self.assertEqual(len({tuple(p) for p in positions.values()}), 8)
            np.testing.assert_array_equal(centers, original)
            again = a.place_labels(**kwargs)[0]
            for i in positions:
                np.testing.assert_array_equal(positions[i], again[i])
            self.assertTrue(all(line is not None for line in lines.values()))

    def test_leader_avoids_obstructing_symbol(self):
        centers = np.array([[100., 100.], [120., 100.], [100., 120.]])
        _, _, diagnostics = a.place_labels(centers, np.full(3, 5), np.full((3, 2), 5),
                                           np.ones(3, dtype=bool), Bbox.from_extents(0, 0, 300, 300),
                                           np.arange(25, 100, 10))
        self.assertEqual(diagnostics['line_symbol_hits'], 0)
        self.assertEqual(diagnostics['line_crossings'], 0)

    def test_unavoidable_collisions_warn(self):
        fig = Figure(figsize=(.3, .3), dpi=72)
        FigureCanvasAgg(fig)
        ax = fig.add_axes([0, 0, 1, 1])
        records = [record(str(i), number=i, x=.5, y=.5) for i in range(5)]
        with self.assertWarnsRegex(UserWarning, 'Kvarstående etikettkollisioner'):
            diagnostic = a._labels(fig, ax, records, np.ones(5, dtype=bool),
                                    a.Settings(label_search_mm=2, label_offset_mm=0))
        self.assertGreater(diagnostic['label_collisions'], 0)
        fig.clear()


class FilesTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.excel = self.root / "observations.xlsx"
        wb = Workbook()
        ws = wb.active
        ws.title = "Test"
        ws.append(["Artportalen testexport"])
        ws.append(["Ost", "Nord", "Artnamn", "Rödlistade", " artnr ", "Vetenskapligt namn"])
        ws.append([500050, 6600050, "Knärot", "VU", None, "Goodyera repens"])
        ws.append([500051, 6600051, "Knärot", "VU", None, "Goodyera repens"])
        ws.append([500080, 6600080, "Ört", None])
        ws.append([501000, 6601000, "Utanför", "CR"])
        ws.append(["fel", 6600050, "Fel", "CR"])
        wb.save(self.excel)
        wb.close()
        self.poly = box(500000, 6600000, 500100, 6600100)
        self.geojson = self.root / "area.geojson"
        gpd.GeoDataFrame(geometry=[self.poly], crs=3006).to_crs(4326).to_file(self.geojson, driver="GeoJSON")
        self.raster = self.root / "background.tif"
        # Raster i annat CRS än kartan, med RGB och nodata.
        bounds = gpd.GeoSeries([self.poly.buffer(100)], crs=3006).to_crs(4326).total_bounds
        with rasterio.open(self.raster, "w", driver="GTiff", width=100, height=100,
                           count=3, dtype="uint8", crs="EPSG:4326",
                           transform=from_bounds(*bounds, 100, 100), nodata=0) as dst:
            dst.write(np.full((3, 100, 100), 210, dtype="uint8"))

    def tearDown(self):
        self.temp.cleanup()

    def test_without_polygon_exact_raster_extent_and_matching_selection(self):
        raster = self.root/'metric.tif'
        extent = (500000, 6600000, 500200, 6600100)
        with rasterio.open(raster, 'w', driver='GTiff', width=40, height=20, count=1,
                           dtype='uint8', crs=3006,
                           transform=from_bounds(*extent, 40, 20)) as dst:
            dst.write(np.full((1, 20, 40), 200, dtype='uint8'))
        wb = load_workbook(self.excel)
        wb.active.append([500200, 6600050, 'Gränsfynd', 'DD'])
        wb.active.append([500201, 6600050, 'Utanför raster', 'CR'])
        wb.save(self.excel)
        wb.close()
        edgecolors = []
        savefig = Figure.savefig

        def capture(fig, *args, **kwargs):
            edgecolors.extend(color for collection in fig.axes[0].collections
                              for color in collection.get_edgecolor())
            return savefig(fig, *args, **kwargs)

        settings = a.Settings(dpi=40, margin_min_m=999, margin_fraction=1)
        with patch.object(a, 'render_map', wraps=a.render_map) as render, \
                patch.object(Figure, 'savefig', capture), warnings.catch_warnings():
            warnings.simplefilter('ignore')
            result = a.create_map(raster, self.excel, output_dir=self.root/'no_polygon', settings=settings)
        self.assertIsNone(render.call_args.args[1])
        self.assertEqual(render.call_args.args[3], extent)
        records = render.call_args.args[2]
        names = {r['Artnamn'] for r in records}
        self.assertIn('Gränsfynd', names)
        self.assertNotIn('Utanför raster', names)
        self.assertNotIn('Utanför', names)
        self.assertFalse(any(np.allclose(color[:3], (1, 0, 0)) for color in edgecolors))
        with result['csv'].open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream, delimiter=';'))
        self.assertEqual({r['Artnamn'] for r in rows}, names)
        self.assertEqual({int(r['ArtNr']) for r in rows}, {r['ArtNr'] for r in records})
        self.assertEqual(sum(int(r['Antal']) for r in rows), len(records))
        self.assertEqual(result.summary['observations'], len(records))
        with Image.open(result['png']) as image:
            self.assertAlmostEqual(image.width/image.height, 2, places=2)
        self.assertTrue(result['pdf'].read_bytes().startswith(b'%PDF-'))
        wb = load_workbook(result['xlsx'], read_only=True)
        values = list(wb.active.values)
        wb.close()
        self.assertEqual({row[1] for row in values[1:-1]}, names)
        self.assertGreater(result.timings['polygon_transform'], 0)

    def test_raster_extent_transformation_and_missing_crs(self):
        bounds = a.raster_map_bounds(self.raster, a.Settings())
        # Oberoende tät sampling av hela rasterkanten, inte bara fyra hörn.
        with rasterio.open(self.raster) as src:
            left, bottom, right, top = src.bounds
        t = np.linspace(0, 1, 1001)
        x = np.concatenate([left+(right-left)*t, left+(right-left)*t,
                            np.full_like(t, left), np.full_like(t, right)])
        y = np.concatenate([np.full_like(t, bottom), np.full_like(t, top),
                            bottom+(top-bottom)*t, bottom+(top-bottom)*t])
        tx, ty = a.Transformer.from_crs(4326, 3006, always_xy=True).transform(x, y)
        np.testing.assert_allclose(bounds, (min(tx), min(ty), max(tx), max(ty)), atol=.01, rtol=0)
        missing = self.root/'no_crs.tif'
        with rasterio.open(missing, 'w', driver='GTiff', width=10, height=10, count=1,
                           dtype='uint8', transform=from_bounds(0, 0, 10, 10, 10, 10)) as dst:
            dst.write(np.ones((1, 10, 10), dtype='uint8'))
        with self.assertRaisesRegex(ValueError, 'saknar koordinatsystem'):
            a.create_map(missing, self.excel, output_dir=self.root/'bad')

    def test_without_polygon_cli_and_inside_only_error(self):
        output = StringIO()
        with redirect_stdout(output), warnings.catch_warnings():
            warnings.simplefilter('ignore')
            a.main([str(self.raster), str(self.excel), '--dpi', '30',
                    '--output-dir', str(self.root/'cli_no_polygon')])
        self.assertTrue((self.root/'cli_no_polygon'/'artfyndskarta.png').exists())
        self.assertIn('Total körtid', output.getvalue())
        with self.assertRaisesRegex(ValueError, 'inside_only=True kräver en områdespolygon'):
            a.create_map(self.raster, self.excel, settings=a.Settings(inside_only=True))
        error = StringIO()
        with patch('sys.stderr', error), self.assertRaises(SystemExit) as caught:
            a.main([str(self.raster), str(self.excel), '--inside-only'])
        self.assertEqual(caught.exception.code, 2)
        self.assertIn('kräver en områdespolygon', error.getvalue())

    def test_background_dpi_cli_and_config_override(self):
        config = self.root/'settings.json'
        config.write_text(json.dumps({'background_max_dpi': 300}), encoding='utf-8')
        arguments = [str(self.raster), str(self.excel), '--config', str(config)]
        with patch.object(a, 'create_map', return_value={}) as create:
            a.main(arguments)
            settings = create.call_args.kwargs['settings']
            self.assertEqual(settings.background_max_dpi, 300)
            self.assertEqual(settings.dpi, 300)
            a.main(arguments+['--background-max-dpi', '150'])
            settings = create.call_args.kwargs['settings']
            self.assertEqual(settings.background_max_dpi, 150)
            self.assertEqual(settings.dpi, 300)

    def test_excel_metadata_invalid_rows_and_default_lc(self):
        with self.assertWarnsRegex(UserWarning, "1 rader"):
            records = a.read_observations(self.excel, a.Settings())
        self.assertEqual(len(records), 4)
        self.assertEqual(records[2]["Rödlistningsklass"], "LC")

    def test_geopackage_layer_and_geojson_transform(self):
        gpkg = self.root / "area.gpkg"
        gpd.GeoDataFrame(geometry=[self.poly], crs=3006).to_file(gpkg, layer="area", driver="GPKG")
        for path, settings in [(gpkg, a.Settings(polygon_layer="area")), (self.geojson, a.Settings())]:
            actual = a.read_polygon(path, settings)
            self.assertLess(actual.hausdorff_distance(self.poly), .001)

    def test_end_to_end_and_consistent_tables(self):
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            paths = a.create_map(self.raster, self.excel, self.geojson, self.root / "out",
                                 settings=a.Settings(dpi=72, inside_only=True))
        self.assertEqual(paths["png"].read_bytes()[:8], b"\x89PNG\r\n\x1a\n")
        self.assertTrue(paths["pdf"].read_bytes().startswith(b"%PDF-"))
        wb = load_workbook(paths["xlsx"], read_only=True)
        rows = list(wb.active.values)
        wb.close()
        self.assertEqual(rows[1], (2, "Knärot", "Goodyera repens", "VU", 2))
        self.assertEqual(rows[2][0], 3)  # nummer 1 ligger utanför polygonen
        self.assertIsNone(rows[2][3])  # LC visas som tomt även i Excel
        with paths["csv"].open(encoding="utf-8-sig", newline="") as stream:
            csv_rows = list(csv.reader(stream, delimiter=";"))
        self.assertEqual(csv_rows, [[str(v) if v is not None else "" for v in row] for row in rows[:-1]])
        self.assertEqual(rows[0], ('ArtNr', 'Artnamn', 'Vetenskapligt namn', 'Rödlista', 'Antal'))
        # PNG/PDF har samma geografiska proportioner och inga sidopaneler.
        with Image.open(paths['png']) as image:
            self.assertEqual(image.width, image.height)
        media = re.search(rb'/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)', paths['pdf'].read_bytes())
        self.assertIsNotNone(media)
        self.assertAlmostEqual(float(media[1]), float(media[2]), places=3)

    def test_empty_selection_and_cli(self):
        remote = self.root / "remote.gpkg"
        gpd.GeoDataFrame(geometry=[box(600000, 6700000, 600100, 6700100)], crs=3006).to_file(remote)
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", UserWarning)
            a.main([str(self.raster), str(self.excel), str(remote), "--inside-only",
                    "--dpi", "40", "--output-dir", str(self.root / "empty")])
        wb = load_workbook(self.root / "empty" / "artlista.xlsx", read_only=True)
        rows = list(wb.active.values)
        wb.close()
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[-1], (None, 'Antal arter', None, '=0', '=0'))
        wb = load_workbook(self.root / "empty" / "artlista.xlsx", data_only=True)
        self.assertEqual((wb.active['D2'].value, wb.active['E2'].value), (0, 0))
        wb.close()

    def test_duplicate_unused_headers_allowed_used_headers_rejected(self):
        wb = load_workbook(self.excel)
        ws = wb.active
        ws.cell(2, 7, 'Substrat')
        ws.cell(2, 8, 'Substrat')
        wb.save(self.excel)
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            self.assertEqual(len(a.read_observations(self.excel, a.Settings())), 4)
        for header in (' ost ', 'ARTNR', 'Vetenskapligt namn', 'Rödlistade'):
            ws.cell(2, 8, header)
            wb.save(self.excel)
            with self.assertRaisesRegex(ValueError, 'Dubbla använda kolumnrubriker'):
                a.read_observations(self.excel, a.Settings())
        wb.close()

    def test_excel_summary_format_and_formulas(self):
        data = [record('Art'+str(i), status=status, number=i) for i, status in
                enumerate(['CR', 'EN', 'VU', 'NT', 'DD', 'LC', 'S', 'RE', 'XX'], 1)]
        data += [record('Art1', status='DD', number=1)]
        path = self.root / 'summary.xlsx'
        a.write_species_excel(a.species_table(data), path)
        wb = load_workbook(path)
        ws = wb.active
        self.assertEqual(ws.auto_filter.ref, 'A1:E10')
        self.assertEqual(ws.freeze_panes, 'A2')
        self.assertEqual(ws['B11'].value, 'Antal arter')
        self.assertEqual(ws['E11'].value, '=COUNTA(B2:B10)')
        formula = ws['D11'].value
        self.assertEqual(re.findall(r'SEARCH\(";([A-Z]+);"', formula), ['RE', 'CR', 'EN', 'VU', 'NT', 'DD'])
        self.assertEqual(formula.count('D2:D10'), 6)
        self.assertTrue(formula.startswith('=SUMPRODUCT(--(('))
        self.assertTrue(formula.endswith(')>0))'))  # räknar varje artrads union, inte klasserna var för sig
        self.assertIsNone(ws['A11'].value)
        self.assertIsNone(ws['C11'].value)
        for row in ws:
            for cell in row:
                self.assertEqual(cell.alignment.horizontal, 'left' if cell.column <= 3 else 'center')
                if cell.row == 11:
                    self.assertTrue(cell.font.bold)
                if cell.row == 1 or cell.column == 1:
                    self.assertEqual(cell.fill.fgColor.rgb, '00DDEBF7')
                    self.assertEqual(cell.fill.patternType, 'solid')
                else:
                    self.assertIsNone(cell.fill.patternType)
        self.assertGreaterEqual(ws.column_dimensions['C'].width, len('Vetenskapligt namn')+2)
        self.assertTrue(wb.calculation.fullCalcOnLoad)
        wb.close()
        wb = load_workbook(path, data_only=True)
        self.assertEqual(wb.active['D11'].value, 6)  # CR, EN, VU, NT, DD, RE; Art1 räknas bara en gång
        self.assertEqual(wb.active['E11'].value, 9)
        self.assertIsNone(wb.active['D7'].value)  # Art6 har LC
        wb.close()

    def test_dd_numbering_before_non_redlisted_and_blank_export(self):
        records = [record(name=code, status=code) for code in ['LC', 'S', 'DD', 'NT', 'VU', 'EN', 'CR']]
        numbered = a.assign_species_numbers(records)
        self.assertEqual([r['Artnamn'] for r in numbered], ['CR', 'EN', 'VU', 'NT', 'DD', 'LC', 'S'])
        self.assertEqual([r['ArtNr'] for r in numbered], list(range(1, 8)))
        table = a.species_table(numbered)
        self.assertEqual(table[4]['Rödlista'], 'DD')
        self.assertEqual(table[5]['Rödlista'], '')
        path = self.root/'dd.xlsx'
        a.write_species_excel(table, path)
        wb = load_workbook(path, data_only=True)
        self.assertEqual((wb.active['D9'].value, wb.active['E9'].value), (5, 7))
        wb.close()

    def test_default_viewport_selection_matches_rendered_records(self):
        wb = load_workbook(self.excel)
        wb.active.append([500120, 6600050, 'Marginalfynd', 'DD'])
        wb.save(self.excel)
        wb.close()
        with patch.object(a, 'render_map', wraps=a.render_map) as render, warnings.catch_warnings():
            warnings.simplefilter('ignore')
            paths = a.create_map(self.raster, self.excel, self.geojson, self.root/'selection',
                                 settings=a.Settings(dpi=40))
        records = render.call_args.args[2]
        self.assertIn('Marginalfynd', [r['Artnamn'] for r in records])
        self.assertNotIn('Utanför', [r['Artnamn'] for r in records])
        with paths['csv'].open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream, delimiter=';'))
        self.assertEqual({int(r['ArtNr']) for r in rows}, {r['ArtNr'] for r in records})
        self.assertEqual(sum(int(r['Antal']) for r in rows), len(records))
        self.assertEqual(paths.summary['observations'], len(records))
        self.assertEqual(paths.summary['species'], len(rows))
        self.assertEqual(paths.summary['redlisted_species'], 2)
        self.assertEqual(set(paths.timings), set(a.TIMING_LABELS))
        self.assertTrue(all(v >= 0 and np.isfinite(v) for v in paths.timings.values()))
        for key in ('excel_numbering', 'polygon_transform', 'selection', 'background',
                    'density_buffers', 'symbols', 'labels', 'png', 'pdf', 'species_export'):
            self.assertGreater(paths.timings[key], 0)
        self.assertAlmostEqual(paths.timings['total'], sum(v for k, v in paths.timings.items() if k != 'total'))
        json.dumps(paths.timings)  # användbart direkt i ChatGPTs Pythonmiljö
        self.assertEqual(set(paths.background_timings), set(a.BACKGROUND_TIMING_LABELS))
        self.assertLessEqual(sum(paths.background_timings.values()), paths.timings['background'])
        self.assertEqual(paths.raster_info['original_pixels'], [100, 100])
        self.assertEqual(paths.raster_info['image_dtype'], 'uint8')
        json.dumps(paths.raster_info)

    def test_import_time_counted_once_and_disabled_labels_zero(self):
        reports = []
        with patch.object(a, '_IMPORT_PENDING', True), warnings.catch_warnings():
            warnings.simplefilter('ignore')
            for i in range(2):
                output = StringIO()
                with redirect_stdout(output):
                    result = a.create_map(self.raster, self.excel, self.geojson, self.root/f'timed{i}',
                                          settings=a.Settings(dpi=30, labels=False))
                self.assertEqual(set(result), {'png', 'pdf', 'xlsx', 'csv'})
                self.assertTrue(all(isinstance(path, Path) for path in result.values()))
                self.assertIn('Total körtid', output.getvalue())
                self.assertEqual(result.timings['labels'], 0)
                reports.append(result.timings)
        self.assertEqual(reports[0]['imports'], a.LIBRARY_IMPORT_SECONDS)
        self.assertGreater(reports[0]['imports'], 0)
        self.assertEqual(reports[1]['imports'], 0)

    def test_partial_raster_keeps_polygon_and_neutral_background(self):
        small = self.root/'small.tif'
        with rasterio.open(small, 'w', driver='GTiff', width=10, height=10, count=1,
                           dtype='uint8', crs=3006,
                           transform=from_bounds(500040, 6600040, 500060, 6600060, 10, 10)) as dst:
            dst.write(np.full((1, 10, 10), 150, dtype='uint8'))
        bounds = a.map_bounds(self.poly, a.Settings())
        png, pdf = self.root/'partial.png', self.root/'partial.pdf'
        with self.assertWarnsRegex(UserWarning, 'täcker inte hela kartutsnittet'):
            a.render_map(small, self.poly, [], bounds, a.Settings(dpi=40), png, pdf)
        self.assertTrue(box(*bounds).contains(self.poly))
        with Image.open(png) as image:
            self.assertEqual(image.getpixel((0, 0))[:3], (230, 230, 230))

    def test_portrait_exports_share_layout_and_content(self):
        poly = box(500000, 6600000, 500050, 6600200)
        bounds = a.map_bounds(poly, a.Settings())
        records = [record('A', number=1, x=500025, y=6600100)]
        snapshots = []
        savefig = Figure.savefig

        def capture(fig, *args, **kwargs):
            ax = fig.axes[0]
            snapshots.append((len(fig.axes), ax.get_xlim(), ax.get_ylim(),
                              [(t.get_text(), tuple(t.get_position())) for t in ax.texts],
                              [tuple(c.get_offsets().ravel()) for c in ax.collections]))
            return savefig(fig, *args, **kwargs)

        png, pdf = self.root/'portrait.png', self.root/'portrait.pdf'
        with patch.object(Figure, 'savefig', capture), warnings.catch_warnings():
            warnings.simplefilter('ignore')
            a.render_map(self.raster, poly, records, bounds, a.Settings(dpi=72), png, pdf)
        self.assertEqual(snapshots[0], snapshots[1])
        self.assertEqual(snapshots[0][0], 1)
        texts = [text for text, _ in snapshots[0][3]]
        self.assertIn('N', texts)
        self.assertIn('1', texts)
        self.assertNotIn('Artfynd', texts)
        with Image.open(png) as image:
            self.assertAlmostEqual(image.width/image.height, 100/250, places=2)
        media = re.search(rb'/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)', pdf.read_bytes())
        self.assertAlmostEqual(float(media[1])/float(media[2]), 100/250, places=6)


if __name__ == "__main__":
    unittest.main()
