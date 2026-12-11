from . import loader, storage


class LoadImageURL:
    @classmethod
    def INPUT_TYPES(cls):
        urls = storage.get_urls_ordered()
        return {
            "required": {
                "image_url": (urls, {}),
            },
        }

    CATEGORY = "image"
    SEARCH_ALIASES = ["load image url", "image url", "url image", "load from url"]

    RETURN_TYPES = ("IMAGE", "MASK")
    FUNCTION = "load_image"

    def load_image(self, image_url):
        cleaned = storage.validate_image_url(image_url)
        storage.add_url(cleaned)
        raw_bytes, content_type = loader.fetch_url_bytes(cleaned)
        return loader.decode_image_bytes_to_tensors(
            raw_bytes,
            content_type=content_type,
            url=cleaned,
        )

    @classmethod
    def IS_CHANGED(cls, image_url):
        return loader.get_remote_cache_token(image_url)

    @classmethod
    def VALIDATE_INPUTS(cls, image_url):
        try:
            storage.validate_image_url(image_url)
        except ValueError as exc:
            return str(exc)
        return True


NODE_CLASS_MAPPINGS = {
    "LoadImageURL": LoadImageURL,
}

NODE_DISPLAY_NAME_MAPPINGS = {
    "LoadImageURL": "Load Image (URL)",
}
