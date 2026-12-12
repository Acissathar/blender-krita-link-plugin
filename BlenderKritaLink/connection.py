from multiprocessing.connection import Connection, Listener, Client
from threading import Thread, Event, Lock
from multiprocessing import shared_memory
import hashlib
import bpy
import numpy as np
import traceback
from .image_manager import ImageManager
from .uv_extractor import getUvOverlay
from pprint import pprint
from contextlib import contextmanager
from .logger import logger, configure_logger


def make_shm_name(port: int, image_name: str) -> str:
    digest = hashlib.sha1(image_name.encode("utf-8")).hexdigest()[:16]
    return f"krita-blender-{port}-{digest}"


def run_on_main_thread(fn, timeout: float = 5.0):
    done = Event()
    result = [None]
    error = [None]

    def _wrapper():
        try:
            result[0] = fn()
        except Exception as e:
            error[0] = e
        finally:
            done.set()
        return None

    bpy.app.timers.register(_wrapper, first_interval=0.0)
    if not done.wait(timeout):
        raise TimeoutError("Timed out waiting for Blender main thread")
    if error[0] is not None:
        raise error[0]
    return result[0]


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
    CONNECTION = None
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
            logger.info("sending close")
            try:
                KritaConnection.CONNECTION.close()
            except Exception:
                pass
        elif self.listener is not None:
            logger.info("accepting")
            try:
                with Client(
                    ("localhost", KritaConnection.PORT), authkey=b"2137"
                ) as connection:
                    connection.send("close")
            except Exception:
                pass

    def timeout_listener(self):
        if self.listener is not None:
            logger.info("accepting")
            try:
                with Client(
                    self.listener.address, authkey=b"2137"
                ) as connection:
                    connection.send("close")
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
        KritaConnection.CONNECTION: None | Connection = None
        KritaConnection.STATUS = "listening"

    def update_message(self, message: str):
        logger.info("UPDATING MESSAGE: %s", message)
        KritaConnection.STATUS = message

    @staticmethod
    def send_message(message):
        with KritaConnection.SEND_LOCK:
            if KritaConnection.CONNECTION is not None and not KritaConnection.CONNECTION.closed:
                KritaConnection.CONNECTION.send(message)
            else:
                logger.warning("no connection available")

    def export_image(self, msg):
        logger.debug("exporting image msg data: %s", msg["data"])
        image_name = msg["data"]["image"]["name"]

        def _read_pixels():
            d = ImageManager.INSTANCE.get_image_from_name(image_name)
            if d is None:
                return None
            lenght = len(d.pixels)
            np_arr = np.empty(lenght, dtype=np.float32)
            d.pixels.foreach_get(np_arr)
            return d.size[0], d.size[1], np_arr

        img_data = run_on_main_thread(_read_pixels)
        if img_data is None:
            return
        width, height, np_arr = img_data
        lenght = len(np_arr)
        logger.info("hello, successfully got things")

        bdepth = 4
        depth = msg["data"]["depth"]
        if depth == "F32":
            bdepth = 4
        elif depth == "F16":
            bdepth = 2
        elif depth == "U16":
            bdepth = 2
        elif depth == "U8":
            bdepth = 1

        logger.info("depth: %s len %s", bdepth, lenght)
        if depth == "U8":
            np_arr = np.rint(np.clip(np_arr, 0.0, 1.0) * 255.0)
        elif depth == "U16":
            np_arr = np.rint(np.clip(np_arr, 0.0, 1.0) * 65535.0)
        logger.info(
            "%s %s %s %s %s",
            lenght,
            bdepth,
            lenght * bdepth,
            width,
            height * bdepth * width,
        )
        with shared_memory_context(
            name="blender-krita" + str(KritaConnection.PORT),
            size=lenght * bdepth,
            destroy=False,
            create=False,
        ) as new_shm:
            logger.info("mem created")
            t = None
            match depth:
                case "F32":
                    t = np.float32  # 'f'
                case "F16":
                    t = np.float16  # 'e'
                    np_arr = np_arr.astype(t)
                case "U16":
                    t = np.uint16  # 'H'
                    np_arr = np_arr.astype(t)
                    np_arr = np_arr.reshape(width * height, 4)
                    np_arr[:, [2, 0]] = np_arr[:, [0, 2]]
                    np_arr = np_arr.flatten()
                case "U8":
                    t = np.uint8  # 'B'
                    np_arr = np_arr.astype(t)
                    np_arr = np_arr.reshape(width * height, 4)
                    np_arr[:, [2, 0]] = np_arr[:, [0, 2]]
                    np_arr = np_arr.flatten()
                case _:
                    t = np.float32
            np_arr = np_arr.reshape((height, width, 4))
            np_arr = np.flipud(np_arr).flatten()
            arr = np.frombuffer(new_shm.buf, t, lenght)
            np.copyto(arr, np_arr)
            arr = None

    def handle_message(self, msg):
        if not isinstance(msg, dict) or "type" not in msg or "requestId" not in msg:
            return
        type = msg["type"]
        match type:
            case "REFRESH":
                size = msg["data"]["size"]
                pixelsize = int(msg["depth"][1:]) // 8
                try:
                    for image in msg["data"]["names"]:
                        try:
                            with shared_memory_context(
                                name=make_shm_name(KritaConnection.PORT, image),
                                size=size[0] * size[1] * pixelsize * 4,
                                destroy=False,
                                create=False,
                            ) as existing_shm:
                                logger.info("refresh initiated %s", len(existing_shm.buf))
                                self.update_message("got The Image")
                                count = size[0] * size[1] * 4
                                match msg["depth"]:
                                    case "F32":
                                        pixels_array = np.frombuffer(
                                            existing_shm.buf, dtype=np.float32, count=count
                                        ).copy()
                                    case "F16":
                                        pixels_array = np.frombuffer(
                                            existing_shm.buf, dtype=np.float16, count=count
                                        ).copy()
                                    case "U8":
                                        pixels_array = np.frombuffer(
                                            existing_shm.buf, dtype=np.uint8, count=count
                                        ).copy()
                                    case "U16":
                                        pixels_array = np.frombuffer(
                                            existing_shm.buf, dtype=np.uint16, count=count
                                        ).copy()
                                    case _:
                                        pixels_array = None
                        except FileNotFoundError as e:
                            logger.warning("Shared memory missing for %s: %s", image, e)
                            continue

                        if pixels_array is not None:
                            logger.info("refresh initiated")
                            run_on_main_thread(
                                lambda arr=pixels_array, img=image: ImageManager.INSTANCE.update_image(arr, img)
                            )
                            logger.info("refresh complete")
                        self.update_message("connected")
                finally:
                    KritaConnection.send_message(
                        {
                            "type": "REFRESH",
                            "depth": msg["depth"],
                            "requestId": msg["requestId"],
                            "data": 1,
                        }
                    )

            case "GET_IMAGES":
                def _get_images():
                    return [
                        {
                            "name": image.name,
                            "path": bpy.path.abspath(image.filepath),
                            "size": [image.size[0], image.size[1]],
                        }
                        for image in bpy.data.images
                    ]

                data = run_on_main_thread(_get_images)
                logger.debug("GET_IMAGES msg: %s", msg)
                KritaConnection.send_message(
                    {
                        "type": "GET_IMAGES",
                        "data": data,
                        "requestId": msg["requestId"],
                    }
                )
                logger.info("message sent")

            case "REMOVE_LINK":
                run_on_main_thread(lambda: ImageManager.INSTANCE.set_image_name(None))
                KritaConnection.send_message(
                    {
                        "type": "REMOVE_LINK",
                        "data": None,
                        "requestId": msg["requestId"],
                    }
                )

            case "SELECT_UVS":
                logger.info("sending UV data: ")
                logger.info("sending UV data2 ")
                data = run_on_main_thread(getUvOverlay)
                KritaConnection.send_message(
                    {
                        "type": "SELECT_UVS",
                        "data": data,
                        "noshow": True,
                        "requestId": msg["requestId"],
                    }
                )

            case "GET_UV_OVERLAY":
                logger.info("getting uv overlay")
                data = run_on_main_thread(getUvOverlay)
                KritaConnection.send_message(
                    {
                        "type": "GET_UV_OVERLAY",
                        "data": data,
                        "noshow": True,
                        "requestId": msg["requestId"],
                    }
                )

            case "IMAGE_TO_LAYER":
                logger.info("OMG krita requests blender image")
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
        configure_logger(KritaConnection.PORT)
        self.update_message("listening")
        while not self.__STOP_SIGNAL.is_set():
            KritaConnection.LINK_INSTANCE = self
            address = ("localhost", KritaConnection.PORT)
            self.update_message("listening")
            self.listener = Listener(address, authkey=KritaConnection.PASS)
            listener = self.listener
            conn = listener.accept()
            self.update_message("connected")
            KritaConnection.CONNECTION = conn
            logger.info("connection accepted")
            run_on_main_thread(lambda: ImageManager.INSTANCE.set_image_name(None))
            try:
                self.update_message("connected")
                while not self.__STOP_SIGNAL.is_set():
                    pol = conn.poll(0.1)
                    if not pol:
                        continue
                    msg = conn.recv()
                    if conn.closed:
                        break
                    logger.debug("received msg: %s", msg)
                    if msg == "close":
                        logger.info("closed msg received: %s", msg)
                        conn.close()
                        run_on_main_thread(lambda: ImageManager.INSTANCE.set_image_name(None))
                        self.update_message("closed")
                        break
                    else:
                        self.handle_message(msg)

            except Exception:
                logger.error("Error in listener loop: %s", traceback.format_exc())
                if KritaConnection.CONNECTION is not None:
                    try:
                        KritaConnection.CONNECTION.close()
                    except Exception:
                        pass

            KritaConnection.CONNECTION = None

            listener.close()
            self.listener = None
            if self.__STOP_SIGNAL.is_set():
                KritaConnection.STATUS = "listening"
                return
