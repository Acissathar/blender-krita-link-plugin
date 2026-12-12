from multiprocessing import shared_memory
from multiprocessing.connection import Client
from threading import Lock, Thread
import traceback

from krita import Krita
from .lb import close_and_unlink_shm, make_shm_name
from .logger import configure_logger, logger
from .qt_compat import QTimer
from .settings import Settings


class ConnectionManager:
    port = 65431
    connection = None
    requestId = 0
    images = []
    linked_images = {}

    def __init__(self, on_message_cb=None) -> None:
        self._send_lock = Lock()
        self._pending_lock = Lock()
        self._pending_requests = {}
        self.on_message_cb = on_message_cb
        self.on_disconnect = None
        self.on_link_created = None
        self.on_link_changed = None
        self.manually_unlinked = set()
        if Settings.getSetting("port") is not None:
            ConnectionManager.port = Settings.getSetting("port")
        configure_logger(Settings.getSetting("logLevel") or "WARNING")

    def set_images(self, images):
        self.images = images

    def _cleanup_linked_shm(self):
        for img in self.linked_images.values():
            close_and_unlink_shm(img.get("memoryObject"))
            img["memoryObject"] = None

    def _cancel_all_pending(self):
        with self._pending_lock:
            pending = list(self._pending_requests.values())
            self._pending_requests.clear()
        for _on_reply, on_timeout, timer in pending:
            try:
                timer.stop()
                timer.deleteLater()
            except Exception:
                pass
            if on_timeout is not None:
                try:
                    on_timeout()
                except Exception:
                    pass

    def connect(self, on_connect, on_disconnect):
        self.on_disconnect = on_disconnect
        if self.connection:
            return
        self.manually_unlinked.clear()
        logger.info("connecting to port: %s", self.port)
        configure_logger(Settings.getSetting("logLevel") or "WARNING")

        def thread():
            try:
                with Client(("localhost", self.port), authkey=b"2137") as connection:
                    logger.info("connection client created")
                    self.connection = connection
                    on_connect()
                    while True:
                        try:
                            if self.connection is None or self.connection.closed:
                                break
                            if not self.connection.poll(0.5):
                                continue
                            if self.connection is None or self.connection.closed:
                                break
                            message = self.connection.recv()
                            if message == "close":
                                logger.info("closing connection message received")
                                break
                            if self.on_message_cb is not None:
                                self.on_message_cb(message)
                        except (EOFError, OSError):
                            break
                        except Exception as e:
                            logger.error("Error on receiving messages: %s\n%s", e, traceback.format_exc())
                            break
            except Exception as conn_err:
                logger.info("Failed to connect to Blender on port %s: %s", self.port, conn_err)
            finally:
                self.connection = None
                self._cleanup_linked_shm()
                self.linked_images = {}
                on_disconnect()

        Thread(target=thread, daemon=True).start()

    def disconnect(self):
        self._cleanup_linked_shm()
        self.linked_images = {}
        self.manually_unlinked.clear()
        self._cancel_all_pending()
        if self.connection:
            try:
                self.connection.close()
            except Exception:
                pass
            self.connection = None
            if self.on_disconnect:
                self.on_disconnect()
        else:
            logger.warning("there is no connection to disconnect")

    def resize_memory(self, canvas_bytes_len: int, image_name: str):
        linked_image = self.linked_images[image_name]
        close_and_unlink_shm(linked_image.get("memoryObject"))
        linked_image["memoryObject"] = None
        name = make_shm_name(ConnectionManager.port, image_name)

        try:
            linked_image["memoryObject"] = shared_memory.SharedMemory(
                name=name, create=True, size=canvas_bytes_len
            )
            logger.info("shared memory created: %s", name)
        except Exception as e:
            logger.debug("shared memory creation failed, attempting attach: %s", e)
            linked_image["memoryObject"] = shared_memory.SharedMemory(
                name=name, create=False, size=canvas_bytes_len
            )

    def send_message(self, message):
        with self._send_lock:
            if self.connection and not self.connection.closed:
                self.connection.send(message)
            else:
                logger.warning("no connection available to send message")

    def send_link_state(self):
        if self.connection and not self.connection.closed:
            self.send_message(
                {
                    "type": "LINK_STATE",
                    "requestId": -1,
                    "data": list(self.linked_images.keys()),
                }
            )

    def write_memory(self, bts, shm):
        if shm is None:
            logger.warning("no memory object to write into")
            return
        shm.buf[: len(bts)] = bts

    def remove_link(self, image_name: str, manual: bool = True):
        if manual:
            self.manually_unlinked.add(image_name)
        if image_name in self.linked_images:
            close_and_unlink_shm(self.linked_images[image_name].get("memoryObject"))
            del self.linked_images[image_name]
        self.send_link_state()
        if self.on_link_changed is not None:
            self.on_link_changed()
        if self.connection:
            self.send_request({"data": "", "type": "GET_IMAGES"})

    def get_image(self, image_name: str):
        return next((x for x in self.images if x["name"] == image_name), None)

    def send_request(self, payload, on_reply=None, on_timeout=None, timeout_ms: int = 3000):
        if not self.connection or self.connection.closed:
            if on_timeout is not None:
                on_timeout()
            return None

        req_id = ConnectionManager.requestId
        ConnectionManager.requestId += 1
        msg_payload = dict(payload)
        msg_payload["requestId"] = req_id

        timer = QTimer()
        timer.setSingleShot(True)

        def _on_timeout():
            with self._pending_lock:
                entry = self._pending_requests.pop(req_id, None)
            timer.deleteLater()
            if entry is not None and on_timeout is not None:
                on_timeout()

        timer.timeout.connect(_on_timeout)
        with self._pending_lock:
            self._pending_requests[req_id] = (on_reply, on_timeout, timer)
        timer.start(timeout_ms)
        self.send_message(msg_payload)
        return req_id

    def resolve_reply(self, message: dict):
        if message.get("type") == "GET_IMAGES" and "data" in message:
            self.set_images(message["data"])

        req_id = message.get("requestId")
        if req_id is None or req_id < 0:
            return
        with self._pending_lock:
            entry = self._pending_requests.pop(req_id, None)
        if entry is None:
            return
        on_reply, on_timeout, timer = entry
        timer.stop()
        timer.deleteLater()
        if message.get("type") == "nop":
            if on_timeout is not None:
                on_timeout()
        elif on_reply is not None:
            on_reply(message)


def link_image(image, conn_manager: ConnectionManager):
    doc = Krita.instance().activeDocument()
    if doc is None:
        return
    depth = int(doc.colorDepth()[1:]) // 2
    size = [doc.width(), doc.height()]
    conn_manager.manually_unlinked.discard(image["name"])
    conn_manager.linked_images[image["name"]] = {
        "type": "document",
        "document": doc,
        "memoryObject": None,
    }
    conn_manager.resize_memory(size[0] * size[1] * depth, image["name"])
    conn_manager.send_link_state()
    if conn_manager.on_link_changed is not None:
        conn_manager.on_link_changed()
    conn_manager.send_request({"data": "", "type": "GET_IMAGES"})
    if conn_manager.on_link_created is not None:
        conn_manager.on_link_created(image["name"])


def link_layer(image, conn_manager: ConnectionManager):
    doc = Krita.instance().activeDocument()
    if doc is None or doc.activeNode() is None:
        return
    depth = int(doc.colorDepth()[1:]) // 2
    size = [doc.width(), doc.height()]
    conn_manager.manually_unlinked.discard(image["name"])
    conn_manager.linked_images[image["name"]] = {
        "type": "layer",
        "document": doc,
        "layer": doc.activeNode(),
        "memoryObject": None,
    }
    conn_manager.resize_memory(size[0] * size[1] * depth, image["name"])
    conn_manager.send_link_state()
    if conn_manager.on_link_changed is not None:
        conn_manager.on_link_changed()
    conn_manager.send_request({"data": "", "type": "GET_IMAGES"})
    if conn_manager.on_link_created is not None:
        conn_manager.on_link_created(image["name"])


def blender_image_as_new_layer(image_object, conn_manager: ConnectionManager, on_done=None, on_error=None):
    doc = Krita.instance().activeDocument()
    if doc is None:
        if on_error is not None:
            on_error("No active Krita document")
        return

    depth = doc.colorDepth()
    pixel_size = {"F32": 4, "F16": 2, "U16": 2, "U8": 1}.get(depth, 1)
    w, h = image_object["size"]
    if w <= 0 or h <= 0:
        if on_error is not None:
            on_error("Blender image has zero size")
        return

    shm_name = "blender-krita" + str(ConnectionManager.port)
    try:
        shm = shared_memory.SharedMemory(name=shm_name, create=True, size=w * h * pixel_size * 4)
    except Exception as e:
        logger.error("Failed allocating shared memory %s: %s", shm_name, e)
        if on_error is not None:
            on_error("Shared memory busy")
        return

    def _on_reply(_msg):
        try:
            active_doc = Krita.instance().activeDocument()
            if active_doc is not None:
                new_layer = active_doc.createNode(image_object["name"] + "__from_blender", "paintLayer")
                active_doc.rootNode().addChildNode(new_layer, None)
                new_layer.setPixelData(shm.buf.tobytes(), 0, 0, w, h)
                active_doc.refreshProjection()
        finally:
            close_and_unlink_shm(shm)
        if on_done is not None:
            on_done()

    def _on_timeout():
        close_and_unlink_shm(shm)
        if on_error is not None:
            on_error("Blender timed out exporting image")

    conn_manager.send_request(
        {
            "type": "IMAGE_TO_LAYER",
            "data": {"image": image_object, "depth": depth},
        },
        on_reply=_on_reply,
        on_timeout=_on_timeout,
    )


def open_as_new_document(image, conn_manager: ConnectionManager, link: bool = False, on_done=None, on_error=None):
    x, y = image["size"]
    if x <= 0 or y <= 0:
        if on_error is not None:
            on_error("Blender image has zero size")
        return
    new_doc = Krita.instance().createDocument(x, y, image["name"], "RGBA", "U8", "", 300.0)
    bckg = new_doc.nodeByName("Background")
    if bckg is not None:
        bckg.remove()
    active_win = Krita.instance().activeWindow()
    if active_win is not None:
        active_win.addView(new_doc)

    def _after_layer():
        if link:
            conn_manager.send_request({"type": "GET_UV_OVERLAY"})
            link_image(image, conn_manager)
        if on_done is not None:
            on_done()

    blender_image_as_new_layer(image, conn_manager, on_done=_after_layer, on_error=on_error)


def change_memory(conn_manager: ConnectionManager):
    """Resize shared memory when document size or bit depth changes."""
    if not conn_manager.connection:
        return
    for image_name, link_object in list(conn_manager.linked_images.items()):
        doc = link_object["document"]
        size = [doc.width(), doc.height()]
        depth = int(doc.colorDepth()[1:]) // 2
        active_image = conn_manager.get_image(image_name)
        if active_image is None or active_image["size"] != size:
            conn_manager.remove_link(image_name, manual=False)
            continue
        conn_manager.resize_memory(size[0] * size[1] * depth, image_name)
    conn_manager.send_request({"data": "", "type": "GET_IMAGES"})


def format_message(msg: object):
    if msg is None:
        return {}
    if isinstance(msg, dict) and "noshow" in msg:
        return {
            "type": msg.get("type"),
            "requestId": msg.get("requestId"),
            "formattedMessage": True,
        }
    return msg
