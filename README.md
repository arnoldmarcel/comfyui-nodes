# ComfyUI-LoadImageURL

Custom ComfyUI node (`Load Image (URL)`) that mirrors ComfyUI's built-in `Load Image` node (`IMAGE`, `MASK`), accepting `http://` and `https://` image URLs instead of uploading local image files.

## Features

- **JSON-only storage in `input/`**: Stores URLs and monotonic UTC timestamps in a single `<input_dir>/url_images.json` file (no image files are written into `input/`).
- **Append-only & deduplicated**: New URLs are appended to the end of `url_images.json`. Duplicate URLs are not re-appended and keep their original timestamp/position.
- **Timestamp-ordered dropdown & preview**: Entries are always ordered by `timestamp` ascending (matching insertion order), never sorted alphabetically by filename or URL.
- **Direct browser preview with proxy fallback**: Previews load directly from the remote webserver in the browser (`<img src=URL>`), automatically falling back to `GET /load_image_url/preview` (converted to PNG in RAM) on CORS or format errors.
- **In-RAM format normalization**: Converts non-compatible formats (WebP, animated WebP, AVIF, TIFF, GIF, CMYK JPEG, 16-bit PNG, palette transparency, HEIC/HEIF, SVG) into ComfyUI-compatible 8-bit RGB(A) PNG in RAM before producing `(IMAGE, MASK)` tensors.
- **Remote change detection (`IS_CHANGED`)**: Uses HTTP `HEAD` (`ETag` / `Last-Modified`, with `Range: bytes=0-0` fallback on HTTP 405/501).

## Installation on Linux

1. Copy this directory into your ComfyUI `custom_nodes/` folder:
   ```bash
   cp -r ComfyUI-LoadImageURL /path/to/ComfyUI/custom_nodes/
   ```
2. Install Python requirements in ComfyUI's virtual environment (enables native in-RAM HEIC/HEIF/AVIF decoding via `pillow-heif`):
   ```bash
   /path/to/ComfyUI/.venv/bin/pip install -r /path/to/ComfyUI/custom_nodes/ComfyUI-LoadImageURL/requirements.txt
   ```
3. Optional Linux system packages for SVG and exotic formats:
   - **SVG** (pick one):
     - `sudo apt install librsvg2-bin` (`rsvg-convert`, recommended headless CLI)
     - or `pip install cairosvg` (requires `libcairo2`)
     - or `resvg` / `inkscape` / `imagemagick`
   - **Exotic raster / HEIC CLI fallback**:
     - `sudo apt install libheif-examples imagemagick`
4. Restart ComfyUI and add the node via **image → Load Image (URL)**.
