# comfyui-nodes

A collection of custom nodes for [ComfyUI](https://github.com/comfyanonymous/ComfyUI). Free to use, modify, and share under the [MIT License](LICENSE).

## Included Nodes

| Node | Class Name | Category | Outputs | Description |
| :--- | :--- | :--- | :--- | :--- |
| [Load Image (URL)](#load-image-url) | `LoadImageURL` | `image` | `IMAGE`, `MASK` | Drop-in replacement for `Load Image` that loads images from HTTP(S) URLs, stores only URLs in `input/url_images.json`, previews directly from the remote server with proxy fallback, and converts formats in RAM. |

---

## Installation

1. Clone this repository into your ComfyUI `custom_nodes` directory:
   ```bash
   cd /path/to/ComfyUI/custom_nodes
   git clone https://github.com/arnoldmarcel/comfyui-nodes.git
   ```
2. Install Python dependencies in ComfyUI's Python environment:
   ```bash
   /path/to/ComfyUI/.venv/bin/pip install -r /path/to/ComfyUI/custom_nodes/comfyui-nodes/requirements.txt
   ```
   (`pillow-heif` ships self-contained manylinux wheels for native in-RAM HEIC/HEIF/AVIF decoding on Linux.)
3. **Optional system packages (Linux)** for SVG and exotic raster formats:
   - **SVG** (pick one):
     - `sudo apt install librsvg2-bin` (`rsvg-convert`, recommended for headless Linux hosts)
     - or `pip install cairosvg` (requires `libcairo2`)
     - or `resvg` / `inkscape` / `imagemagick`
   - **Additional CLI fallbacks**:
     - `sudo apt install libheif-examples imagemagick`
   - On **macOS**, `sips` and `qlmanage` are used automatically as fallbacks if no dedicated converter is installed.
4. Restart ComfyUI.

---

## Nodes

### Load Image (URL)

Category: `image` · Outputs: `IMAGE`, `MASK`

Behaves like ComfyUI's built-in `Load Image` node, but accepts `http://` and `https://` URLs instead of storing image files in ComfyUI's `input/` directory.

#### Behavior
- **Central JSON storage (`input/url_images.json`)**:
  - Every added URL is appended to `<input_dir>/url_images.json` with a monotonic UTC timestamp:
    ```json
    [
      {
        "url": "https://example.org/example.jpg",
        "timestamp": "2026-12-11T21:00:00.000000+00:00"
      }
    ]
    ```
  - Duplicate URLs are ignored and keep their original timestamp and position.
  - No image files are ever written into `input/`.
- **Timestamp-ordered dropdown & preview**:
  - Entries in the node dropdown and preview navigation follow the `timestamp` order (ascending, matching insertion order) rather than alphabetical filename or URL sorting.
  - Use the **add image url** button on the node to paste and save new URLs.
- **Direct browser preview with automatic proxy fallback**:
  - The frontend loads previews directly from the remote webserver (`<img src=URL>`).
  - If loading fails due to CORS restrictions, hotlink rules, or browser-unsupported formats (e.g. HEIC, TIFF, SVG), the node automatically falls back to `GET /load_image_url/preview?url=...`, which converts the image to PNG in RAM.
- **In-RAM format conversion**:
  - Before entering the ComfyUI pipeline, images are EXIF-transposed and converted in RAM to ComfyUI-compatible 8-bit RGB(A) PNG/tensors.
  - Supports PNG, JPEG, WebP (static & animated), AVIF, GIF (static & animated), BMP, TIFF, CMYK JPEG, 16-bit grayscale PNG, palette PNG with transparency, HEIC/HEIF, and SVG.
- **Change detection (`IS_CHANGED`)**:
  - Checks remote `ETag` and `Last-Modified` headers via HTTP `HEAD` (with a `Range: bytes=0-0` fallback on servers returning HTTP 405/501) so ComfyUI only re-fetches when the remote image changes.

#### HTTP API Endpoints
- `GET /load_image_url/list` — returns stored entries sorted strictly by `timestamp`.
- `POST /load_image_url/add` — validates and appends `{"url": "https://..."}` (skips duplicates).
- `GET /load_image_url/preview?url=...` — fetches and returns a browser-compatible PNG preview from RAM.

---

## Development & Tests

Run the unit and integration test suite from your ComfyUI environment (uses an in-process local HTTP server and a temporary input directory; requires no external network access):

```bash
/path/to/ComfyUI/.venv/bin/python -m unittest discover -s tests -v
```

## License

This project is licensed under the [MIT License](LICENSE) — everyone is free to use, modify, and distribute these nodes.
