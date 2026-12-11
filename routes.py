import asyncio
from aiohttp import web

from . import loader, storage

_ROUTES_REGISTERED = False


async def handle_list(request: web.Request) -> web.Response:
    return web.json_response({"entries": storage.load_entries()})


async def handle_add(request: web.Request) -> web.Response:
    try:
        payload = await request.json()
    except Exception:
        return web.json_response({"error": "Invalid JSON body."}, status=400)

    if not isinstance(payload, dict) or "url" not in payload:
        return web.json_response({"error": "Missing 'url' field."}, status=400)

    try:
        entry, added = storage.add_url(payload["url"])
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)

    return web.json_response(
        {
            "added": added,
            "duplicate": not added,
            "entry": entry,
            "entries": storage.load_entries(),
        }
    )


async def handle_preview(request: web.Request) -> web.Response:
    url = request.query.get("url", "")
    try:
        cleaned = storage.validate_image_url(url)
    except ValueError as exc:
        return web.json_response({"error": str(exc)}, status=400)

    def _fetch_and_convert() -> bytes:
        raw_bytes, content_type = loader.fetch_url_bytes(cleaned)
        return loader.convert_bytes_to_png_bytes(
            raw_bytes,
            content_type=content_type,
            url=cleaned,
        )

    try:
        png_bytes = await asyncio.to_thread(_fetch_and_convert)
    except Exception as exc:
        return web.json_response({"error": str(exc)}, status=502)

    return web.Response(
        body=png_bytes,
        content_type="image/png",
        headers={"Cache-Control": "no-cache"},
    )


def register_routes() -> None:
    global _ROUTES_REGISTERED
    if _ROUTES_REGISTERED:
        return

    try:
        from server import PromptServer
    except ImportError:
        return

    server_instance = getattr(PromptServer, "instance", None)
    if server_instance is None:
        return

    routes = server_instance.routes
    routes.get("/load_image_url/list")(handle_list)
    routes.post("/load_image_url/add")(handle_add)
    routes.get("/load_image_url/preview")(handle_preview)
    _ROUTES_REGISTERED = True
