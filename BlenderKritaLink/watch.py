from time import time
import bpy
from BlenderKritaLink.connection import KritaConnection
from BlenderKritaLink.uv_extractor import get_fast_hash, getUvOverlay

from .image_manager import ImageManager
from .kra_loader import check_kra_reloads
from .logger import logger

class UvWatch:
    last_hash = None
    instance = None
    def __init__(self) -> None:
        UvWatch.instance= self
    
    def check_for_changes(self):
        check_kra_reloads()
        scene = getattr(bpy.context, "scene", None)
        if scene is None or not hasattr(scene, "global_store"):
            return 0.5
        toggle = scene.global_store.sync_toggle
        interval = scene.global_store.sync_interval
        if not toggle or KritaConnection.CONNECTION is None:
            self.last_hash = None
            return interval
        t = time()
        try:
            logger.debug("perfcheck 1: %s", time() - t)
            new_hash = get_fast_hash()
            logger.debug("perfcheck 2: %s", time() - t)
            logger.debug("hashing func: %s (last: %s)", new_hash, self.last_hash)
            if new_hash != self.last_hash and KritaConnection.CONNECTION is not None:
                dd = getUvOverlay()
                logger.info("uv data changed, sending overlay")
                KritaConnection.send_message(
                    {
                        "type": "GET_UV_OVERLAY",
                        "data": dd,
                        "noshow": True,
                        "requestId": -1,
                    }
                )
            self.last_hash = new_hash
        finally:
            logger.debug("sync interval: %s", interval)
        return interval

class ImagesStateWatch():
    instance = None
    last_hash= None
    def __init__(self) -> None:
        ImagesStateWatch.instance = self
        
    def check_for_changes(self):
        check_kra_reloads()
        scene = getattr(bpy.context, "scene", None)
        if scene is None or not hasattr(scene, "global_store"):
            return 0.5
        toggle = scene.global_store.sync_toggle
        interval = scene.global_store.sync_interval
        if not toggle:
            return interval

        data = set()
        for image in bpy.data.images:
            data.add(frozenset(
                {
                    image.name,
                    bpy.path.abspath(
                        image.filepath
                    ),
                    image.size[0], 
                    image.size[1],
                    ImageManager.INSTANCE.IMAGE_NAME == image.name,
                })
            )

        new_hash = hash(frozenset(data))
        if new_hash != self.last_hash and KritaConnection.CONNECTION is not None:
            data = []
            for image in bpy.data.images:
                data.append(
                    {
                        "name": image.name,
                        "path": bpy.path.abspath(
                            image.filepath
                        ),
                        "size": [image.size[0], image.size[1]],
                    }
                )
            self.last_hash = new_hash
            KritaConnection.send_message(
                {
                    "type": "GET_IMAGES",
                    "data": data,
                    "requestId": -1,
                }
            )
        return interval
