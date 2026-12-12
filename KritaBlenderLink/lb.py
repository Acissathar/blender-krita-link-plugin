from array import array
from contextlib import contextmanager
import hashlib
from multiprocessing import shared_memory

from .qt_compat import EvMouseButtonPress, EvWheel, QObject
from .logger import logger


def make_shm_name(port: int, image_name: str) -> str:
    digest = hashlib.sha1(image_name.encode("utf-8")).hexdigest()[:16]
    return f"krita-blender-{port}-{digest}"


def close_and_unlink_shm(shm):
    if shm is None:
        return
    try:
        shm.close()
    except Exception:
        pass
    try:
        shm.unlink()
    except Exception:
        pass


def decode_uv_payload(data) -> list[list[tuple[float, float]]]:
    if isinstance(data, dict) and data.get("format") == "numpy_uv_v1":
        uvs_raw = data.get("uvs") or b""
        counts_raw = data.get("counts") or b""
        if not uvs_raw or not counts_raw:
            return []
        uvs = array("f")
        uvs.frombytes(uvs_raw)
        counts = array("i")
        counts.frombytes(counts_raw)
        polys = []
        idx = 0
        total_uvs = len(uvs)
        for n in counts:
            end = idx + n * 2
            if n <= 0 or end > total_uvs:
                break
            polys.append([(uvs[i], uvs[i + 1]) for i in range(idx, end, 2)])
            idx = end
        return polys
    if isinstance(data, list):
        return [[(float(p[0]), float(p[1])) for p in poly] for poly in data]
    return []


class ColorButtonFilter(QObject):
    def __init__(self, function, wheel_handler=None):
        super().__init__()
        self.function = function
        self.wheel_handler = wheel_handler

    def eventFilter(self, obj, event):
        if event.type() == EvMouseButtonPress:
            if self.function:
                self.function()
            return True
        if event.type() == EvWheel:
            logger.debug("ColorButtonFilter wheel event delta: %s", event.angleDelta())
            if self.wheel_handler:
                self.wheel_handler(event.angleDelta())
        return super().eventFilter(obj, event)


@contextmanager
def shared_memory_context(name: str, size: int | None, destroy: bool, create: bool = False):
    shm = None
    if size is None:
        shm = shared_memory.SharedMemory(name=name, create=create)
    else:
        shm = shared_memory.SharedMemory(name=name, create=create, size=size)

    try:
        yield shm
    finally:
        if shm is not None:
            try:
                shm.close()
            except Exception:
                pass
            if destroy:
                try:
                    shm.unlink()
                except FileNotFoundError:
                    pass
