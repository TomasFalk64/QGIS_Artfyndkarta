"""Fristående artfyndskarta. Se README_STANDALONE.md för regler och exempel."""
from __future__ import annotations

import time

_IMPORT_STARTED = time.perf_counter()

import argparse
import csv
import json
import math
import warnings
from io import BytesIO
from zipfile import ZipFile
from xml.etree import ElementTree as ET
from dataclasses import asdict, dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from contextlib import contextmanager

import geopandas as gpd
import numpy as np
import rasterio
from matplotlib.backends.backend_agg import FigureCanvasAgg
from matplotlib.figure import Figure
from matplotlib.lines import Line2D
from matplotlib.patches import Rectangle
from matplotlib.transforms import Affine2D, Bbox
from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.workbook.properties import CalcProperties
from pyproj import CRS, Transformer
from rasterio.enums import ColorInterp, Resampling
from rasterio.transform import from_bounds
from rasterio.vrt import WarpedVRT
from rasterio.warp import transform_bounds
from rasterio.windows import Window
from scipy.spatial import cKDTree
from shapely.geometry import LineString, Point, box
from shapely.ops import unary_union

LIBRARY_IMPORT_SECONDS = time.perf_counter() - _IMPORT_STARTED
_IMPORT_PENDING = True

TIMING_LABELS = {
    "imports": "Import av Pythonbibliotek",
    "excel_numbering": "Inläsning av Excel och artnumrering",
    "polygon_transform": "Inläsning av polygon och koordinattransformation",
    "selection": "Geografiskt urval",
    "background": "Bearbetning av bakgrundskartan",
    "density_buffers": "Täthetsanalys och buffertzoner",
    "symbols": "Symbolisering av fyndpunkter",
    "labels": "Etikettplacering och ledarlinjer",
    "png": "Export till PNG",
    "pdf": "Export till PDF",
    "species_export": "Export av artlista till Excel och CSV",
    "other": "Övrigt (layout, validering och administration)",
    "total": "Total körtid",
}
BACKGROUND_TIMING_LABELS = {
    "read": "Öppning och läsning av raster",
    "resample": "Omprojektering och omsampling (inklusive tillhörande läsning)",
    "color": "Färg- och transparensbearbetning",
    "matplotlib": "Överföring till Matplotlib",
}


class MapResult(dict):
    """Filvägar som tidigare, med .timings (sekunder) och .summary (antal)."""

    def __init__(self, paths, timings, summary, background_timings=None, raster_info=None):
        super().__init__(paths)
        self.timings = dict(timings)
        self.summary = dict(summary)
        self.background_timings = dict(background_timings or {})
        self.raster_info = dict(raster_info or {})


class _Timings:
    def __init__(self):
        self.seconds = dict.fromkeys(TIMING_LABELS, 0.0)
        self.background_seconds = dict.fromkeys(BACKGROUND_TIMING_LABELS, 0.0)
        self.raster_info = {}

    @contextmanager
    def measure_background(self, name):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.background_seconds[name] += time.perf_counter() - started

    @contextmanager
    def measure(self, name):
        started = time.perf_counter()
        try:
            yield
        finally:
            self.seconds[name] += time.perf_counter() - started

    def finish(self, started, import_seconds):
        elapsed = time.perf_counter() - started
        measured = sum(value for key, value in self.seconds.items()
                       if key not in ("imports", "other", "total"))
        self.seconds["imports"] = import_seconds
        self.seconds["other"] = max(0.0, elapsed - measured)
        self.seconds["total"] = elapsed + import_seconds

    def print_report(self):
        print("\nTidrapport (sekunder):")
        for key, label in TIMING_LABELS.items():
            print(f"  {label}: {self.seconds[key]:.6f} s")
            if key == "background":
                for step, text in BACKGROUND_TIMING_LABELS.items():
                    print(f"    {text}: {self.background_seconds[step]:.6f} s")
        if self.raster_info:
            info = self.raster_info
            print(f"  Raster: original {info['original_pixels']}, bearbetat {info['processed_pixels']} pixlar")
            native = ", ".join(f"{v:.2f}" for v in info['native_dpi'])
            effective = ", ".join(f"{v:.2f}" for v in info['effective_dpi'])
            print(f"  Effektiv dpi (x, y): original ({native}), bearbetat ({effective})")
        if self.seconds["imports"] == 0:
            print("  Biblioteken var redan importerade; importtid räknas inte igen.")


# Ny numrering: rödlistade inklusive DD först. Färger/ritordning från QGIS-originalet.
RANK = {"CR": 1, "EN": 2, "VU": 3, "NT": 4, "DD": 5, "LC": 6, "S": 7}
REDLISTED_CODES = ("RE", "CR", "EN", "VU", "NT", "DD")
COLORS = {"CR": (220, 0, 0), "EN": (255, 90, 0), "VU": (240, 220, 70),
          "NT": (100, 170, 255), "DD": (160, 160, 160),
          "LC": (190, 120, 220), "S": (70, 170, 70)}
DRAW_ORDER = ["S", "LC", "DD", "NT", "VU", "EN", "CR"]
TABLE_COLUMNS = ["ArtNr", "Artnamn", "Vetenskapligt namn", "Rödlista", "Antal"]
MM_TO_PT = 72 / 25.4


@dataclass
class Settings:
    width_mm: float = 297
    height_mm: float = 297
    map_width_mm: float | None = None  # äldre konfigurationer: används inte längre
    dpi: int = 300
    background_max_dpi: float = 200
    margin_fraction: float = 0
    margin_min_m: float = 25
    point_size_mm: float = 3.4
    dense_point_size_mm: float = 3.0
    label_size_pt: float = 8
    label_offset_mm: float = 2
    label_search_mm: float = 35
    labels: bool = True
    density: bool = True
    density_radius_m: float = 10
    dense_min: int = 2
    knaerot_buffer_m: float = 50
    inside_only: bool = False
    observations_crs: str = "EPSG:3006"
    map_crs: str = "EPSG:3006"
    polygon_crs: str | None = None
    polygon_layer: str | None = None
    sheet: str | None = None
    x_field: str = "Ost"
    y_field: str = "Nord"
    species_field: str = "Artnamn"
    redlist_field: str = "Rödlistade"
    number_field: str = "ArtNr"
    scientific_field: str = "Vetenskapligt namn"
    title: str = "Artfynd"

    def validate(self):
        for field in ("width_mm", "height_mm", "dpi", "background_max_dpi", "point_size_mm",
                      "dense_point_size_mm", "label_size_pt", "density_radius_m", "dense_min"):
            value = getattr(self, field)
            if not math.isfinite(value) or value <= 0:
                raise ValueError(f"{field} måste vara positivt och ändligt.")
        for field in ("margin_fraction", "margin_min_m", "label_offset_mm",
                      "label_search_mm", "knaerot_buffer_m"):
            value = getattr(self, field)
            if not math.isfinite(value) or value < 0:
                raise ValueError(f"{field} måste vara ändligt och minst noll.")
        if self.label_search_mm < self.label_offset_mm:
            raise ValueError("label_search_mm får inte understiga label_offset_mm.")
        crs = CRS.from_user_input(self.map_crs)
        if not crs.is_projected or any(abs(a.unit_conversion_factor - 1) > 1e-9
                                       for a in crs.axis_info[:2]):
            raise ValueError("map_crs måste vara ett projicerat koordinatsystem i meter.")


def _text(value):
    return "" if value is None else str(value).strip()


def _field(headers, wanted):
    return next((i for i, h in enumerate(headers)
                 if _text(h).casefold() == wanted.strip().casefold()), None)


def read_observations(path, settings: Settings):
    """Läs första bladet (eller Test), sök rubriker inom de första 30 raderna."""
    wb = load_workbook(path, read_only=True, data_only=True)
    try:
        ws = wb[settings.sheet or ("Test" if "Test" in wb.sheetnames else wb.sheetnames[0])]
        required = [settings.x_field, settings.y_field, settings.species_field,
                    settings.redlist_field]
        iterator = ws.iter_rows(values_only=True)
        headers = None
        for _ in range(30):
            row = next(iterator, ())
            if all(_field(row, name) is not None for name in required):
                headers = row
                break
        if headers is None:
            raise ValueError(f"Rubrikrad saknas inom första 30 raderna: {required}")
        normalized = [_text(h).casefold() for h in headers]
        used = required + [settings.number_field, settings.scientific_field]
        duplicates = [name for name in used if normalized.count(name.strip().casefold()) > 1]
        if duplicates:
            raise ValueError(f"Dubbla använda kolumnrubriker: {', '.join(duplicates)}")
        indices = {name: _field(headers, name) for name in required +
                   [settings.number_field, settings.scientific_field]}
        records, skipped = [], 0
        for row in iterator:
            if not any(v is not None for v in row):
                continue
            def value(name):
                i = indices[name]
                return row[i] if i is not None and i < len(row) else None
            try:
                x, y = float(value(settings.x_field)), float(value(settings.y_field))
                if not (math.isfinite(x) and math.isfinite(y)):
                    raise ValueError()
            except (TypeError, ValueError):
                skipped += 1
                continue
            name = _text(value(settings.species_field))
            if not name:
                raise ValueError("En observation med giltiga koordinater saknar Artnamn.")
            records.append({"Artnamn": name,
                            "Vetenskapligt namn": _text(value(settings.scientific_field)),
                            "Rödlistningsklass": _text(value(settings.redlist_field)) or "LC",
                            "ArtNr": value(settings.number_field), "x": x, "y": y})
        if skipped:
            warnings.warn(f"{skipped} rader med ogiltiga koordinater hoppades över.")
        if not records:
            raise ValueError("Inga observationer med giltiga koordinater.")
        return records
    finally:
        wb.close()


def assign_species_numbers(records):
    """Numrera kopior av posterna; bevara befintliga nummer utan komplettering."""
    result = [dict(r) for r in records]
    species = {}
    for r in result:
        # Originalets sista observation per art bestämmer rang vid numrering.
        species[r["Artnamn"]] = r["Rödlistningsklass"].strip().upper() or "LC"
    if any(_text(r.get("ArtNr")) for r in result):
        name_to_nr, nr_to_name = {}, {}
        for r in result:
            try:
                value = Decimal(str(r.get("ArtNr")))
                if not value.is_finite() or value != value.to_integral_value():
                    raise ValueError()
                number = int(value)
            except (TypeError, ValueError, InvalidOperation):
                raise ValueError("Befintliga ArtNr måste vara fullständiga heltal på alla rader.") from None
            name = r["Artnamn"]
            if name in name_to_nr and name_to_nr[name] != number:
                raise ValueError(f"Motstridiga ArtNr för {name}.")
            if number in nr_to_name and nr_to_name[number] != name:
                raise ValueError(f"ArtNr {number} används för flera arter.")
            name_to_nr[name], nr_to_name[number] = number, name
            r["ArtNr"] = number
    else:
        ordered = sorted(species, key=lambda name: (RANK.get(species[name], 99), name))
        numbers = {name: i for i, name in enumerate(ordered, 1)}
        for r in result:
            r["ArtNr"] = numbers[r["Artnamn"]]
    return sorted(result, key=lambda r: r["ArtNr"])


def read_polygon(path, settings):
    kwargs = {"layer": settings.polygon_layer} if settings.polygon_layer else {}
    frame = gpd.read_file(path, **kwargs)
    if settings.polygon_crs:
        frame = frame.set_crs(settings.polygon_crs, allow_override=True)
    if frame.crs is None:
        raise ValueError("Polygonens CRS saknas. Ange polygon_crs uttryckligen.")
    if frame.empty or frame.geometry.isna().any() or frame.geometry.is_empty.any():
        raise ValueError("Polygonfilen är tom eller innehåller tomma geometrier.")
    if not frame.geom_type.isin(["Polygon", "MultiPolygon"]).all():
        raise ValueError("Området måste bestå av Polygon/MultiPolygon.")
    if not frame.is_valid.all():
        raise ValueError("Området innehåller ogiltig geometri; rätta polygonfilen.")
    geometry = unary_union(frame.to_crs(settings.map_crs).geometry)
    if not np.isfinite(geometry.bounds).all() or not geometry.is_valid:
        raise ValueError("Polygonen kunde inte transformeras till kartans CRS.")
    return geometry


def transform_observations(records, source_crs, target_crs):
    transform = Transformer.from_crs(source_crs, target_crs, always_xy=True)
    result = []
    for r in records:
        x, y = transform.transform(r["x"], r["y"], errcheck=True)
        if not (math.isfinite(x) and math.isfinite(y)):
            raise ValueError("En observation kunde inte koordinattransformeras.")
        result.append(dict(r, x=x, y=y))
    return result


def select_observations(records, polygon, inside_only=False, bounds=None):
    """Polygonurval inkluderar gränsen, men inte hålens inre."""
    region = polygon if inside_only else (box(*bounds) if bounds is not None else None)
    return [r for r in records if region is None or region.covers(Point(r["x"], r["y"]))]


def map_bounds(polygon, settings):
    x0, y0, x1, y1 = polygon.bounds
    margin = max(settings.margin_min_m, max(x1-x0, y1-y0) * settings.margin_fraction)
    return x0-margin, y0-margin, x1+margin, y1+margin


def raster_map_bounds(path, settings):
    """Rasterutbredning i kartans CRS, utan marginal. Förtäta kanterna vid transformering."""
    with rasterio.open(path) as src:
        if src.crs is None:
            raise ValueError("GeoTIFF saknar koordinatsystem.")
        bounds = transform_bounds(src.crs, settings.map_crs, *src.bounds, densify_pts=101)
    if not np.isfinite(bounds).all() or bounds[2] <= bounds[0] or bounds[3] <= bounds[1]:
        raise ValueError("GeoTIFF-filens utbredning kunde inte transformeras till kartans CRS.")
    return bounds


def figure_size_mm(bounds, settings):
    """Passa naturliga proportioner inom de angivna maximala fysiska måtten."""
    width, height = bounds[2]-bounds[0], bounds[3]-bounds[1]
    scale = min(settings.width_mm/width, settings.height_mm/height)
    return width*scale, height*scale


def density_counts(records, radius=10):
    """QGIS native:buffer SEGMENTS=8: inskriven 32-hörning, inkluderar sig själv."""
    xy = np.array([(r["x"], r["y"]) for r in records], dtype=float).reshape(-1, 2)
    if not len(xy):
        return np.array([], dtype=int)
    tree = cKDTree(xy)
    counts = []
    for coord in xy:
        polygon = Point(*coord).buffer(radius, quad_segs=8)
        counts.append(sum(polygon.covers(Point(*xy[j]))
                          for j in tree.query_ball_point(coord, radius)))
    return np.array(counts)


def species_table(records):
    grouped = {}
    for r in records:
        grouped.setdefault(r["Artnamn"], []).append(r)
    rows = []
    for name, group in grouped.items():
        # En rad per art även när exporten innehåller olika status/namn över tid.
        statuses = sorted({r["Rödlistningsklass"] for r in group
                           if r["Rödlistningsklass"].strip().upper() != "LC"},
                          key=lambda s: (RANK.get(s, 99), s))
        scientific = sorted({r["Vetenskapligt namn"] for r in group if r["Vetenskapligt namn"]})
        rows.append(dict(zip(TABLE_COLUMNS, [group[0]["ArtNr"], name,
                         "; ".join(scientific), "; ".join(statuses), len(group)])))
    return sorted(rows, key=lambda r: (r["ArtNr"], r["Artnamn"]))


def _native_pixel_size(src, target_crs, bounds):
    """Pixelsteg i kartmeter; vid nytt CRS uppskattas de lokalt i utsnittets centrum."""
    if src.crs == target_crs:
        return math.hypot(src.transform.a, src.transform.d), math.hypot(src.transform.b, src.transform.e)
    to_source = Transformer.from_crs(target_crs, src.crs, always_xy=True)
    x, y = to_source.transform((bounds[0]+bounds[2])/2, (bounds[1]+bounds[3])/2, errcheck=True)
    col, row = ~src.transform * (x, y)
    col, row = np.clip(col, 0, src.width-1), np.clip(row, 0, src.height-1)
    points = [src.transform * (col, row), src.transform * (col+1, row), src.transform * (col, row+1)]
    transform = Transformer.from_crs(src.crs, target_crs, always_xy=True)
    mapped = [transform.transform(x, y, errcheck=True) for x, y in points]
    return math.dist(mapped[0], mapped[1]), math.dist(mapped[0], mapped[2])


def _raster_window(src, bounds):
    """Heltalsfönster som täcker utsnittet, även för roterade raster."""
    corners = [(x, y) for x in (bounds[0], bounds[2]) for y in (bounds[1], bounds[3])]
    pixels = np.array([~src.transform * corner for corner in corners])
    # Toleransen tar bort flyttalsbrus på exakta pixelgränser, inte delpixlar.
    c0, r0 = np.floor(pixels.min(axis=0)+1e-8).astype(int)
    c1, r1 = np.ceil(pixels.max(axis=0)-1e-8).astype(int)
    covered = bool(np.all(pixels >= -1e-8) and
                   np.all(pixels <= np.array([src.width, src.height])+1e-8))
    c0, c1 = max(0, c0), min(src.width, c1)
    r0, r1 = max(0, r0), min(src.height, r1)
    if c1 <= c0 or r1 <= r0:
        return None, False
    return Window(c0, r0, c1-c0, r1-r0), covered


def _rgba_image(data, alpha, palette, nodata):
    """En enda RGBA-utmatris: uint8 för färg/palett, annars float32."""
    if palette is not None:
        lut = np.zeros((max(palette)+1, 4), dtype=np.uint8)
        for key, color in palette.items():
            lut[key] = color
        rgba = lut[np.clip(data[0], 0, len(lut)-1)]
        # uint16 räcker för multiplikationen 255*255 och bevarar palettens alfa.
        rgba[..., 3] = (rgba[..., 3].astype(np.uint16)*alpha//255).astype(np.uint8)
        return rgba
    dtype = np.uint8 if data.dtype == np.uint8 else np.float32
    rgba = np.empty((*alpha.shape, 4), dtype=dtype)
    if dtype == np.uint8:
        rgba[..., :3] = np.moveaxis(data, 0, -1)  # gråskala broadcastas utan repeat-kopia
        rgba[..., 3] = alpha
    else:
        # Samma 2/98-percentil som tidigare, utan float64-bildmatriser.
        valid = np.isfinite(data)
        valid &= alpha[None, ...] > 0
        for i, value in enumerate(nodata):
            if value is not None:
                valid[i] &= data[i] != value
        samples = data[valid]
        del valid
        low, high = np.percentile(samples, [2, 98], overwrite_input=True) if samples.size else (0, 1)
        del samples
        scale = np.float32(max(high-low, 1e-12))
        for i in range(3):
            channel = rgba[..., i]
            np.subtract(data[min(i, len(data)-1)], np.float32(low), out=channel)
            channel /= scale
            np.nan_to_num(channel, copy=False)
            np.clip(channel, 0, 1, out=channel)
        np.multiply(alpha, np.float32(1/255), out=rgba[..., 3])
    return rgba


def _background(ax, path, bounds, settings, *, timings=None):
    timings = timings if timings is not None else _Timings()
    width_mm, height_mm = figure_size_mm(bounds, settings)
    metres_per_inch = ((bounds[2]-bounds[0])/(width_mm/25.4),
                      (bounds[3]-bounds[1])/(height_mm/25.4))
    with timings.measure_background("read"):
        src = rasterio.open(path)
    try:
        with timings.measure_background("read"):
            if src.crs is None:
                raise ValueError("GeoTIFF saknar koordinatsystem.")
            target_crs = rasterio.crs.CRS.from_user_input(settings.map_crs)
            same_crs = src.crs == target_crs
            palette = src.colormap(1) if src.colorinterp[0] == ColorInterp.palette else None
            rgb = [src.colorinterp.index(c)+1 for c in
                   (ColorInterp.red, ColorInterp.green, ColorInterp.blue) if c in src.colorinterp]
            indexes = rgb if len(rgb) == 3 else [1]
            nodata = [src.nodatavals[i-1] for i in indexes]
            dtype = src.dtypes[indexes[0]-1] if palette else (
                "uint8" if all(src.dtypes[i-1] == "uint8" for i in indexes) else "float32")
            res_x, res_y = _native_pixel_size(src, target_crs, bounds)
            if not all(math.isfinite(r) and r > 0 for r in (res_x, res_y)):
                raise ValueError("Kunde inte bestämma rastrets geografiska pixelstorlek.")
            native_dpi = [metres_per_inch[0]/res_x, metres_per_inch[1]/res_y]
            resampling = Resampling.nearest if palette else Resampling.bilinear
            window, covered = _raster_window(src, bounds) if same_crs else (None, True)
        if same_crs:
            if window is None:
                data = np.zeros((len(indexes), 1, 1), dtype=dtype)
                alpha = np.zeros((1, 1), dtype=np.uint8)
                transform = from_bounds(*bounds, 1, 1)
                width, height = 1, 1
                read_pixels = [0, 0]
            else:
                read_pixels = [int(window.width), int(window.height)]
                # Bakgrundens gräns är oberoende av PNG-exportens settings.dpi.
                width = max(1, min(read_pixels[0], math.floor(window.width*min(1, settings.background_max_dpi/native_dpi[0])+1e-8)))
                height = max(1, min(read_pixels[1], math.floor(window.height*min(1, settings.background_max_dpi/native_dpi[1])+1e-8)))
                resized = [width, height] != read_pixels
                with timings.measure_background("resample" if resized else "read"):
                    data = src.read(indexes, window=window, out_shape=(len(indexes), height, width),
                                    out_dtype=dtype, resampling=resampling)
                    alpha = src.dataset_mask(window=window, out_shape=(height, width),
                                             resampling=Resampling.nearest)
                transform = src.window_transform(window)*rasterio.Affine.scale(window.width/width, window.height/height)
        else:
            width = max(1, math.floor(width_mm/25.4*min(settings.background_max_dpi, native_dpi[0])+1e-8))
            height = max(1, math.floor(height_mm/25.4*min(settings.background_max_dpi, native_dpi[1])+1e-8))
            read_pixels = None  # GDAL väljer nödvändiga källblock för det virtuella utsnittet.
            transform = from_bounds(*bounds, width, height)
            with timings.measure_background("resample"):
                # VRT utför läsning och warp tillsammans; ingen separat fullstor källbild skapas.
                with WarpedVRT(src, crs=target_crs, transform=transform, width=width, height=height,
                               add_alpha=ColorInterp.alpha not in src.colorinterp,
                               resampling=resampling, warp_mem_limit=64) as vrt:
                    data = vrt.read(indexes, out_dtype=dtype)
                    alpha = vrt.dataset_mask()
        with timings.measure_background("color"):
            rgba = _rgba_image(data, alpha, palette, nodata)
            del data
            if not np.any(rgba[..., 3]):
                warnings.warn("Bakgrundskartan täcker inte kartutsnittet.")
            elif not covered or np.any(rgba[..., 3] == 0):
                warnings.warn("Bakgrundskartan täcker inte hela kartutsnittet; saknade ytor visas "
                              "ljusgrå. Polygon och marginal har inte beskurits.")
            del alpha
        effective = [metres_per_inch[0]/math.hypot(transform.a, transform.d),
                     metres_per_inch[1]/math.hypot(transform.b, transform.e)]
        timings.raster_info = {
            "original_pixels": [src.width, src.height], "read_window_pixels": read_pixels,
            "processed_pixels": [width, height], "native_dpi": native_dpi,
            "effective_dpi": effective, "reprojected": not same_crs,
            "image_dtype": str(rgba.dtype),
        }
        with timings.measure_background("matplotlib"):
            if transform.b == 0 and transform.d == 0 and transform.a > 0 and transform.e < 0:
                left, top = transform*(0, 0)
                right, bottom = transform*(width, height)
                ax.imshow(rgba, extent=(left, right, bottom, top), origin="upper",
                          interpolation="nearest", zorder=0)
            else:
                # Rotation/skjuvning i samma CRS visas med affin transform, utan warp.
                affine = Affine2D.from_values(transform.a, transform.d, transform.b,
                                              transform.e, transform.c, transform.f)
                ax.imshow(rgba, extent=(0, width, height, 0), origin="upper",
                          transform=affine+ax.transData, interpolation="nearest", zorder=0)
    finally:
        src.close()


def _leader(center, position, radius, half):
    """Klipp ledaren vid symbolens och etikettens kant i bildkoordinater."""
    delta = position-center
    distance = np.linalg.norm(delta)
    if distance <= radius:
        return None
    direction = delta/distance
    inset = min(half[k]/abs(direction[k]) for k in range(2) if abs(direction[k]) > 1e-12)
    if distance <= radius+inset+1:
        return None
    return LineString([center+direction*(radius+1), position-direction*(inset+1)])


def _line_symbol_hits(line, centers, radii, owner):
    if line is None:
        return 0
    start, end = np.asarray(line.coords)
    delta = end-start
    t = np.clip((centers-start) @ delta / np.dot(delta, delta), 0, 1)
    distances = np.linalg.norm(centers-(start+t[:, None]*delta), axis=1)
    # Sammanfallande symbolers gemensamma ursprung kan inte separeras geografiskt.
    shared_origin = np.linalg.norm(centers-centers[owner], axis=1) < 1e-6
    return int(np.sum((distances < radii) & ~shared_origin))


def place_labels(centers, radii, halves, dense, viewport, offsets, reserved=()):
    """Två deterministiska svep. Returnerar placeringar och faktisk kollisionsstatistik.

    Alla mått är bildpixlar. Punkternas positioner ändras aldrig.
    offsets är sökradier i pixlar, i stigande ordning.
    """
    positions, rectangles, lines = {}, {}, {}
    point_rects = [box(*(c-r), *(c+r)) for c, r in zip(centers, radii)]
    areas = [box(*b.extents) for b in reserved]
    viewport_shape = box(*viewport.extents)
    # Sök utåt från den lokala fyndgruppen i stabil vinkelordning.
    tree = cKDTree(centers)
    angles = []
    for i, center in enumerate(centers):
        nearby = tree.query_ball_point(center, max(radii[i]*4, 1))
        direction = center-np.mean(centers[nearby], axis=0)
        angles.append(math.atan2(direction[1], direction[0]) if np.linalg.norm(direction) > 1e-6
                      else 2*np.pi*nearby.index(i)/len(nearby))
    order = sorted(range(len(centers)), key=lambda i: (angles[i], i))
    for sweep in range(2):
        for i in order:
            center, half = centers[i], halves[i]
            old = positions.pop(i, None)
            rectangles.pop(i, None)
            lines.pop(i, None)
            candidates = []
            if old is not None:
                candidates.append(old)
            if not dense[i]:
                candidates.append(center)
            for radius in offsets:
                for angle in angles[i]+np.linspace(0, 2*np.pi, 24, endpoint=False):
                    candidates.append(center+radius*np.array([math.cos(angle), math.sin(angle)]))
            # Finns ingen helt inrymd kandidat, håll åtminstone texten inom kartan.
            candidates.append(np.clip(center, viewport.p0+half, viewport.p1-half))
            best, best_score = candidates[-1], (float('inf'),)*5
            for position in candidates:
                rect = box(*(position-half), *(position+half))
                if not viewport_shape.covers(rect):
                    continue
                leader = _leader(center, position, radii[i], half)
                text_hits = sum(rect.intersects(b) for b in rectangles.values())
                text_hits += sum(rect.intersects(b) for b in areas)
                symbol_hits = sum(rect.intersects(b) for j, b in enumerate(point_rects) if j != i)
                crossings = 0
                if leader is not None:
                    crossings += sum(leader.intersects(b) for b in rectangles.values())
                    crossings += sum(leader.intersects(b) for b in areas)
                    crossings += sum(leader.intersects(line) for line in lines.values() if line is not None)
                crossings += sum(rect.intersects(line) for line in lines.values() if line is not None)
                line_hits = _line_symbol_hits(leader, centers, radii, i)
                score = (text_hits, symbol_hits, line_hits, crossings, np.linalg.norm(position-center))
                if score < best_score:
                    best, best_score = position, score
                if score[:4] == (0, 0, 0, 0):
                    break
            positions[i] = best
            rectangles[i] = box(*(best-half), *(best+half))
            lines[i] = _leader(center, best, radii[i], half)
    collisions = sum(rectangles[i].intersects(rectangles[j])
                     for i in rectangles for j in rectangles if j > i)
    collisions += sum(rect.intersects(b) for rect in rectangles.values() for b in areas)
    collisions += sum(rect.intersects(b) for i, rect in rectangles.items()
                      for j, b in enumerate(point_rects) if j != i)
    collisions += sum(not viewport_shape.covers(rect) for rect in rectangles.values())
    crossings = sum(lines[i].intersects(lines[j]) for i in lines if lines[i] is not None
                    for j in lines if j > i and lines[j] is not None)
    crossings += sum(line.intersects(rect) for i, line in lines.items() if line is not None
                     for j, rect in rectangles.items() if j != i)
    crossings += sum(line.intersects(area) for line in lines.values() if line is not None for area in areas)
    hits = sum(_line_symbol_hits(line, centers, radii, i) for i, line in lines.items())
    return positions, lines, {"label_collisions": collisions, "line_crossings": crossings,
                              "line_symbol_hits": hits}


def _labels(fig, ax, records, dense, settings, reserved=()):
    fig.canvas.draw()
    renderer = fig.canvas.get_renderer()
    px_mm = fig.dpi / 25.4
    centers = ax.transData.transform([(r["x"], r["y"]) for r in records])
    radii = np.array([(settings.dense_point_size_mm if d else settings.point_size_mm)*px_mm/2
                     for d in dense])
    texts, halves = [], []
    for r in records:
        text = ax.text(r["x"], r["y"], str(r["ArtNr"]), ha="center", va="center",
                       fontsize=settings.label_size_pt, zorder=30, clip_on=True)
        extent = text.get_window_extent(renderer)
        texts.append(text)
        halves.append([extent.width/2+px_mm*.25, extent.height/2+px_mm*.25])
    start = (settings.label_offset_mm + max(radii)/px_mm)*px_mm
    stop = max(start, settings.label_search_mm*px_mm)
    offsets = np.arange(start, stop+1, max(2, settings.label_size_pt*fig.dpi/72))
    positions, lines, diagnostics = place_labels(centers, radii, np.asarray(halves), dense,
                                                ax.bbox, offsets, reserved)
    for i, text in enumerate(texts):
        text.set_position(ax.transData.inverted().transform(positions[i]))
        if lines[i] is not None:
            coords = ax.transData.inverted().transform(np.asarray(lines[i].coords))
            ax.add_line(Line2D(coords[:, 0], coords[:, 1], color=(0, 0, 0, 180/255),
                               lw=.2*MM_TO_PT, zorder=29, clip_on=True))
    if any(diagnostics.values()):
        warnings.warn(f"Kvarstående etikettkollisioner: {diagnostics['label_collisions']}; "
                      f"ledarkollisioner: {diagnostics['line_crossings']}; "
                      f"ledare genom andra symboler: {diagnostics['line_symbol_hits']}. "
                      "Öka kartstorlek eller label_search_mm, eller minska label_size_pt.")
    return diagnostics


def _map_furniture(ax, bounds, size_mm):
    """Skalstock och rutnätsnorr i nedre högra hörnet, utan separat panel."""
    width_mm, height_mm = size_mm
    # Anpassa även till smala/låga områden utan att ändra geografiska proportioner.
    w = min(.40, 62/width_mm)
    h = min(.28, 26/height_mm)
    x, y = 1-w-.015, .015
    ax.add_patch(Rectangle((x, y), w, h, transform=ax.transAxes,
                           facecolor=(1, 1, 1, .80), edgecolor="none", zorder=2.5))
    target = (bounds[2]-bounds[0])*w*.63
    power = 10**math.floor(math.log10(target))
    length = max(v*power for v in (.1, .2, .5, 1, 2, 5) if v*power <= target)
    fraction = length/(bounds[2]-bounds[0])
    left, bottom = x+w*.09, y+h*.24
    font = max(4, min(8, height_mm*h*.4, width_mm*w*.18))
    for i in range(2):
        ax.add_patch(Rectangle((left+i*fraction/2, bottom), fraction/2, h*.12,
                              transform=ax.transAxes, facecolor="black" if i == 0 else "white",
                              edgecolor="black", linewidth=.5, zorder=20))
    for i in range(3):
        ax.text(left+i*fraction/2, bottom+h*.20, f"{i*length/2:g}"+(" m" if i == 2 else ""),
                transform=ax.transAxes, fontsize=font, ha="center", zorder=20)
    ax.annotate("N", xy=(x+w*.87, y+h*.83), xytext=(x+w*.87, y+h*.20),
                xycoords="axes fraction", ha="center", fontsize=font+1,
                arrowprops=dict(arrowstyle="->", lw=.8), zorder=20)
    ax.figure.canvas.draw()
    return Bbox.from_extents(*ax.transAxes.transform((x, y)),
                             *ax.transAxes.transform((x+w, y+h)))


def render_map(raster_path, polygon, records, bounds, settings, png_path, pdf_path, *, timings=None):
    timings = timings if timings is not None else _Timings()
    size_mm = figure_size_mm(bounds, settings)
    fig = Figure(figsize=(size_mm[0]/25.4, size_mm[1]/25.4), dpi=settings.dpi,
                 facecolor="#e6e6e6")
    FigureCanvasAgg(fig)
    ax = fig.add_axes([0, 0, 1, 1], facecolor="#e6e6e6")
    for spine in ax.spines.values():
        spine.set_visible(False)
    ax.set_xlim(bounds[0], bounds[2])
    ax.set_ylim(bounds[1], bounds[3])
    ax.set_aspect("equal", adjustable="box")
    ax.set_xticks([])
    ax.set_yticks([])
    with timings.measure("background"):
        _background(ax, raster_path, bounds, settings, timings=timings)
    if polygon is not None:
        gpd.GeoSeries([polygon]).boundary.plot(ax=ax, color="red", linewidth=.6*MM_TO_PT, zorder=1)
    with timings.measure("density_buffers"):
        knaerot = [Point(r["x"], r["y"]) for r in records if r["Artnamn"] == "Knärot"]
        if knaerot and settings.knaerot_buffer_m > 0:
            zone = unary_union([p.buffer(settings.knaerot_buffer_m, quad_segs=36) for p in knaerot])
            gpd.GeoSeries([zone]).plot(ax=ax, color=(120/255, 180/255, 1, 110/255),
                                      edgecolor=(0, 0, 0, 220/255), linewidth=.5*MM_TO_PT, zorder=2)
        dense = (density_counts(records, settings.density_radius_m) >= settings.dense_min
                 if settings.density else np.zeros(len(records), dtype=bool))
    with timings.measure("symbols"):
        codes = {r["Rödlistningsklass"] for r in records}
        unknown = codes-set(COLORS)
        if unknown:
            warnings.warn(f"Okända rödlistningsklasser visas vita: {sorted(unknown)}")
        for level, code in enumerate(sorted(unknown)+DRAW_ORDER, start=3):
            if code not in codes:
                continue
            color = np.array(COLORS.get(code, (255, 255, 255)))/255
            indices = [i for i, r in enumerate(records) if r["Rödlistningsklass"] == code]
            sizes = [(settings.dense_point_size_mm if dense[i] else settings.point_size_mm)*MM_TO_PT
                     for i in indices]
            ax.scatter([records[i]["x"] for i in indices], [records[i]["y"] for i in indices],
                       s=np.square(sizes), facecolors=[color], edgecolors=[(0, 0, 0, 120/255)],
                       linewidths=.2*MM_TO_PT, zorder=level)
    ax.set_xlim(bounds[0], bounds[2])
    ax.set_ylim(bounds[1], bounds[3])
    reserved = _map_furniture(ax, bounds, size_mm)
    if settings.labels and records:
        with timings.measure("labels"):
            _labels(fig, ax, records, dense, settings, reserved=[reserved])
    try:
        with timings.measure("png"):
            fig.savefig(png_path, dpi=settings.dpi, facecolor=fig.get_facecolor())
        with timings.measure("pdf"):
            fig.savefig(pdf_path, dpi=settings.dpi, facecolor=fig.get_facecolor())
    finally:
        fig.clear()


def create_map(raster_path, excel_path, polygon_path=None, output_dir="output", *, settings=None):
    """Skapa fyra filer. Returnera MapResult med filvägar, tider och antal."""
    global _IMPORT_PENDING
    started = time.perf_counter()
    timings = _Timings()
    import_seconds = LIBRARY_IMPORT_SECONDS if _IMPORT_PENDING else 0.0
    _IMPORT_PENDING = False
    settings = settings or Settings()
    settings.validate()
    if polygon_path is None and settings.inside_only:
        raise ValueError("inside_only=True kräver en områdespolygon. Ange polygon eller använd inside_only=False.")
    with timings.measure("polygon_transform"):
        if polygon_path is None:
            polygon = None
            bounds = raster_map_bounds(raster_path, settings)
        else:
            polygon = read_polygon(polygon_path, settings)
            bounds = map_bounds(polygon, settings)
    with timings.measure("excel_numbering"):
        records = assign_species_numbers(read_observations(excel_path, settings))
    with timings.measure("polygon_transform"):
        records = transform_observations(records, settings.observations_crs, settings.map_crs)
    # Numrera före urval: samma art får samma nummer även vid ett annat utsnitt.
    with timings.measure("selection"):
        records = select_observations(records, polygon, settings.inside_only, bounds)
    if not records:
        warnings.warn("Inga observationer i valt område; tom artlista skapas.")
    output = Path(output_dir)
    output.mkdir(parents=True, exist_ok=True)
    paths = {key: output/name for key, name in
             [("png", "artfyndskarta.png"), ("pdf", "artfyndskarta.pdf"),
              ("xlsx", "artlista.xlsx"), ("csv", "artlista.csv")]}
    inputs = {Path(p).resolve() for p in (raster_path, excel_path, polygon_path) if p is not None}
    if any(p.resolve() in inputs for p in paths.values()):
        raise ValueError("Utdata får inte skriva över en indatafil.")
    render_map(raster_path, polygon, records, bounds, settings, paths["png"], paths["pdf"], timings=timings)
    with timings.measure("species_export"):
        rows = species_table(records)
        with paths["csv"].open("w", encoding="utf-8-sig", newline="") as stream:
            writer = csv.DictWriter(stream, fieldnames=TABLE_COLUMNS, delimiter=";")
            writer.writeheader()
            writer.writerows(rows)
        write_species_excel(rows, paths["xlsx"])
    summary = {
        "observations": len(records),
        "species": len(rows),
        "redlisted_species": sum(bool(set(str(row["Rödlista"]).upper().replace(" ", "").split(";"))
                                      & set(REDLISTED_CODES)) for row in rows),
    }
    timings.finish(started, import_seconds)
    result = MapResult(paths, timings.seconds, summary, timings.background_seconds, timings.raster_info)
    timings.print_report()
    return result


def write_species_excel(rows, path):
    """Exportera artdata med summeringsformler; CSV innehåller bara artdata."""
    wb = Workbook()
    wb.calculation = CalcProperties(calcId=0, fullCalcOnLoad=True, forceFullCalc=True,
                                    calcMode="auto")
    ws = wb.active
    ws.title = "Artlista"
    ws.append(TABLE_COLUMNS)
    for row in rows:
        ws.append([row[c] for c in TABLE_COLUMNS])
        for cell in ws[ws.max_row]:
            if isinstance(cell.value, str):
                cell.data_type = "s"
    ws.freeze_panes = "A2"
    last = ws.max_row
    ws.auto_filter.ref = f"A1:E{last}"
    summary = last+1
    ws.cell(summary, 2, "Antal arter")
    if rows:
        # Exakt tokenmatchning, även för flera klasser i samma cell. En art räknas en gång.
        terms = [f'ISNUMBER(SEARCH(";{code};",";"&SUBSTITUTE(UPPER(D2:D{last})," ","")&";"))'
                 for code in REDLISTED_CODES]
        ws.cell(summary, 4, '=SUMPRODUCT(--(('+'+'.join(terms)+')>0))')
        ws.cell(summary, 5, f'=COUNTA(B2:B{last})')
    else:
        ws.cell(summary, 4, '=0')
        ws.cell(summary, 5, '=0')
    for row in ws:
        for cell in row:
            cell.alignment = Alignment(horizontal="left" if cell.column <= 3 else "center")
            if cell.row in (1, summary):
                cell.font = Font(bold=True)
            if cell.row == 1 or cell.column == 1:
                cell.fill = PatternFill(fill_type="solid", fgColor="DDEBF7")
    for column in ws.columns:
        # Formlernas textlängd ska inte påverka bredden; deras resultat är heltal.
        lengths = [len(str(c.value)) for c in column if c.value is not None and c.data_type != "f"]
        ws.column_dimensions[column[0].column_letter].width = min(100, max(lengths, default=0)+3)
    # openpyxl sparar formler utan beräknade värden. Lägg in resultatcache så att
    # summeringarna visas även i förhandsvisningar/läsare som inte räknar om Excel.
    redlisted = sum(bool(set(str(row["Rödlista"]).upper().replace(" ", "").split(";"))
                        & set(REDLISTED_CODES)) for row in rows)
    cached = {f"D{summary}": redlisted, f"E{summary}": len(rows)}
    buffer = BytesIO()
    wb.save(buffer)
    wb.close()
    ns = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
    with ZipFile(buffer) as source, ZipFile(path, "w") as target:
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename == "xl/worksheets/sheet1.xml":
                root = ET.fromstring(content)
                for cell in root.iter(ns+"c"):
                    if cell.get("r") in cached:
                        value = cell.find(ns+"v")
                        if value is None:
                            value = ET.SubElement(cell, ns+"v")
                        value.text = str(cached[cell.get("r")])
                content = ET.tostring(root, encoding="utf-8")
            target.writestr(item, content)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raster", help="Bakgrundskarta, GeoTIFF")
    parser.add_argument("excel", help="Observationer, XLSX")
    parser.add_argument("polygon", nargs="?", default=None,
                        help="Valfritt område, GeoJSON eller GeoPackage. Utan polygon används GeoTIFF-utbredningen.")
    parser.add_argument("--output-dir", default="output")
    parser.add_argument("--config", help="JSON med valfria Settings-fält")
    parser.add_argument("--inside-only", action="store_true", default=None)
    parser.add_argument("--sheet")
    parser.add_argument("--polygon-layer")
    parser.add_argument("--observations-crs")
    parser.add_argument("--polygon-crs")
    parser.add_argument("--map-crs")
    parser.add_argument("--dpi", type=int)
    parser.add_argument("--background-max-dpi", type=float,
                        help="Maximal intern rasterupplösning (standard 200 dpi), oberoende av --dpi")
    args = parser.parse_args(argv)
    try:
        options = json.loads(Path(args.config).read_text(encoding="utf-8-sig")) if args.config else {}
        for key in asdict(Settings()):
            if getattr(args, key, None) is not None:
                options[key] = getattr(args, key)
        paths = create_map(args.raster, args.excel, args.polygon, args.output_dir,
                           settings=Settings(**options))
    except (ValueError, KeyError, TypeError, OSError) as exc:
        parser.exit(2, f"Fel: {exc}\n")
    for path in paths.values():
        print(path)


if __name__ == "__main__":
    main()
