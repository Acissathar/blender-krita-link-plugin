from multiprocessing import Lock
import bpy
import numpy as np
import time
from .logger import logger


class ImageManager:
    INSTANCE = None
    UPDATING_IMAGE = Lock()

    def __init__(self) -> None:
        if not ImageManager.INSTANCE:
            self.IMAGE_NAME = None
            ImageManager.INSTANCE = self

    def update_image(self, image_pixels, image_name):
        logger.debug("mirror_image started")
        t = time.time()
        image = self.get_image(image_name)
        if not image or image.type not in {"IMAGE", "UV_TEST"}:
            logger.warning("object is not image. %s type: %s", image_name, image.type if image else "None")
            return

        logger.debug("mirror_image loaded in %s", time.time() - t)
        width = image.size[0]
        height = image.size[1]
        expected = width * height * 4
        if width <= 0 or height <= 0 or len(image_pixels) != expected:
            logger.warning(
                "mirror_image size mismatch for %s: expected=%s got=%s dim=%sx%s",
                image_name,
                expected,
                len(image_pixels),
                width,
                height,
            )
            return

        logger.info(
            "mirror_image sizes: image=%s, input=%s, dim=%sx%s",
            len(image.pixels),
            len(image_pixels),
            width,
            height,
        )
        pixels_reshaped = np.array(image_pixels, copy=True).reshape((height, width, 4))
        if pixels_reshaped.dtype in (np.uint8, np.uint16):
            pixels_reshaped[:, :, [2, 0]] = pixels_reshaped[:, :, [0, 2]]
        mirrored_pixels = np.flipud(pixels_reshaped).reshape(-1)
        logger.info(
            "mirror_image processed: mirrored=%s, reshaped=%s, time=%s",
            len(mirrored_pixels),
            len(pixels_reshaped),
            time.time() - t,
        )

        if mirrored_pixels.dtype == np.uint16:
            mirrored_pixels = mirrored_pixels.astype(np.float32) / np.float32(65535.0)
        elif mirrored_pixels.dtype == np.uint8:
            mirrored_pixels = mirrored_pixels.astype(np.float32) / np.float32(255.0)
        else:
            mirrored_pixels = mirrored_pixels.astype(np.float32, copy=False)

        image.pixels.foreach_set(mirrored_pixels)
        image.gl_free()
        image.update()
        image.update_tag()
        wm = getattr(bpy.context, "window_manager", None)
        if wm is not None:
            for win in wm.windows:
                screen = getattr(win, "screen", None)
                if screen is None:
                    continue
                for area in screen.areas:
                    if area.type in {"VIEW_3D", "IMAGE_EDITOR", "NODE_EDITOR"}:
                        area.tag_redraw()
        logger.info("mirror_image completed in %s", time.time() - t)

        if image.is_float:  # I dont know what it is anymore and even how to test this
            image.pack()
            image.alpha_mode = "PREMUL"
            image.alpha_mode = "STRAIGHT"
        logger.info("mirror_image packed and alpha updated in %s", time.time() - t)

    def get_image(self, name=None):
        if name is not None:
            return bpy.data.images.get(name)
        if not self.IMAGE_NAME:
            return None
        return bpy.data.images.get(self.IMAGE_NAME)

    def get_image_from_name(self, name):
        return bpy.data.images.get(name)

    def set_image_name(self, name: str | None):
        self.IMAGE_NAME = name

    def get_image_size(self, name=None):
        image = self.get_image(name)
        if image:
            return image.size
        else:
            return None
