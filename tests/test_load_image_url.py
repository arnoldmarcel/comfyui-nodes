from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import importlib.util
import io
import json
import math
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock

from aiohttp import web
from aiohttp.test_utils import make_mocked_request
import numpy as np
from PIL import Image
import torch

REPO_ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
PLUGIN_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))

if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

import folder_paths  # noqa: E402


def _load_plugin_package():
    pkg_name = "comfyui_load_image_url_pkg"
    if pkg_name in sys.modules:
        return sys.modules[pkg_name]
    init_path = os.path.join(PLUGIN_DIR, "__init__.py")
    spec = importlib.util.spec_from_file_location(
        pkg_name,
        init_path,
        submodule_search_locations=[PLUGIN_DIR],
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[pkg_name] = module
    spec.loader.exec_module(module)
    return module


plugin_pkg = _load_plugin_package()
storage = sys.modules["comfyui_load_image_url_pkg.storage"]
loader = sys.modules["comfyui_load_image_url_pkg.loader"]
nodes_mod = sys.modules["comfyui_load_image_url_pkg.nodes"]
routes_mod = sys.modules["comfyui_load_image_url_pkg.routes"]
LoadImageURL = nodes_mod.LoadImageURL


def _make_rgb_png(size=(16, 12), color=(255, 0, 0)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_rgba_png(size=(10, 8), color=(0, 255, 0, 64)) -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", size, color).save(buf, format="PNG")
    return buf.getvalue()


def _make_exif_rotated_jpeg() -> bytes:
    # 20x10 landscape with EXIF Orientation=6 (90 deg CW -> 10x20 portrait)
    img = Image.new("RGB", (20, 10), (10, 20, 30))
    exif = img.getexif()
    exif[274] = 6
    buf = io.BytesIO()
    img.save(buf, format="JPEG", exif=exif)
    return buf.getvalue()


def _make_static_webp() -> bytes:
    buf = io.BytesIO()
    Image.new("RGBA", (12, 14), (100, 150, 200, 128)).save(buf, format="WEBP")
    return buf.getvalue()


def _make_animated_webp() -> bytes:
    f1 = Image.new("RGB", (12, 10), (255, 0, 0))
    f2 = Image.new("RGB", (12, 10), (0, 0, 255))
    buf = io.BytesIO()
    f1.save(buf, format="WEBP", save_all=True, append_images=[f2], duration=100, loop=0)
    return buf.getvalue()


def _make_avif() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (14, 16), (40, 80, 120)).save(buf, format="AVIF")
    return buf.getvalue()


def _make_tiff() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (18, 12), (200, 100, 50)).save(buf, format="TIFF")
    return buf.getvalue()


def _make_cmyk_jpeg() -> bytes:
    buf = io.BytesIO()
    Image.new("CMYK", (16, 16), (0, 255, 255, 0)).save(buf, format="JPEG")
    return buf.getvalue()


def _make_i16_png() -> bytes:
    arr = np.full((8, 12), 32768, dtype=np.uint16)
    img = Image.fromarray(arr, mode="I;16")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _make_palette_transparent_png() -> bytes:
    img = Image.new("P", (10, 10), 0)
    img.putpalette([255, 0, 0, 0, 255, 0] + [0] * (254 * 3))
    buf = io.BytesIO()
    img.save(buf, format="PNG", transparency=0)
    return buf.getvalue()


def _make_svg() -> bytes:
    return (
        b'<?xml version="1.0" encoding="UTF-8"?>'
        b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
        b'<rect width="64" height="64" fill="#3366cc"/>'
        b"</svg>"
    )


def _make_heic_via_sips() -> bytes | None:
    if sys.platform != "darwin" or not os.path.exists("/usr/bin/sips"):
        return None
    with tempfile.TemporaryDirectory(prefix="test_heic_") as tmpdir:
        in_path = os.path.join(tmpdir, "src.png")
        out_path = os.path.join(tmpdir, "out.heic")
        with open(in_path, "wb") as f:
            f.write(_make_rgb_png((16, 12), (120, 60, 240)))
        proc = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "heic", in_path, "--out", out_path],
            capture_output=True,
            timeout=20,
        )
        if proc.returncode != 0 or not os.path.isfile(out_path):
            return None
        with open(out_path, "rb") as f:
            return f.read()


class _FixtureHTTPServer:
    def __init__(self, routes: dict[str, dict]):
        self.routes = routes
        server_ref = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format, *args):
                pass

            def _serve(self, send_body: bool):
                entry = server_ref.routes.get(self.path)
                if entry is None:
                    self.send_response(404)
                    self.end_headers()
                    return
                if not send_body and entry.get("reject_head"):
                    self.send_response(405)
                    self.end_headers()
                    return

                data = entry["data"]
                headers = entry.get("headers", {})
                is_range = send_body and self.headers.get("Range") == "bytes=0-0"

                self.send_response(206 if is_range else 200)
                self.send_header("Content-Type", entry.get("content_type", "application/octet-stream"))
                for k, v in headers.items():
                    self.send_header(k, v)
                if is_range:
                    self.send_header("Content-Range", f"bytes 0-0/{len(data)}")
                    self.send_header("Content-Length", "1")
                elif "Content-Length" not in headers and not entry.get("omit_content_length"):
                    self.send_header("Content-Length", str(len(data)))
                self.end_headers()

                if send_body:
                    self.wfile.write(data[:1] if is_range else data)

            def do_HEAD(self):
                self._serve(send_body=False)

            def do_GET(self):
                self._serve(send_body=True)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self):
        self.thread.start()
        return self

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()
        self.thread.join(timeout=5)


class TestStorage(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix="comfy_url_input_")
        self.patcher = mock.patch.object(folder_paths, "get_input_directory", return_value=self.tmpdir.name)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmpdir.cleanup()

    def test_append_only_monotonic_timestamp_and_no_duplicates(self):
        e1, added1 = storage.add_url("https://example.org/z_last_alpha.jpg")
        e2, added2 = storage.add_url("https://example.org/a_first_alpha.png")
        e3, added3 = storage.add_url("https://example.org/m_mid_alpha.webp")
        e_dup, added_dup = storage.add_url("  https://example.org/a_first_alpha.png  ")

        self.assertTrue(added1)
        self.assertTrue(added2)
        self.assertTrue(added3)
        self.assertFalse(added_dup)
        self.assertEqual(e_dup, e2)

        # Must be ordered strictly by timestamp (insertion order), NOT alphabetically
        urls = storage.get_urls_ordered()
        self.assertEqual(
            urls,
            [
                "https://example.org/z_last_alpha.jpg",
                "https://example.org/a_first_alpha.png",
                "https://example.org/m_mid_alpha.webp",
            ],
        )

        # Verify file contents in input dir: only url_images.json, no image files
        files = os.listdir(self.tmpdir.name)
        self.assertEqual(files, [storage.JSON_FILENAME])
        with open(os.path.join(self.tmpdir.name, storage.JSON_FILENAME), "r", encoding="utf-8") as f:
            raw = json.load(f)
        self.assertEqual(len(raw), 3)
        self.assertEqual([r["url"] for r in raw], urls)
        self.assertLess(raw[0]["timestamp"], raw[1]["timestamp"])
        self.assertLess(raw[1]["timestamp"], raw[2]["timestamp"])

    def test_out_of_order_timestamps_sorted_by_timestamp_not_filename(self):
        path = storage.get_storage_path()
        manual_data = [
            {"url": "https://example.org/a_newer.jpg", "timestamp": "2026-12-11T12:00:05.000000+00:00"},
            {"url": "https://example.org/z_oldest.jpg", "timestamp": "2026-12-11T12:00:01.000000+00:00"},
            {"url": "https://example.org/m_middle.jpg", "timestamp": "2026-12-11T12:00:03.000000+00:00"},
        ]
        with open(path, "w", encoding="utf-8") as f:
            json.dump(manual_data, f)

        self.assertEqual(
            storage.get_urls_ordered(),
            [
                "https://example.org/z_oldest.jpg",
                "https://example.org/m_middle.jpg",
                "https://example.org/a_newer.jpg",
            ],
        )

    def test_invalid_urls_rejected(self):
        for bad in ["", "   ", "ftp://example.org/a.jpg", "file:///etc/passwd", "not-a-url", "https://"]:
            with self.assertRaises(ValueError):
                storage.validate_image_url(bad)


class TestLoaderAndNode(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.heic_bytes = _make_heic_via_sips()
        cls.routes = {
            "/rgb.png": {"data": _make_rgb_png(), "content_type": "image/png", "headers": {"ETag": '"v1"'}},
            "/rgba.png": {"data": _make_rgba_png(), "content_type": "image/png", "headers": {"ETag": '"rgba1"'}},
            "/exif.jpg": {"data": _make_exif_rotated_jpeg(), "content_type": "image/jpeg", "headers": {"Last-Modified": "Wed, 21 Oct 2015 07:28:00 GMT"}},
            "/static.webp": {"data": _make_static_webp(), "content_type": "image/webp"},
            "/anim.webp": {"data": _make_animated_webp(), "content_type": "image/webp"},
            "/sample.avif": {"data": _make_avif(), "content_type": "image/avif"},
            "/sample.tiff": {"data": _make_tiff(), "content_type": "image/tiff"},
            "/cmyk.jpg": {"data": _make_cmyk_jpeg(), "content_type": "image/jpeg"},
            "/i16.png": {"data": _make_i16_png(), "content_type": "image/png"},
            "/palette.png": {"data": _make_palette_transparent_png(), "content_type": "image/png"},
            "/vector.svg": {"data": _make_svg(), "content_type": "image/svg+xml"},
            "/no_head.png": {
                "data": _make_rgb_png(),
                "content_type": "image/png",
                "reject_head": True,
                "headers": {"ETag": '"range-v1"'},
            },
            "/no_validators.png": {
                "data": _make_rgb_png(),
                "content_type": "image/png",
                "omit_content_length": True,
            },
        }
        if cls.heic_bytes is not None:
            cls.routes["/photo.heic"] = {"data": cls.heic_bytes, "content_type": "image/heic"}

        cls.server = _FixtureHTTPServer(cls.routes).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix="comfy_url_node_")
        self.patcher = mock.patch.object(folder_paths, "get_input_directory", return_value=self.tmpdir.name)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmpdir.cleanup()

    def test_load_rgb_and_rgba_png(self):
        node = LoadImageURL()
        rgb_url = f"{self.server.base_url}/rgb.png"
        img, mask = node.load_image(rgb_url)
        self.assertEqual(tuple(img.shape), (1, 12, 16, 3))
        self.assertEqual(tuple(mask.shape), (1, 64, 64))
        self.assertAlmostEqual(float(img[0, 0, 0, 0]), 1.0, places=3)
        self.assertAlmostEqual(float(img[0, 0, 0, 1]), 0.0, places=3)

        rgba_url = f"{self.server.base_url}/rgba.png"
        img_a, mask_a = node.load_image(rgba_url)
        self.assertEqual(tuple(img_a.shape), (1, 8, 10, 3))
        self.assertEqual(tuple(mask_a.shape), (1, 8, 10))
        expected_mask = 1.0 - (64.0 / 255.0)
        self.assertAlmostEqual(float(mask_a[0, 0, 0]), expected_mask, places=2)

        # Ensure URLs were persisted in url_images.json and NO image files exist in input/
        self.assertEqual(os.listdir(self.tmpdir.name), [storage.JSON_FILENAME])
        self.assertEqual(storage.get_urls_ordered(), [rgb_url, rgba_url])

    def test_exif_rotation_and_formats(self):
        node = LoadImageURL()

        # EXIF Orientation=6 swaps 20x10 -> 10x20 (H=20, W=10)
        img, _ = node.load_image(f"{self.server.base_url}/exif.jpg")
        self.assertEqual(tuple(img.shape), (1, 20, 10, 3))

        # Static WebP with alpha
        img, mask = node.load_image(f"{self.server.base_url}/static.webp")
        self.assertEqual(tuple(img.shape), (1, 14, 12, 3))
        self.assertEqual(tuple(mask.shape), (1, 14, 12))

        # Animated WebP (2 frames)
        img, mask = node.load_image(f"{self.server.base_url}/anim.webp")
        self.assertEqual(tuple(img.shape), (2, 10, 12, 3))
        self.assertEqual(tuple(mask.shape), (2, 64, 64))

        # AVIF, TIFF, CMYK JPEG
        img, _ = node.load_image(f"{self.server.base_url}/sample.avif")
        self.assertEqual(tuple(img.shape), (1, 16, 14, 3))

        img, _ = node.load_image(f"{self.server.base_url}/sample.tiff")
        self.assertEqual(tuple(img.shape), (1, 12, 18, 3))

        img, _ = node.load_image(f"{self.server.base_url}/cmyk.jpg")
        self.assertEqual(tuple(img.shape), (1, 16, 16, 3))

        # 16-bit grayscale PNG (should scale ~0.5, not clip to 1.0)
        img, _ = node.load_image(f"{self.server.base_url}/i16.png")
        self.assertEqual(tuple(img.shape), (1, 8, 12, 3))
        val = float(img[0, 0, 0, 0])
        self.assertGreater(val, 0.45)
        self.assertLess(val, 0.55)

        # Palette PNG with transparency
        img, mask = node.load_image(f"{self.server.base_url}/palette.png")
        self.assertEqual(tuple(img.shape), (1, 10, 10, 3))
        self.assertEqual(tuple(mask.shape), (1, 10, 10))
        self.assertAlmostEqual(float(mask[0, 0, 0]), 1.0, places=2)

    def test_svg_conversion(self):
        node = LoadImageURL()
        img, _ = node.load_image(f"{self.server.base_url}/vector.svg")
        self.assertEqual(img.ndim, 4)
        self.assertEqual(img.shape[0], 1)
        self.assertEqual(img.shape[3], 3)
        self.assertGreater(img.shape[1], 0)
        self.assertGreater(img.shape[2], 0)

    def test_heic_conversion_on_macos(self):
        if sys.platform != "darwin":
            self.skipTest("HEIC sips test only runs on macOS")
        self.assertIsNotNone(self.heic_bytes, "Failed to create HEIC fixture via macOS sips")
        node = LoadImageURL()
        img, _ = node.load_image(f"{self.server.base_url}/photo.heic")
        self.assertEqual(tuple(img.shape), (1, 12, 16, 3))

    def test_is_changed_head_etag_and_range_fallback(self):
        rgb_url = f"{self.server.base_url}/rgb.png"
        t1 = LoadImageURL.IS_CHANGED(rgb_url)
        t2 = LoadImageURL.IS_CHANGED(rgb_url)
        self.assertEqual(t1, t2)
        self.assertIn('etag="v1"', t1)

        # Simulate remote image update (ETag changes)
        self.routes["/rgb.png"]["headers"]["ETag"] = '"v2"'
        try:
            t3 = LoadImageURL.IS_CHANGED(rgb_url)
            self.assertNotEqual(t1, t3)
            self.assertIn('etag="v2"', t3)
        finally:
            self.routes["/rgb.png"]["headers"]["ETag"] = '"v1"'

        # HEAD 405 -> Range GET fallback picks up ETag
        no_head_url = f"{self.server.base_url}/no_head.png"
        t_range = LoadImageURL.IS_CHANGED(no_head_url)
        self.assertIn('etag="range-v1"', t_range)

        # No validator headers -> returns NaN so ComfyUI reloads
        no_val_url = f"{self.server.base_url}/no_validators.png"
        t_nan = LoadImageURL.IS_CHANGED(no_val_url)
        self.assertTrue(isinstance(t_nan, float) and math.isnan(t_nan))

    def test_validate_inputs_and_input_types_order(self):
        self.assertTrue(LoadImageURL.VALIDATE_INPUTS("https://example.org/test.jpg"))
        self.assertIsInstance(LoadImageURL.VALIDATE_INPUTS("file:///tmp/test.jpg"), str)
        self.assertIsInstance(LoadImageURL.VALIDATE_INPUTS(""), str)

        u1 = f"{self.server.base_url}/z_first.png"
        u2 = f"{self.server.base_url}/a_second.png"
        storage.add_url(u1)
        storage.add_url(u2)
        input_types = LoadImageURL.INPUT_TYPES()
        self.assertEqual(input_types["required"]["image_url"][0], [u1, u2])


class TestRoutes(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.routes = {
            "/sample.tiff": {"data": _make_tiff(), "content_type": "image/tiff"},
            "/vector.svg": {"data": _make_svg(), "content_type": "image/svg+xml"},
        }
        cls.server = _FixtureHTTPServer(cls.routes).start()

    @classmethod
    def tearDownClass(cls):
        cls.server.stop()

    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory(prefix="comfy_url_routes_")
        self.patcher = mock.patch.object(folder_paths, "get_input_directory", return_value=self.tmpdir.name)
        self.patcher.start()

    def tearDown(self):
        self.patcher.stop()
        self.tmpdir.cleanup()

    async def test_add_list_and_duplicate_routes(self):
        url1 = f"{self.server.base_url}/z_one.tiff"
        url2 = f"{self.server.base_url}/a_two.tiff"

        async def _post_add(payload):
            req = make_mocked_request("POST", "/load_image_url/add")
            req.json = mock.AsyncMock(return_value=payload)
            return await routes_mod.handle_add(req)

        r1 = await _post_add({"url": url1})
        self.assertEqual(r1.status, 200)
        d1 = json.loads(r1.text)
        self.assertTrue(d1["added"])
        self.assertFalse(d1["duplicate"])

        r2 = await _post_add({"url": url2})
        d2 = json.loads(r2.text)
        self.assertTrue(d2["added"])
        self.assertEqual([e["url"] for e in d2["entries"]], [url1, url2])

        # Duplicate should not append
        r_dup = await _post_add({"url": url1})
        d_dup = json.loads(r_dup.text)
        self.assertFalse(d_dup["added"])
        self.assertTrue(d_dup["duplicate"])
        self.assertEqual([e["url"] for e in d_dup["entries"]], [url1, url2])

        # Invalid URL returns 400
        r_bad = await _post_add({"url": "ftp://invalid.local/img.png"})
        self.assertEqual(r_bad.status, 400)

        # List route returns entries in timestamp order
        req_list = make_mocked_request("GET", "/load_image_url/list")
        r_list = await routes_mod.handle_list(req_list)
        self.assertEqual(r_list.status, 200)
        d_list = json.loads(r_list.text)
        self.assertEqual([e["url"] for e in d_list["entries"]], [url1, url2])

    async def test_preview_route_converts_tiff_and_svg_to_png(self):
        for path in ("/sample.tiff", "/vector.svg"):
            target = f"{self.server.base_url}{path}"
            req = make_mocked_request("GET", f"/load_image_url/preview?url={target}")
            resp = await routes_mod.handle_preview(req)
            self.assertEqual(resp.status, 200)
            self.assertEqual(resp.content_type, "image/png")
            # Verify valid PNG signature and Pillow readability
            self.assertTrue(resp.body.startswith(b"\x89PNG\r\n\x1a\n"))
            with Image.open(io.BytesIO(resp.body)) as img:
                self.assertEqual(img.format, "PNG")
                self.assertGreater(img.size[0], 0)

        # Invalid URL returns 400
        req_bad = make_mocked_request("GET", "/load_image_url/preview?url=file:///etc/passwd")
        resp_bad = await routes_mod.handle_preview(req_bad)
        self.assertEqual(resp_bad.status, 400)


class TestLinuxFallbacks(unittest.TestCase):
    def test_svg_linux_rsvg_resvg_imagemagick_and_missing(self):
        png_bytes = _make_rgb_png((10, 10), (10, 200, 30))
        svg_bytes = _make_svg()

        # 1) rsvg-convert on Linux
        fake_proc = mock.Mock(returncode=0, stdout=png_bytes, stderr=b"")
        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.dict(sys.modules, {"cairosvg": None}), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/rsvg-convert" if name == "rsvg-convert" else None), \
             mock.patch.object(loader.subprocess, "run", return_value=fake_proc) as mock_run:
            out = loader._convert_svg_to_png_bytes(svg_bytes)
            self.assertEqual(out, png_bytes)
            self.assertEqual(mock_run.call_args[0][0], ["/usr/bin/rsvg-convert", "-f", "png"])

        # 2) resvg on Linux
        def _fake_resvg(cmd, **kwargs):
            with open(cmd[2], "wb") as f:
                f.write(png_bytes)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.dict(sys.modules, {"cairosvg": None}), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/resvg" if name == "resvg" else None), \
             mock.patch.object(loader.subprocess, "run", side_effect=_fake_resvg):
            out = loader._convert_svg_to_png_bytes(svg_bytes)
            self.assertEqual(out, png_bytes)

        # 3) ImageMagick 'convert' on Linux
        def _fake_im(cmd, **kwargs):
            out_path = cmd[2].removeprefix("png:")
            with open(out_path, "wb") as f:
                f.write(png_bytes)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.dict(sys.modules, {"cairosvg": None}), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/convert" if name == "convert" else None), \
             mock.patch.object(loader.subprocess, "run", side_effect=_fake_im):
            out = loader._convert_svg_to_png_bytes(svg_bytes)
            self.assertEqual(out, png_bytes)

        # 4) No SVG backend on Linux -> helpful Linux error message
        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.dict(sys.modules, {"cairosvg": None}), \
             mock.patch.object(loader.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                loader._convert_svg_to_png_bytes(svg_bytes)
            self.assertIn("librsvg2-bin", str(ctx.exception))

    def test_heic_linux_heif_convert_imagemagick_and_missing(self):
        png_bytes = _make_rgb_png((12, 10), (50, 100, 150))
        fake_heic = b"\x00\x00\x00\x18ftypheic\x00\x00\x00\x00"

        # 1) heif-convert on Linux
        def _fake_heif_convert(cmd, **kwargs):
            with open(cmd[2], "wb") as f:
                f.write(png_bytes)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/heif-convert" if name == "heif-convert" else None), \
             mock.patch.object(loader.subprocess, "run", side_effect=_fake_heif_convert):
            out = loader._convert_heic_to_png_bytes(fake_heic)
            self.assertEqual(out, png_bytes)

        # 2) ImageMagick 'convert' on Linux
        def _fake_im(cmd, **kwargs):
            out_path = cmd[2].removeprefix("png:")
            with open(out_path, "wb") as f:
                f.write(png_bytes)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/convert" if name == "convert" else None), \
             mock.patch.object(loader.subprocess, "run", side_effect=_fake_im):
            out = loader._convert_heic_to_png_bytes(fake_heic)
            self.assertEqual(out, png_bytes)

        # 3) No HEIC backend on Linux -> helpful Linux error message
        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.object(loader.shutil, "which", return_value=None):
            with self.assertRaises(RuntimeError) as ctx:
                loader._convert_heic_to_png_bytes(fake_heic)
            self.assertIn("pillow-heif", str(ctx.exception))

    def test_generic_pillow_failure_falls_back_to_imagemagick_on_linux(self):
        png_bytes = _make_rgb_png((14, 12), (20, 40, 60))

        def _fake_im(cmd, **kwargs):
            out_path = cmd[2].removeprefix("png:")
            with open(out_path, "wb") as f:
                f.write(png_bytes)
            return mock.Mock(returncode=0, stdout=b"", stderr=b"")

        with mock.patch.object(loader.sys, "platform", "linux"), \
             mock.patch.object(loader, "_decode_with_pyav", side_effect=RuntimeError("pyav fail")), \
             mock.patch.object(loader.shutil, "which", side_effect=lambda name: "/usr/bin/magick" if name == "magick" else None), \
             mock.patch.object(loader.subprocess, "run", side_effect=_fake_im):
            img, mask = loader.decode_image_bytes_to_tensors(b"not-a-pil-format", url="https://example.org/file.exr")
            self.assertEqual(tuple(img.shape), (1, 12, 14, 3))
            self.assertEqual(tuple(mask.shape), (1, 64, 64))


if __name__ == "__main__":
    unittest.main()
