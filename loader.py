import io
import os
import shutil
import subprocess
import sys
import tempfile
import urllib.error
import urllib.request
from urllib.parse import urlparse

import numpy as np
from PIL import Image, ImageOps, ImageSequence
import torch

import comfy.model_management
import node_helpers

from .storage import validate_image_url

USER_AGENT = "Mozilla/5.0 (compatible; ComfyUI-LoadImageURL/1.0)"
ACCEPT_HEADER = "image/avif,image/webp,image/png,image/jpeg,image/*,*/*;q=0.8"
FETCH_TIMEOUT = 30
HEAD_TIMEOUT = 10
MAX_IMAGE_BYTES = 100 * 1024 * 1024

_HEIC_BRANDS = (b"heic", b"heix", b"hevc", b"hevx", b"heim", b"heis", b"mif1", b"msf1")


def _build_request(url: str, method: str = "GET", extra_headers: dict[str, str] | None = None) -> urllib.request.Request:
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": ACCEPT_HEADER,
    }
    if extra_headers:
        headers.update(extra_headers)
    return urllib.request.Request(url, headers=headers, method=method)


def _extract_cache_token_from_headers(url: str, headers) -> str | float:
    etag = (headers.get("ETag") or "").strip()
    last_modified = (headers.get("Last-Modified") or "").strip()
    if etag or last_modified:
        return f"{url}|etag={etag}|lm={last_modified}"

    content_range = (headers.get("Content-Range") or "").strip()
    if "/" in content_range:
        total_len = content_range.rsplit("/", 1)[-1].strip()
        if total_len and total_len != "*":
            return f"{url}|cl={total_len}"

    content_length = (headers.get("Content-Length") or "").strip()
    if content_length:
        return f"{url}|cl={content_length}"

    return float("nan")


def get_remote_cache_token(url: str) -> str | float:
    cleaned = validate_image_url(url)
    try:
        req = _build_request(cleaned, method="HEAD")
        with urllib.request.urlopen(req, timeout=HEAD_TIMEOUT) as resp:
            return _extract_cache_token_from_headers(cleaned, resp.headers)
    except urllib.error.HTTPError as exc:
        if exc.code in (405, 501):
            try:
                range_req = _build_request(cleaned, method="GET", extra_headers={"Range": "bytes=0-0"})
                with urllib.request.urlopen(range_req, timeout=HEAD_TIMEOUT) as resp:
                    return _extract_cache_token_from_headers(cleaned, resp.headers)
            except (urllib.error.URLError, TimeoutError, OSError):
                return float("nan")
        return float("nan")
    except (urllib.error.URLError, TimeoutError, OSError):
        return float("nan")


def fetch_url_bytes(url: str) -> tuple[bytes, str]:
    cleaned = validate_image_url(url)
    req = _build_request(cleaned, method="GET")
    try:
        with urllib.request.urlopen(req, timeout=FETCH_TIMEOUT) as resp:
            content_type = (resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_IMAGE_BYTES:
                    raise RuntimeError(f"Remote image exceeds maximum allowed size ({MAX_IMAGE_BYTES} bytes): {cleaned}")
                chunks.append(chunk)
            data = b"".join(chunks)
            if not data:
                raise RuntimeError(f"Remote URL returned empty response: {cleaned}")
            return (data, content_type)
    except urllib.error.HTTPError as exc:
        raise RuntimeError(f"HTTP {exc.code} while fetching image URL: {cleaned}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"Failed to fetch image URL ({exc.reason}): {cleaned}") from exc
    except TimeoutError as exc:
        raise RuntimeError(f"Timed out while fetching image URL: {cleaned}") from exc


def _url_suffix(url: str) -> str:
    if not url:
        return ""
    path = urlparse(url).path.lower()
    _, ext = os.path.splitext(path)
    return ext


def _is_svg(raw_bytes: bytes, content_type: str, url: str) -> bool:
    if content_type == "image/svg+xml" or _url_suffix(url) == ".svg":
        return True
    head = raw_bytes[:512].lstrip().lower()
    if head.startswith(b"<svg"):
        return True
    if head.startswith(b"<?xml") and b"<svg" in raw_bytes[:4096].lower():
        return True
    return False


def _is_heic_heif(raw_bytes: bytes, content_type: str, url: str) -> bool:
    if content_type in ("image/heic", "image/heif", "image/heic-sequence", "image/heif-sequence"):
        return True
    if _url_suffix(url) in (".heic", ".heif"):
        return True
    if len(raw_bytes) >= 12 and raw_bytes[4:8] == b"ftyp":
        brand = raw_bytes[8:12].lower()
        if brand in _HEIC_BRANDS:
            return True
    return False


def _find_imagemagick_binary() -> str | None:
    return shutil.which("magick") or shutil.which("convert")


def _convert_with_imagemagick_to_png_bytes(raw_bytes: bytes, suffix: str = ".img") -> bytes:
    im_bin = _find_imagemagick_binary()
    if not im_bin:
        raise RuntimeError("ImageMagick ('magick' or 'convert') is not installed.")
    with tempfile.TemporaryDirectory(prefix="comfy_url_im_") as tmpdir:
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        in_path = os.path.join(tmpdir, f"input{safe_suffix}")
        out_path = os.path.join(tmpdir, "output.png")
        with open(in_path, "wb") as f:
            f.write(raw_bytes)
        proc = subprocess.run(
            [im_bin, f"{in_path}[0]", f"png:{out_path}"],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not os.path.isfile(out_path):
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"ImageMagick failed to convert image to PNG: {stderr}")
        with open(out_path, "rb") as f:
            return f.read()


def _convert_svg_to_png_bytes(raw_bytes: bytes) -> bytes:
    try:
        import cairosvg
        return cairosvg.svg2png(bytestring=raw_bytes)
    except ImportError:
        pass

    rsvg = shutil.which("rsvg-convert")
    if rsvg:
        proc = subprocess.run([rsvg, "-f", "png"], input=raw_bytes, capture_output=True, timeout=30)
        if proc.returncode == 0 and proc.stdout:
            return proc.stdout

    resvg = shutil.which("resvg")
    if resvg:
        with tempfile.TemporaryDirectory(prefix="comfy_url_resvg_") as tmpdir:
            in_path = os.path.join(tmpdir, "input.svg")
            out_path = os.path.join(tmpdir, "output.png")
            with open(in_path, "wb") as f:
                f.write(raw_bytes)
            proc = subprocess.run([resvg, in_path, out_path], capture_output=True, timeout=30)
            if proc.returncode == 0 and os.path.isfile(out_path):
                with open(out_path, "rb") as f:
                    return f.read()

    inkscape = shutil.which("inkscape")
    if inkscape:
        with tempfile.TemporaryDirectory(prefix="comfy_url_inkscape_") as tmpdir:
            in_path = os.path.join(tmpdir, "input.svg")
            out_path = os.path.join(tmpdir, "output.png")
            with open(in_path, "wb") as f:
                f.write(raw_bytes)
            proc = subprocess.run(
                [inkscape, "--export-type=png", f"--export-filename={out_path}", in_path],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode == 0 and os.path.isfile(out_path):
                with open(out_path, "rb") as f:
                    return f.read()

    if _find_imagemagick_binary():
        try:
            return _convert_with_imagemagick_to_png_bytes(raw_bytes, suffix=".svg")
        except Exception:
            pass

    if sys.platform == "darwin" and os.path.exists("/usr/bin/qlmanage"):
        with tempfile.TemporaryDirectory(prefix="comfy_url_svg_") as tmpdir:
            in_path = os.path.join(tmpdir, "input.svg")
            with open(in_path, "wb") as f:
                f.write(raw_bytes)
            proc = subprocess.run(
                ["/usr/bin/qlmanage", "-t", "-s", "2048", "-o", tmpdir, in_path],
                capture_output=True,
                timeout=30,
            )
            out_path = os.path.join(tmpdir, "input.svg.png")
            if proc.returncode == 0 and os.path.isfile(out_path):
                with open(out_path, "rb") as f:
                    return f.read()

    raise RuntimeError(
        "Unable to convert SVG image to PNG. On Linux, install 'librsvg2-bin' (rsvg-convert), "
        "'cairosvg', 'resvg', 'inkscape', or 'imagemagick'."
    )


def _convert_heic_to_png_bytes(raw_bytes: bytes) -> bytes:
    heif_convert = shutil.which("heif-convert")
    if heif_convert:
        with tempfile.TemporaryDirectory(prefix="comfy_url_heif_") as tmpdir:
            in_path = os.path.join(tmpdir, "input.heic")
            out_path = os.path.join(tmpdir, "output.png")
            with open(in_path, "wb") as f:
                f.write(raw_bytes)
            proc = subprocess.run(
                [heif_convert, in_path, out_path],
                capture_output=True,
                timeout=30,
            )
            if proc.returncode == 0 and os.path.isfile(out_path):
                with open(out_path, "rb") as f:
                    return f.read()

    if _find_imagemagick_binary():
        try:
            return _convert_with_imagemagick_to_png_bytes(raw_bytes, suffix=".heic")
        except Exception:
            pass

    if sys.platform == "darwin" and os.path.exists("/usr/bin/sips"):
        return _convert_with_sips_to_png_bytes(raw_bytes, suffix=".heic")

    raise RuntimeError(
        "Unable to convert HEIC/HEIF image to PNG. On Linux, install 'pillow-heif' "
        "(pip install pillow-heif), 'libheif-examples' (heif-convert), or 'imagemagick'."
    )


def _convert_with_sips_to_png_bytes(raw_bytes: bytes, suffix: str = ".img") -> bytes:
    if sys.platform != "darwin" or not os.path.exists("/usr/bin/sips"):
        raise RuntimeError("macOS 'sips' is not available to convert this image format.")
    with tempfile.TemporaryDirectory(prefix="comfy_url_sips_") as tmpdir:
        safe_suffix = suffix if suffix.startswith(".") else f".{suffix}"
        in_path = os.path.join(tmpdir, f"input{safe_suffix}")
        out_path = os.path.join(tmpdir, "output.png")
        with open(in_path, "wb") as f:
            f.write(raw_bytes)
        proc = subprocess.run(
            ["/usr/bin/sips", "-s", "format", "png", in_path, "--out", out_path],
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not os.path.isfile(out_path):
            stderr = proc.stderr.decode("utf-8", errors="replace").strip()
            raise RuntimeError(f"macOS sips failed to convert image to PNG: {stderr}")
        with open(out_path, "rb") as f:
            return f.read()


def _decode_with_pyav(raw_bytes: bytes) -> list[Image.Image]:
    import av

    frames: list[Image.Image] = []
    with av.open(io.BytesIO(raw_bytes)) as container:
        for frame in container.decode(video=0):
            frames.append(frame.to_image())
    if not frames:
        raise RuntimeError("PyAV decoded zero frames from image bytes.")
    return frames


def _normalize_pil_frame(frame: Image.Image) -> Image.Image:
    frame = node_helpers.pillow(ImageOps.exif_transpose, frame)

    if frame.mode in ("I;16", "I;16B", "I;16L", "I;16N"):
        arr = np.array(frame, dtype=np.float32)
        arr = np.clip(arr / 257.0, 0.0, 255.0).astype(np.uint8)
        frame = Image.fromarray(arr, mode="L")
    elif frame.mode == "I":
        arr = np.array(frame, dtype=np.float32)
        max_val = float(arr.max()) if arr.size else 0.0
        scale = 65535.0 if max_val > 255.0 else 255.0
        arr = np.clip((arr / scale) * 255.0, 0.0, 255.0).astype(np.uint8)
        frame = Image.fromarray(arr, mode="L")
    elif frame.mode == "F":
        arr = np.array(frame, dtype=np.float32)
        max_val = float(arr.max()) if arr.size else 0.0
        if max_val <= 1.0:
            arr = arr * 255.0
        arr = np.clip(arr, 0.0, 255.0).astype(np.uint8)
        frame = Image.fromarray(arr, mode="L")

    has_alpha = frame.mode in ("RGBA", "LA", "PA", "RGBa") or (
        frame.mode == "P" and "transparency" in frame.info
    )
    if has_alpha:
        return frame.convert("RGBA")
    return frame.convert("RGB")


def _is_already_compatible_png(img: Image.Image) -> bool:
    if img.format != "PNG":
        return False
    if getattr(img, "n_frames", 1) != 1:
        return False
    if img.mode not in ("RGB", "RGBA"):
        return False
    exif = img.getexif()
    orientation = exif.get(274) if exif else None
    return orientation in (None, 1)


def _roundtrip_png_in_ram(frame: Image.Image) -> Image.Image:
    buf = io.BytesIO()
    frame.save(buf, format="PNG")
    buf.seek(0)
    with Image.open(buf) as reopened:
        return reopened.copy()


def _open_pillow_frames(img: Image.Image) -> list[Image.Image]:
    frames: list[Image.Image] = []
    w, h = None, None
    for frame in ImageSequence.Iterator(img):
        normalized = _normalize_pil_frame(frame)
        if not frames:
            w, h = normalized.size
        if normalized.size != (w, h):
            continue
        frames.append(normalized)
    if not frames:
        raise RuntimeError("Decoded image contained no readable frames.")
    return frames


def _normalize_pyav_frames(raw_bytes: bytes) -> list[Image.Image]:
    av_frames = _decode_with_pyav(raw_bytes)
    frames: list[Image.Image] = []
    w, h = None, None
    for frame in av_frames:
        normalized = _normalize_pil_frame(frame)
        if not frames:
            w, h = normalized.size
        if normalized.size != (w, h):
            continue
        frames.append(_roundtrip_png_in_ram(normalized))
    return frames


def _open_normalized_frames(raw_bytes: bytes, content_type: str = "", url: str = "") -> list[Image.Image]:
    if _is_svg(raw_bytes, content_type, url):
        png_bytes = _convert_svg_to_png_bytes(raw_bytes)
        with node_helpers.pillow(Image.open, io.BytesIO(png_bytes)) as img:
            return _open_pillow_frames(img)

    if _is_heic_heif(raw_bytes, content_type, url):
        try:
            import pillow_heif
            pillow_heif.register_heif_opener()
        except ImportError:
            pass
        try:
            with node_helpers.pillow(Image.open, io.BytesIO(raw_bytes)) as img:
                frames = _open_pillow_frames(img)
                return [_roundtrip_png_in_ram(f) for f in frames]
        except Exception:
            pass
        try:
            return _normalize_pyav_frames(raw_bytes)
        except Exception:
            pass
        png_bytes = _convert_heic_to_png_bytes(raw_bytes)
        with node_helpers.pillow(Image.open, io.BytesIO(png_bytes)) as img:
            return _open_pillow_frames(img)

    try:
        with node_helpers.pillow(Image.open, io.BytesIO(raw_bytes)) as img:
            already_ok = _is_already_compatible_png(img)
            frames = _open_pillow_frames(img)
            if already_ok:
                return frames
            return [_roundtrip_png_in_ram(f) for f in frames]
    except Exception as pil_err:
        try:
            return _normalize_pyav_frames(raw_bytes)
        except Exception:
            pass

        suffix = _url_suffix(url) or ".img"
        if _find_imagemagick_binary():
            try:
                png_bytes = _convert_with_imagemagick_to_png_bytes(raw_bytes, suffix=suffix)
                with node_helpers.pillow(Image.open, io.BytesIO(png_bytes)) as img:
                    return _open_pillow_frames(img)
            except Exception:
                pass

        if sys.platform == "darwin" and os.path.exists("/usr/bin/sips"):
            png_bytes = _convert_with_sips_to_png_bytes(raw_bytes, suffix=suffix)
            with node_helpers.pillow(Image.open, io.BytesIO(png_bytes)) as img:
                return _open_pillow_frames(img)

        raise RuntimeError(f"Unsupported or unreadable image format: {pil_err}") from pil_err


def convert_bytes_to_png_bytes(raw_bytes: bytes, content_type: str = "", url: str = "") -> bytes:
    frames = _open_normalized_frames(raw_bytes, content_type=content_type, url=url)
    buf = io.BytesIO()
    frames[0].save(buf, format="PNG")
    return buf.getvalue()


def decode_image_bytes_to_tensors(
    raw_bytes: bytes,
    content_type: str = "",
    url: str = "",
) -> tuple[torch.Tensor, torch.Tensor]:
    dtype = comfy.model_management.intermediate_dtype()
    device = comfy.model_management.intermediate_device()

    frames = _open_normalized_frames(raw_bytes, content_type=content_type, url=url)

    output_images = []
    output_masks = []
    for frame in frames:
        rgb_image = frame.convert("RGB")
        image_np = np.array(rgb_image, dtype=np.float32) / 255.0
        image_tensor = torch.from_numpy(image_np)[None,]
        if "A" in frame.getbands():
            alpha_np = np.array(frame.getchannel("A"), dtype=np.float32) / 255.0
            mask_tensor = 1.0 - torch.from_numpy(alpha_np)
        else:
            mask_tensor = torch.zeros((64, 64), dtype=torch.float32, device="cpu")
        output_images.append(image_tensor.to(dtype=dtype))
        output_masks.append(mask_tensor.unsqueeze(0).to(dtype=dtype))

    output_image = torch.cat(output_images, dim=0)
    output_mask = torch.cat(output_masks, dim=0)
    return (
        output_image.to(device=device, dtype=dtype),
        output_mask.to(device=device, dtype=dtype),
    )
