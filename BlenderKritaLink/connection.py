from contextlib import contextmanager
import hashlib
from multiprocessing import shared_memory
from multiprocessing.connection import Client, Connection, Listener
import queue
from threading import Event, Lock, Thread
import traceback

import bpy
import numpy as np

from .image_manager import ImageManager, convert_pixels_from_krita, redraw_blender_areas
from .kra_loader import resolve_kra_path
from .logger import configure_logger, logger
from .uv_extractor import extract_uv_data


MAIN_QUEUE: queue.Queue = queue.Queue()
PENDING_FRAMES_LOCK = Lock()
PENDING_FRAMES: dict[str, tuple[int, int, np.ndarray]] = {}


def make_shm_name(port: int, image_name: str) -> str:
    digest = hashlib.sha1(image_name.encode("utf-8")).hexdigest()[:16]
    return f"krita-blender-{port}-{digest}"


def enqueue_main_thread(fn, timeout: float = 4.0):
    done = Event()
    box = [None, None]
    MAIN_QUEUE.put((fn, done, box))
    if not done.wait(timeout):
        raise TimeoutError("Timed out waiting for Blender main thread")
    if box[1] is not None:
        raise box[1]
    return box[0]


def pump_main_thread():
    while True:
        try:
            fn, done, box = MAIN_QUEUE.get_nowait()
        except queue.Empty:
            break
        try:
            box[0] = fn()
        except Exception as e:
            box[1] = e
        finally:
            done.set()

    frames = None
    with PENDING_FRAMES_LOCK:
        if PENDING_FRAMES:
            frames = dict(PENDING_FRAMES)
            PENDING_FRAMES.clear()

    if frames and ImageManager.INSTANCE is not None:
        for image_name, (width, height, float_pixels) in frames.items():
            try:
                ImageManager.INSTANCE.apply_pixels(image_name, width, height, float_pixels)
            except Exception as e:
                logger.error("Error applying pixels for %s: %s\n%s", image_name, e, traceback.format_exc())

    if KritaConnection.STATUS != KritaConnection._LAST_DRAWN_STATUS:
        KritaConnection._LAST_DRAWN_STATUS = KritaConnection.STATUS
        redraw_blender_areas()

    return 0.02 if KritaConnection.CONNECTION is not None else 0.1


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


class KritaConnection:
    PORT = 65431
    PASS = b"2137"
    LINK_INSTANCE = None
    STATUS: str = "listening"
    _LAST_DRAWN_STATUS: str = "listening"
    CONNECTION: Connection | None = None
    LINKED_IMAGES: set[str] = set()
    SEND_LOCK = Lock()
    listener = None

    def __init__(self) -> None:
        if not KritaConnection.LINK_INSTANCE:
            KritaConnection.LINK_INSTANCE = self

    def cleanup(self):
        logger.info("cleanup")
        if hasattr(self, "_KritaConnection__STOP_SIGNAL"):
            self.__STOP_SIGNAL.set()
        if KritaConnection.CONNECTION is not None:
            try:
                KritaConnection.CONNECTION.close()
            except Exception:
                pass
        elif self.listener is not None:
            try:
                with Client(("localhost", KritaConnection.PORT), authkey=KritaConnection.PASS) as conn:
                    conn.send("close")
            except Exception:
                pass
            try:
                self.listener.close()
            except Exception:
                pass
        KritaConnection.LINKED_IMAGES = set()

    def timeout_listener(self):
        if self.listener is not None:
            try:
                with Client(self.listener.address, authkey=KritaConnection.PASS) as conn:
                    conn.send("close")
            except Exception:
                pass
            try:
                self.listener.close()
            except Exception:
                pass

    def start(self):
        self.__STOP_SIGNAL = Event()
        self.__THREAD = Thread(target=self.krita_listener, daemon=True)
        self.__THREAD.start()
        KritaConnection.CONNECTION = None
        KritaConnection.LINKED_IMAGES = set()
        self.update_message("listening")

    def update_message(self, message: str):
        logger.info("STATUS: %s", message)
        KritaConnection.STATUS = message

    @staticmethod
    def send_message(message):
        with KritaConnection.SEND_LOCK:
            if KritaConnection.CONNECTION is not None and not KritaConnection.CONNECTION.closed:
                KritaConnection.CONNECTION.send(message)
            else:
                logger.warning("no connection available")

    def export_image(self, msg):
        image_name = msg["data"]["image"]["name"]

        def _read_pixels():
            d = ImageManager.INSTANCE.get_image_from_name(image_name)
            if d is None:
                return None
            length = len(d.pixels)
            np_arr = np.empty(length, dtype=np.float32)
            d.pixels.foreach_get(np_arr)
            return d.size[0], d.size[1], np_arr

        img_data = enqueue_main_thread(_read_pixels)
        if img_data is None:
            return
        width, height, np_arr = img_data
        length = len(np_arr)

        depth = msg["data"]["depth"]
        bdepth = {"F32": 4, "F16": 2, "U16": 2, "U8": 1}.get(depth, 4)

        if depth == "U8":
            np_arr = np.rint(np.clip(np_arr, 0.0, 1.0) * 255.0)
        elif depth == "U16":
            np_arr = np.rint(np.clip(np_arr, 0.0, 1.0) * 65535.0)

        with shared_memory_context(
            name="blender-krita" + str(KritaConnection.PORT),
            size=length * bdepth,
            destroy=False,
            create=False,
        ) as new_shm:
            match depth:
                case "F32":
                    t = np.float32
                case "F16":
                    t = np.float16
                    np_arr = np_arr.astype(t)
                case "U16":
                    t = np.uint16
                    np_arr = np_arr.astype(t).reshape(width * height, 4)
                    np_arr[:, [2, 0]] = np_arr[:, [0, 2]]
                    np_arr = np_arr.flatten()
                case "U8":
                    t = np.uint8
                    np_arr = np_arr.astype(t).reshape(width * height, 4)
                    np_arr[:, [2, 0]] = np_arr[:, [0, 2]]
                    np_arr = np_arr.flatten()
                case _:
                    t = np.float32

            np_arr = np.flipud(np_arr.reshape((height, width, 4))).flatten()
            arr = np.frombuffer(new_shm.buf, t, length)
            try:
                np.copyto(arr, np_arr)
            finally:
                del arr

    def handle_message(self, msg):
        if not isinstance(msg, dict) or "type" not in msg or "requestId" not in msg:
            return
        msg_type = msg["type"]
        match msg_type:
            case "REFRESH":
                size = msg["data"]["size"]
                depth = msg["depth"]
                pixelsize = int(depth[1:]) // 8
                try:
                    for image_name in msg["data"]["names"]:
                        try:
                            with shared_memory_context(
                                name=make_shm_name(KritaConnection.PORT, image_name),
                                size=size[0] * size[1] * pixelsize * 4,
                                destroy=False,
                                create=False,
                            ) as existing_shm:
                                float_pixels = convert_pixels_from_krita(
                                    existing_shm.buf, size[0], size[1], depth
                                )
                        except FileNotFoundError as e:
                            logger.warning("Shared memory missing for %s: %s", image_name, e)
                            continue

                        if float_pixels is not None:
                            with PENDING_FRAMES_LOCK:
                                PENDING_FRAMES[image_name] = (size[0], size[1], float_pixels)
                finally:
                    KritaConnection.send_message(
                        {
                            "type": "REFRESH",
                            "depth": depth,
                            "requestId": msg["requestId"],
                            "data": 1,
                        }
                    )

            case "LINK_STATE":
                names = msg.get("data") or []
                KritaConnection.LINKED_IMAGES = set(names)

            case "GET_IMAGES":
                def _get_images():
                    return [
                        {
                            "name": image.name,
                            "path": bpy.path.abspath(image.filepath),
                            "kra_path": resolve_kra_path(image),
                            "size": [image.size[0], image.size[1]],
                        }
                        for image in bpy.data.images
                    ]

                data = enqueue_main_thread(_get_images)
                KritaConnection.send_message(
                    {
                        "type": "GET_IMAGES",
                        "data": data,
                        "requestId": msg["requestId"],
                    }
                )

            case "REMOVE_LINK":
                name = msg.get("data")
                if name:
                    KritaConnection.LINKED_IMAGES.discard(name)
                KritaConnection.send_message(
                    {
                        "type": "REMOVE_LINK",
                        "data": None,
                        "requestId": msg["requestId"],
                    }
                )

            case "SELECT_UVS":
                data = enqueue_main_thread(lambda: extract_uv_data(selected_only=True))
                KritaConnection.send_message(
                    {
                        "type": "SELECT_UVS",
                        "data": data,
                        "noshow": True,
                        "requestId": msg["requestId"],
                    }
                )

            case "GET_UV_OVERLAY":
                data = enqueue_main_thread(lambda: extract_uv_data(selected_only=False))
                KritaConnection.send_message(
                    {
                        "type": "GET_UV_OVERLAY",
                        "data": data,
                        "noshow": True,
                        "requestId": msg["requestId"],
                    }
                )

            case "IMAGE_TO_LAYER":
                self.export_image(msg)
                KritaConnection.send_message(
                    {
                        "type": "IMAGE_TO_LAYER",
                        "data": "",
                        "imageData": "",
                        "requestId": msg["requestId"],
                    }
                )

            case _:
                KritaConnection.send_message(
                    {
                        "type": "nop",
                        "data": None,
                        "requestId": msg["requestId"],
                    }
                )

    def krita_listener(self):
        while not self.__STOP_SIGNAL.is_set():
            KritaConnection.LINK_INSTANCE = self
            port = KritaConnection.PORT
            address = ("localhost", port)
            listener = None
            try:
                listener = Listener(address, authkey=KritaConnection.PASS)
                self.listener = listener
                self.update_message("listening")
                conn = listener.accept()
            except OSError as e:
                logger.warning("Listener bind/accept failed on port %s: %s", port, e)
                self.update_message(f"Port {port} in use")
                if listener is not None:
                    try:
                        listener.close()
                    except Exception:
                        pass
                self.listener = None
                self.__STOP_SIGNAL.wait(2.0)
                continue

            if self.__STOP_SIGNAL.is_set():
                try:
                    conn.close()
                except Exception:
                    pass
                break

            KritaConnection.CONNECTION = conn
            KritaConnection.LINKED_IMAGES = set()
            self.update_message("connected")
            logger.info("connection accepted")
            try:
                while not self.__STOP_SIGNAL.is_set():
                    if not conn.poll(0.1):
                        continue
                    msg = conn.recv()
                    if conn.closed:
                        break
                    if msg == "close":
                        logger.info("closed msg received")
                        conn.close()
                        self.update_message("closed")
                        break
                    self.handle_message(msg)
            except (EOFError, OSError):
                logger.info("Krita connection closed")
            except Exception:
                logger.error("Error in listener loop:\n%s", traceback.format_exc())
            finally:
                if KritaConnection.CONNECTION is not None:
                    try:
                        KritaConnection.CONNECTION.close()
                    except Exception:
                        pass
                KritaConnection.CONNECTION = None
                KritaConnection.LINKED_IMAGES = set()
                if listener is not None:
                    try:
                        listener.close()
                    except Exception:
                        pass
                self.listener = None

        self.update_message("stopped")
