"""Reproducible before/after raster benchmark, in isolated Python processes.

python tests/benchmark_background.py --before /path/to/old/artfyndskarta.py --output /tmp/benchmark
No new dependencies. Synthetic inputs are shared by both versions.
"""
import argparse
import contextlib
import ctypes
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import warnings
from zipfile import ZipFile
from xml.etree import ElementTree as ET


def peak_memory():
    if sys.platform == 'win32':
        class Counters(ctypes.Structure):
            _fields_ = [('cb', ctypes.c_ulong), ('faults', ctypes.c_ulong)] + [
                (name, ctypes.c_size_t) for name in ('peak', 'working', 'peak_paged', 'paged',
                                                    'peak_nonpaged', 'nonpaged', 'pagefile', 'peak_pagefile')]
        counters = Counters()
        counters.cb = ctypes.sizeof(counters)
        ok = ctypes.windll.psapi.GetProcessMemoryInfo(ctypes.c_void_p(-1), ctypes.byref(counters), counters.cb)
        if not ok:
            raise ctypes.WinError()
        return counters.peak
    import resource
    return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == 'darwin' else 1024)


def worker(module_path, input_dir, output):
    spec = importlib.util.spec_from_file_location('measured_artfynd', module_path)
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    baseline_peak = peak_memory()
    background = module._background
    background_stats = {}

    def measured(*args, **kwargs):
        start = time.perf_counter()
        result = background(*args, **kwargs)
        array = args[0].images[0].get_array()
        background_stats.update(seconds=time.perf_counter()-start, peak_mib=peak_memory()/2**20,
                                image_shape=list(array.shape), image_dtype=str(array.dtype))
        return result

    module._background = measured
    vector_snapshots = []
    savefig = module.Figure.savefig

    def capture(fig, *args, **kwargs):
        ax = fig.axes[0]
        vector_snapshots.append({
            'limits': [list(ax.get_xlim()), list(ax.get_ylim())],
            'texts': [(t.get_text(), list(t.get_position())) for t in ax.texts],
            'lines': [[line.get_xdata().tolist(), line.get_ydata().tolist()] for line in ax.lines],
            'collections': [{'offsets': c.get_offsets().tolist(),
                             'paths': [p.vertices.tolist() for p in c.get_paths()]}
                            for c in ax.collections],
        })
        return savefig(fig, *args, **kwargs)

    module.Figure.savefig = capture
    start = time.perf_counter()
    with contextlib.redirect_stdout(io.StringIO()), warnings.catch_warnings():
        warnings.simplefilter('ignore')
        options = dict(width_mm=203.2, height_mm=203.2, dpi=300, margin_min_m=0)
        # Preserve the documented historical benchmark's 300-dpi background limit.
        if 'background_max_dpi' in module.Settings.__dataclass_fields__:
            options['background_max_dpi'] = 300
        result = module.create_map(input_dir/'background.tif', input_dir/'observations.xlsx',
                                   input_dir/'area.geojson', output,
                                   settings=module.Settings(**options))
    report = dict(background=background_stats, run_seconds=time.perf_counter()-start,
                  peak_mib=peak_memory()/2**20, import_peak_mib=baseline_peak/2**20,
                  raster_info=getattr(result, 'raster_info', {}))
    (output/'vectors.json').write_text(json.dumps(vector_snapshots), encoding='utf-8')
    (output/'profile.json').write_text(json.dumps(report, indent=2), encoding='utf-8')


def inputs(root, name, size, crs):
    import numpy as np
    import rasterio
    from rasterio.transform import from_bounds
    from rasterio.warp import transform_bounds
    from openpyxl import Workbook
    from shapely.geometry import box
    import geopandas as gpd
    directory = root/name
    directory.mkdir(parents=True, exist_ok=True)
    bounds = (500000, 6600000, 501000, 6601000)
    source_bounds = transform_bounds(3006, crs, *bounds)
    with rasterio.open(directory/'background.tif', 'w', driver='GTiff', width=size, height=size,
                       count=3, dtype='uint8', crs=crs,
                       transform=from_bounds(*source_bounds, size, size), tiled=True,
                       compress='deflate') as dst:
        x = (np.arange(size, dtype='float32')+.5)/size
        for row in range(0, size, 128):
            height = min(128, size-row)
            y = (np.arange(row, row+height, dtype='float32')[:, None]+.5)/size
            colors = np.empty((3, height, size), dtype='uint8')
            for i, base in enumerate((220, 230, 205)):
                colors[i] = base + (10*np.sin(x*17+y*21)).astype('int16')
            lake = ((x-.72)**2+(y-.32)**2) < .024
            forest = np.sin(x*11+y*8) > .6
            road = (abs(y-(.2+.65*x)) < .0025) | (abs(x-.35) < .002)
            for i, (water, green) in enumerate(zip((145, 195, 220), (185, 210, 170))):
                colors[i, forest] = green
                colors[i, lake] = water
                colors[i, road] = 90
            dst.write(colors, window=rasterio.windows.Window(0, row, size, height))
    gpd.GeoDataFrame(geometry=[box(*bounds)], crs=3006).to_file(directory/'area.geojson', driver='GeoJSON')
    wb = Workbook()
    ws = wb.active
    ws.append(['Ost', 'Nord', 'Artnamn', 'R\u00f6dlistade'])
    for i, (x, y, status) in enumerate([(200, 200, 'DD'), (500, 500, 'VU'), (501, 501, 'NT'),
                                       (800, 700, 'LC'), (800, 700, 'EN')]):
        ws.append([500000+x, 6600000+y, 'Species '+str(i), status])
    wb.save(directory/'observations.xlsx')
    wb.close()
    return directory


def compare(before, after):
    import numpy as np
    from PIL import Image
    assert (before/'vectors.json').read_bytes() == (after/'vectors.json').read_bytes()
    assert (before/'artlista.csv').read_bytes() == (after/'artlista.csv').read_bytes()
    with ZipFile(before/'artlista.xlsx') as old, ZipFile(after/'artlista.xlsx') as new:
        for name in old.namelist():
            a, b = old.read(name), new.read(name)
            if name == 'docProps/core.xml':
                def normalized(data):
                    node = ET.fromstring(data)
                    for child in node:
                        if child.tag.rsplit('}', 1)[-1] in ('created', 'modified'):
                            child.text = 'timestamp'
                    return ET.tostring(node)
                a, b = normalized(a), normalized(b)
            assert a == b, name
    with Image.open(before/'artfyndskarta.png') as old, Image.open(after/'artfyndskarta.png') as new:
        a = np.asarray(old.convert('RGB'), dtype='float32')
        b = np.asarray(new.convert('RGB'), dtype='float32')
    error = a-b
    mse = float(np.mean(error**2))
    mae = float(np.mean(np.abs(error)))
    # PDF must still have vector text/operators; only the background is an image.
    pdf = (after/'artfyndskarta.pdf').read_bytes()
    assert b'/Font' in pdf and b'/Subtype /Image' in pdf
    return dict(mae_8bit=mae, psnr_db=10*np.log10(255**2/mse) if mse else None,
                vector_layout_identical=True, species_tables_identical=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--before', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--repeats', type=int, default=3)
    parser.add_argument('--worker', type=Path)
    parser.add_argument('--inputs', type=Path)
    args = parser.parse_args()
    if args.worker:
        worker(args.worker, args.inputs, args.output)
        return
    if not args.before:
        parser.error('--before is required')
    args.output.mkdir(parents=True, exist_ok=True)
    current = Path(__file__).resolve().parents[1]/'artfyndskarta.py'
    reports = {}
    for name, size, crs in [('low100', 800, 3006), ('native250', 2000, 3006),
                             ('high600', 4800, 3006), ('warped250', 2000, 4326)]:
        directory = inputs(args.output/'inputs', name, size, crs)
        report = {'before': [], 'after': []}
        for repeat in range(args.repeats):
            # Alternate execution order to reduce cache/order bias.
            versions = [('before', args.before), ('after', current)]
            if repeat % 2:
                versions.reverse()
            for version, module in versions:
                output = args.output/f'{name}_{version}_{repeat}'
                subprocess.run([sys.executable, __file__, '--worker', str(module), '--inputs', str(directory),
                                '--output', str(output)], check=True)
                report[version].append(json.loads((output/'profile.json').read_text(encoding='utf-8')))
        report['comparison'] = compare(args.output/f'{name}_before_0', args.output/f'{name}_after_0')
        reports[name] = report
        (args.output/'benchmark.json').write_text(json.dumps(reports, indent=2), encoding='utf-8')
        print(name, 'complete', flush=True)


if __name__ == '__main__':
    main()
