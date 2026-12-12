import time
import bpy
import numpy as np
from .logger import logger


def redraw_blender_areas():
    wm = getattr(bpy.context, "window_manager", None)
    if wm is None:
        return
    for win in wm.windows:
        screen = getattr(win, "screen", None)
        if screen is None:
            continue
        for area in screen.areas:
            if area.type in {"VIEW_3D", "IMAGE_EDITOR", "NODE_EDITOR"}:
                area.tag_redraw()


def convert_pixels_from_krita(raw_buf, width: int, height: int, depth: str) -> np.ndarray | None:
    if width <= 0 or height <= 0:
        return None
    dtype_map = {
        "U8": np.uint8,
        "U16": np.uint16,
        "F16": np.float16,
        "F32": np.float32,
    }
    src_dtype = dtype_map.get(depth)
    if src_dtype is None:
        logger.warning("Unsupported depth from Krita: %s", depth)
        return None

    count = width * height * 4
    view = np.frombuffer(raw_buf, dtype=src_dtype, count=count).reshape((height, width, 4))
    out = np.empty((height, width, 4), dtype=np.float32)

    if depth in ("U8", "U16"):
        out[:] = view[::-1, :, [2, 1, 0, 3]]
        scale = np.float32(1.0 / 255.0) if depth == "U8" else np.float32(1.0 / 65535.0)
        np.multiply(out, scale, out=out)
    else:
        out[:] = view[::-1, :, :]

    del view
    return out.reshape(-1)


class ImageManager:
    INSTANCE = None

    def __init__(self) -> None:
        if not ImageManager.INSTANCE:
            ImageManager.INSTANCE = self

    def apply_pixels(self, image_name: str, width: int, height: int, float_pixels: np.ndarray):
        t = time.time()
        image = bpy.data.images.get(image_name)
        if not image or image.type not in {"IMAGE", "UV_TEST"}:
            logger.warning("Target image not found or wrong type: %s", image_name)
            return

        if image.size[0] != width or image.size[1] != height:
            logger.warning(
                "Size mismatch for %s: blender=%sx%s krita=%sx%s",
                image_name,
                image.size[0],
                image.size[1],
                width,
                height,
            )
            return

        image.pixels.foreach_set(float_pixels)
        image.gl_free()
        image.update()
        image.update_tag()
        redraw_blender_areas()
        logger.debug("apply_pixels %s completed in %.4fs", image_name, time.time() - t)

    def get_image_from_name(self, name: str):
        return bpy.data.images.get(name)
