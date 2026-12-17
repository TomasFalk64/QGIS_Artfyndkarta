"""Rasterupplösning, maskning och pixelregistrering utan QGIS."""
import tempfile
import unittest
import warnings
from pathlib import Path
from unittest.mock import patch

import numpy as np
import rasterio
from matplotlib.figure import Figure
from matplotlib.backends.backend_agg import FigureCanvasAgg
from rasterio.enums import ColorInterp
from rasterio.transform import from_bounds

import artfyndskarta as a


class BackgroundTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def raster(self, data, *, transform=None, crs=3006, nodata=None, palette=None, mask=None):
        path = self.root/'raster.tif'
        count, height, width = data.shape
        transform = transform or from_bounds(0, 0, width, height, width, height)
        with rasterio.open(path, 'w', driver='GTiff', width=width, height=height,
                           count=count, dtype=data.dtype, crs=crs, transform=transform,
                           nodata=nodata) as dst:
            dst.write(data)
            if palette:
                dst.write_colormap(1, palette)
            if count == 4:
                dst.colorinterp = (ColorInterp.red, ColorInterp.green, ColorInterp.blue, ColorInterp.alpha)
            if mask is not None:
                dst.write_mask(mask)
        return path

    def background(self, path, bounds, settings=None):
        settings = settings or a.Settings(width_mm=25.4, height_mm=25.4)
        size = a.figure_size_mm(bounds, settings)
        fig = Figure(figsize=(size[0]/25.4, size[1]/25.4), dpi=settings.dpi)
        FigureCanvasAgg(fig)
        self.addCleanup(fig.clear)
        ax = fig.add_axes([0, 0, 1, 1])
        ax.set_xlim(bounds[0], bounds[2])
        ax.set_ylim(bounds[1], bounds[3])
        timing = a._Timings()
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')
            a._background(ax, path, bounds, settings, timings=timing)
        return ax.images[0], timing

    def test_native_resolution_and_configurable_cap_independent_of_output_dpi(self):
        self.assertEqual(a.Settings().background_max_dpi, 200)
        self.assertEqual(a.Settings().dpi, 300)
        for pixels in (100, 200, 250, 300, 600):
            path = self.raster(np.full((3, pixels, pixels), 180, dtype='uint8'))
            for dpi, cap in ((dpi, cap) for dpi in (72, 600) for cap in (200, 300)):
                expected = min(pixels, cap)
                with patch.object(a, 'WarpedVRT', side_effect=AssertionError('Unexpected warp')):
                    image, timer = self.background(path, (0, 0, pixels, pixels),
                                                  a.Settings(width_mm=25.4, height_mm=25.4, dpi=dpi,
                                                             background_max_dpi=cap))
                self.assertEqual(image.get_array().shape, (expected, expected, 4))
                self.assertEqual(image.get_array().dtype, np.uint8)
                np.testing.assert_allclose(timer.raster_info['native_dpi'], [pixels, pixels])
                np.testing.assert_allclose(timer.raster_info['effective_dpi'], [expected, expected])
                self.assertFalse(timer.raster_info['reprojected'])
                if pixels <= cap:
                    self.assertEqual(timer.background_seconds['resample'], 0)
                else:
                    self.assertGreater(timer.background_seconds['resample'], 0)

    def test_cropped_native_pixels_and_fractional_bounds_keep_registration(self):
        data = np.zeros((3, 400, 400), dtype='uint8')
        data[0] = np.arange(400, dtype='uint16')[None, :] % 256
        data[1] = np.arange(400, dtype='uint16')[:, None] % 256
        path = self.raster(data)
        image, timer = self.background(path, (100.25, 100.25, 199.75, 199.75))
        self.assertEqual(timer.raster_info['read_window_pixels'], [100, 100])
        self.assertEqual(tuple(image.get_extent()), (100, 200, 100, 200))
        np.testing.assert_array_equal(image.get_array()[..., :3], np.moveaxis(data[:, 200:300, 100:200], 0, -1))
        self.assertEqual(tuple(image.axes.get_xlim()), (100.25, 199.75))

    def test_same_crs_rotation_uses_affine_without_warp(self):
        transform = rasterio.Affine.translation(50, 80)*rasterio.Affine.rotation(20)*rasterio.Affine.scale(1, -1)
        path = self.raster(np.full((3, 20, 20), 150, dtype='uint8'), transform=transform)
        with rasterio.open(path) as src:
            bounds = src.bounds
        with patch.object(a, 'WarpedVRT', side_effect=AssertionError('Unexpected warp')):
            image, timer = self.background(path, bounds)
        expected = image.axes.transData.transform(transform*(10.5, 10.5))
        np.testing.assert_allclose(image.get_transform().transform((10.5, 10.5)), expected)
        self.assertFalse(timer.raster_info['reprojected'])

    def test_rgba_alpha_internal_mask_and_palette_nodata(self):
        data = np.full((4, 10, 10), 150, dtype='uint8')
        data[3] = 128
        data[3, 0, 0] = 0
        path = self.raster(data)
        image, _ = self.background(path, (0, 0, 10, 10))
        np.testing.assert_array_equal(image.get_array()[..., 3], data[3])
        mask = np.full((10, 10), 255, dtype='uint8')
        mask[:2] = 0
        path = self.raster(data[:3], mask=mask)
        image, _ = self.background(path, (0, 0, 10, 10))
        np.testing.assert_array_equal(image.get_array()[..., 3], mask)
        pal = np.ones((1, 10, 10), dtype='uint8')
        pal[0, 0, 0] = 0
        path = self.raster(pal, nodata=0, palette={0: (0, 0, 0, 0), 1: (50, 100, 150, 255)})
        image, _ = self.background(path, (0, 0, 10, 10))
        self.assertEqual(tuple(image.get_array()[5, 5]), (50, 100, 150, 255))
        self.assertEqual(image.get_array()[0, 0, 3], 0)

    def test_float32_and_nonfinite_nodata(self):
        data = np.arange(100, dtype='float32').reshape(1, 10, 10)
        data[0, 0, 0] = np.nan
        path = self.raster(data, nodata=np.nan)
        image, _ = self.background(path, (0, 0, 10, 10))
        rgba = image.get_array()
        self.assertEqual(rgba.dtype, np.float32)
        self.assertTrue(np.isfinite(rgba).all())
        self.assertEqual(rgba[0, 0, 3], 0)
        self.assertEqual(rgba[-1, -1, 0], 1)

    def test_reprojection_landmark_matches_target_coordinates(self):
        data = np.zeros((3, 100, 100), dtype='uint8')
        data[:, 48:53, 48:53] = 255
        transform = from_bounds(14.99, 58.99, 15.01, 59.01, 100, 100)
        path = self.raster(data, crs=4326, transform=transform)
        bounds = a.raster_map_bounds(path, a.Settings())
        image, timer = self.background(path, bounds)
        rgba = image.get_array()
        weights = rgba[..., 0].astype('float32')
        row = np.sum(weights*np.arange(weights.shape[0])[:, None])/weights.sum()
        col = np.sum(weights*np.arange(weights.shape[1])[None, :])/weights.sum()
        extent = image.get_extent()
        x = extent[0]+(col+.5)*(extent[1]-extent[0])/rgba.shape[1]
        y = extent[3]-(row+.5)*(extent[3]-extent[2])/rgba.shape[0]
        lon, lat = transform*(50.5, 50.5)
        expected = a.Transformer.from_crs(4326, 3006, always_xy=True).transform(lon, lat)
        pixel_m = max((extent[1]-extent[0])/rgba.shape[1], (extent[3]-extent[2])/rgba.shape[0])
        self.assertLess(np.linalg.norm(np.array([x, y])-expected), pixel_m*1.2)
        self.assertTrue(timer.raster_info['reprojected'])
        self.assertLessEqual(max(timer.raster_info['effective_dpi']), 200.0001)
        self.assertGreater(timer.background_seconds['resample'], 0)

    def test_downsampling_preserves_landmark_center(self):
        data = np.zeros((3, 600, 600), dtype='uint8')
        data[:, 294:306, 294:306] = 255
        path = self.raster(data)
        image, timer = self.background(path, (0, 0, 600, 600))
        weights = image.get_array()[..., 0].astype('float32')
        row = np.sum(weights*np.arange(200)[:, None])/weights.sum()
        col = np.sum(weights*np.arange(200)[None, :])/weights.sum()
        np.testing.assert_allclose([(col+.5)*3, 600-(row+.5)*3], [300, 300], atol=.01)
        self.assertEqual(timer.raster_info['processed_pixels'], [200, 200])

    def test_background_cap_validation_and_reprojection(self):
        for invalid in (0, -1, float('nan'), float('inf')):
            with self.assertRaisesRegex(ValueError, 'background_max_dpi'):
                a.Settings(background_max_dpi=invalid).validate()
        path = self.raster(np.full((3, 400, 400), 150, dtype='uint8'), crs=4326,
                           transform=from_bounds(14.99, 58.99, 15.01, 59.01, 400, 400))
        bounds = a.raster_map_bounds(path, a.Settings())
        for cap in (200, 300):
            _, timer = self.background(path, bounds,
                                      a.Settings(width_mm=25.4, height_mm=25.4, background_max_dpi=cap))
            self.assertTrue(timer.raster_info['reprojected'])
            self.assertLessEqual(max(timer.raster_info['effective_dpi']), cap+.001)
            self.assertGreater(min(timer.raster_info['effective_dpi']), cap-3)

    def test_no_overlap_uses_transparent_single_pixel(self):
        path = self.raster(np.ones((3, 10, 10), dtype='uint8'))
        image, timer = self.background(path, (100, 100, 200, 200))
        self.assertEqual(image.get_array().shape, (1, 1, 4))
        self.assertEqual(image.get_array()[0, 0, 3], 0)
        self.assertEqual(timer.raster_info['read_window_pixels'], [0, 0])

    def test_reprojected_alpha_palette_and_uint16(self):
        transform = from_bounds(14.99, 58.99, 15.01, 59.01, 40, 40)
        for kind in ('rgba', 'palette', 'uint16'):
            if kind == 'rgba':
                data = np.full((4, 40, 40), 128, dtype='uint8')
                data[3, 10:30, 10:30] = 0
                kwargs = {}
            elif kind == 'palette':
                data = np.ones((1, 40, 40), dtype='uint8')
                data[:, 10:30, 10:30] = 0
                kwargs = dict(nodata=0, palette={0: (0, 0, 0, 0), 1: (50, 100, 150, 255)})
            else:
                data = (np.arange(1600, dtype='uint16').reshape(1, 40, 40)+1000)
                data[:, 10:30, 10:30] = 0
                kwargs = dict(nodata=0)
            path = self.raster(data, crs=4326, transform=transform, **kwargs)
            bounds = a.raster_map_bounds(path, a.Settings())
            image, timer = self.background(path, bounds)
            rgba = image.get_array()
            self.assertEqual(rgba[rgba.shape[0]//2, rgba.shape[1]//2, 3], 0)
            self.assertTrue(timer.raster_info['reprojected'])
            if kind == 'rgba':
                self.assertIn(128, np.unique(rgba[..., 3]))
            elif kind == 'palette':
                visible = rgba[..., 3] > 0
                self.assertTrue(np.all(rgba[visible, :3] == [50, 100, 150]))
            else:
                self.assertEqual(rgba.dtype, np.float32)
                self.assertTrue(np.isfinite(rgba).all())


if __name__ == '__main__':
    unittest.main()
