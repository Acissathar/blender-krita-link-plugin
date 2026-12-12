from krita import Extension
from krita import Krita, DockWidget, Notifier
from threading import Thread
import os as os
import asyncio
import zlib
from KritaBlenderLink.uvs_viewer import UvOverlay, get_q_view
from .qt_compat import (
    uic,
    sip,
    QColorDialog,
    QByteArray,
    QTimer,
    Qt,
    QColor,
    pyqtSignal,
    Checked,
    Unchecked,
    ShowAlphaChannel,
    HexArgb,
)
import time
import traceback

from .connection import (
    ConnectionManager,
    MessageListener,
    change_memory,
    format_message,
    link_image,
)
from .ui.ImageList import ImageList
from .settings import Settings
from .ImageState import ImageState
from .lb import ColorButtonFilter, Debouncer, close_and_unlink_shm
from .logger import logger

DOCKER_TITLE = "Blender Krita Link"


class BlenderKritaLinkExtension(Extension):
    def __init__(self, parent):
        super().__init__(parent)

    def setup(self):
        pass

    def createActions(self, window):
        window.createAction("sendImage")
        window.createAction("refreshUVs")
        window.createAction("UVsToggleOnOff")


class BlenderKritaLink(DockWidget):
    listen_to_canvas_change = True
    connection: ConnectionManager | None = None
    advancedRefresh = 0  # 0 1 2 0-off 1-on 2-full
    connected_signal = pyqtSignal()
    disconnected_signal = pyqtSignal()
    uv_overlay_signal = pyqtSignal(object)
    uv_select_signal = pyqtSignal(object)
    images_data_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        logger.info("Docker init!!!")
        logger.debug("Settings listenCanvas: %s", Settings.getSetting("listenCanvas"))
        self.connection = ConnectionManager()
        self.avc_connected = False
        self._shortcuts_attached = False
        self.refresh_time = 0
        self.last_doc = None
        self._last_sent_checksums = {}
        self._deferred_send_timer = QTimer(self)
        self._deferred_send_timer.setSingleShot(True)
        self._deferred_send_timer.timeout.connect(lambda: self._send_pixels_now(force=True))
        self.connection.on_link_created = self._on_link_created
        self._live_poll_timer = QTimer(self)
        self._live_poll_timer.setInterval(250)
        self._live_poll_timer.timeout.connect(self._poll_live_changes)
        self._live_poll_timer.start()
        self.connected_signal.connect(self._on_connected_ui)
        self.disconnected_signal.connect(self._on_disconnected_ui)
        self.uv_overlay_signal.connect(self._handle_uv_overlay_ui)
        self.uv_select_signal.connect(self._handle_uv_response_ui)
        self.images_data_signal.connect(self._on_images_data_ui)
        ImageState.instance.onImageDataChange.connect(
            lambda x: [change_memory(self.connection), logger.info("image file changed")]
        )
        ImageState.instance.onPixelsChange.connect(
            lambda x: self.on_update_image(x) and logger.debug("drawed smh")
        )
        app_notifier: Notifier = Krita.instance().notifier()

        app_notifier.imageClosed.connect(lambda: logger.info("image Closed"))
        app_notifier.imageCreated.connect(lambda: logger.info("image Created"))

        app_notifier.viewClosed.connect(lambda: logger.info("view closed!!!"))
        app_notifier.viewCreated.connect(lambda x: logger.info("view Created: %s", x))
        app_notifier.windowCreated.connect(lambda: logger.info("window Created"))
        app_notifier.applicationClosing.connect(lambda: logger.info("app closing"))

        self.setWindowTitle("Blender Krita Link")
        self.central_widget = uic.loadUi(
            os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "BlenderKritaLinkUI.ui"
            )
        )
        self.setWidget(self.central_widget)

        self.central_widget.SendOnDrawCheckbox.setCheckState(
            Checked if Settings.getSetting("listenCanvas") else Unchecked
        )
        self.central_widget.SendOnDrawCheckbox.stateChanged.connect(
            self.on_listen_change
        )

        def on_uv_show(state):
            logger.info("uvshow changed %s", state)
            Settings.setSetting("showUVs", state == 2)
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        self.central_widget.ShowUVCheckbox.setCheckState(
            Checked if Settings.getSetting("showUVs") else Unchecked
        )
        self.central_widget.ShowUVCheckbox.stateChanged.connect(on_uv_show)

        def open_color_dialog():
            color = QColorDialog.getColor(
                initial=QColor(
                    Settings.getSetting("uvColor")
                    if Settings.getSetting("uvColor") is not None
                    else "#000000"
                ),
                options=ShowAlphaChannel,
            )
            if not color.isValid():
                return
            UvOverlay.COLOR = color
            self.central_widget.UVColorButton.setStyleSheet(
                f"background-color: {color.name(HexArgb)};border: 2px solid #000000;"
            )
            Settings.setSetting("uvColor", color.name(HexArgb))

        def wheel_handler(delta):
            color = Settings.getSetting("uvColor")
            color = list(QColor(color).getHsv())
            color[2] += delta.y() // 12
            if color[2] < 0:
                color[2] = 0
            if color[2] > 255:
                color[2] = 255

            c = QColor()
            c.setHsv(color[0], color[1], color[2], color[3])
            logger.debug("uvColor wheel handler Hsv: %s", color)
            UvOverlay.COLOR = c
            color = Settings.setSetting("uvColor", c.name(HexArgb))
            self.central_widget.UVColorButton.setStyleSheet(
                f"background-color: {c.name(HexArgb)};border: 2px solid #000000;"
            )

        self.filter = ColorButtonFilter(open_color_dialog, wheel_handler=wheel_handler)
        c = QColor(
            Settings.getSetting("uvColor")
            if Settings.getSetting("uvColor") is not None
            else "#000000"
        )
        self.central_widget.UVColorButton.setStyleSheet(
            f"background-color: {c.name(HexArgb)};border: 2px solid #000000;"
        )

        def on_port_change(text):
            try:
                new_port = int(text)
            except ValueError:
                return
            if not (1 <= new_port <= 65535):
                return
            try:
                logger.debug(
                    "on_port_change details: conn=%s, new=%s, current=%s",
                    ConnectionManager.connection, new_port, ConnectionManager.port
                )
                if new_port != ConnectionManager.port:
                    self.connection.disconnect()
                    logger.info("disconnecting because port changed")
            except Exception as e:
                logger.error("Error in on_port_change: %s\n%s", e, traceback.format_exc())
            finally:
                ConnectionManager.port = new_port
            Settings.setSetting("port", ConnectionManager.port)
            logger.info("port changed to: %s", ConnectionManager.port)

        self.central_widget.connection_port.setValue(
            ConnectionManager.port
            if Settings.getSetting("port") is None
            else Settings.getSetting("port")
        )
        self.central_widget.connection_port.textChanged.connect(on_port_change)

        def on_width_change(number):
            Settings.setSetting("uv_width", number)

        self.central_widget.uv_width.setValue(
            1
            if Settings.getSetting("uv_width") is None
            else Settings.getSetting("uv_width")
        )
        self.central_widget.uv_width.valueChanged.connect(on_width_change)

        self.select_uvs_debouncer = Debouncer(self.select_uvs, 0.2)
        self.uv_overlay_debouncer = Debouncer(
            self.get_uv_overlay, 0.2, self.attach_uv_viewer
        )
        # creating debounce for clicking send data too many times in a second
        self.send_pixels_debouncer = Debouncer(self.send_pixels, 0.2)

        # self.centralWidget.UVColorButton.clicked.connect(openColorDialog)
        self.central_widget.UVColorButton.installEventFilter(self.filter)

        self.central_widget.ConnectButton.clicked.connect(self.connect_blender)
        self.central_widget.DisconnectButton.clicked.connect(self.connection.disconnect)
        self.central_widget.SendDataButton.clicked.connect(
            lambda: self._send_pixels_now(force=True)
        )
        self.central_widget.RefreshImagesButton.clicked.connect(self.get_image_data)
        self.central_widget.ExportUVButton.clicked.connect(self.uv_to_new_layer)
        self.central_widget.SelectUVIslandsButton.clicked.connect(
            self.select_uvs_debouncer.cal
        )
        self.central_widget.UVOverlayButton.clicked.connect(
            self.uv_overlay_debouncer.cal
        )

        # here is the issue
        ImageList(parent=self.central_widget.ImagesFrame, con_manager=self.connection)
        self.central_widget.ImagesFrame.layout().addWidget(ImageList.instance)

        app_notifier.viewCreated.connect(self.attach_uv_viewer)
        app_notifier.viewCreated.connect(self.attach_shortcuts_listeners)

        logger.debug("central_widget details: %s %s", self.central_widget, self.central_widget.ConnectButton)
        logger.debug(
            "UI file path: %s",
            os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "BlenderKritaLinkUI.ui"
            )
        )

        def image_search_change(text: str):
            logger.debug("search change: %s", text)
            ImageList.instance.update_images_list(ImageList.image_list, text)

        self.central_widget.image_search.textChanged.connect(image_search_change)
        self.last_send_pixels_time = 0
        MessageListener("SELECT_UVS", self.uv_select_signal.emit)
        MessageListener("GET_UV_OVERLAY", self.uv_overlay_signal.emit)
        MessageListener("REFRESH", self.refresh_handle)

        attach_watch = QTimer(self)
        attach_watch.setInterval(300)
        attach_watch.timeout.connect(self.attach_uv_viewer)
        attach_watch.start()

        def watch_disable():
            self.central_widget.DisconnectButton.setEnabled(
                self.connection.connection is not None
            )
            self.central_widget.ConnectButton.setEnabled(
                self.connection.connection is None
            )
            self.central_widget.blender_images.setEnabled(
                self.connection.connection is not None
            )
            self.central_widget.uvs.setEnabled(self.connection.connection is not None)

            doc = Krita.instance().activeDocument()
            link_in_doc = (
                len(
                    [
                        (key, value)
                        for key, value in self.connection.linked_images.items()
                        if value["document"] == doc
                    ]
                )
                > 0
            )
            self.central_widget.SendDataButton.setEnabled(link_in_doc)

        disable_timer = QTimer(self)
        disable_timer.setInterval(100)
        disable_timer.timeout.connect(watch_disable)
        disable_timer.start()

    def refresh_handle(self, message):
        self.refresh_time = 0

    def attach_shortcuts_listeners(self):
        if self._shortcuts_attached:
            return
        self._shortcuts_attached = True
        logger.info("onviewcreated, attaching shortcuts listeners...")

        def uv_show_toggle(_):
            toggled_state = not Settings.getSetting("showUVs")
            Settings.setSetting("showUVs", toggled_state)
            self.central_widget.ShowUVCheckbox.setCheckState(Checked if toggled_state else Unchecked)
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        for act_name, handler in (
            ("UVsToggleOnOff", uv_show_toggle),
            ("sendImage", self.send_pixels_debouncer.cal),
            ("refreshUVs", self.uv_overlay_debouncer.cal),
        ):
            act = Krita.instance().action(act_name)
            if act is not None:
                act.triggered.connect(handler)

        Krita.instance().notifier().viewClosed.connect(self.get_image_data)
        Krita.instance().notifier().imageClosed.connect(self.get_image_data)

    def connect_blender(self):
        self.connection.connect(
            self.connected_signal.emit,
            self.disconnected_signal.emit,
        )
        active_win = Krita.instance().activeWindow()
        if active_win is not None and not self.avc_connected:
            active_win.qwindow().activeViewChanged.connect(self.active_view_changed)
            logger.info("connected krita to blender active view changed")
            self.avc_connected = True

    def _on_connected_ui(self):
        self.central_widget.ConnectionStatus.setText("Status: blender connected")
        Thread(target=self.get_image_data, daemon=True).start()

    def _on_disconnected_ui(self):
        self._last_sent_checksums.clear()
        self.central_widget.ConnectionStatus.setText("Status: blender disconnected")
        UvOverlay.set_polygons([])
        ImageList.instance.clear_signal.emit()

    def _on_link_created(self, image_name: str):
        for k in list(self._last_sent_checksums.keys()):
            if k[0] == image_name:
                del self._last_sent_checksums[k]
        self._schedule_send(delay_ms=0, force=True)

    def _schedule_send(self, delay_ms: int = 0, force: bool = True):
        if delay_ms <= 0:
            self._deferred_send_timer.stop()
            self._send_pixels_now(force=force)
        else:
            self._deferred_send_timer.start(delay_ms)

    def _poll_live_changes(self):
        if self.connection is None or self.connection.connection is None:
            return
        if not Settings.getSetting("listenCanvas"):
            return
        doc = Krita.instance().activeDocument()
        if doc is None:
            return
        if doc.width() * doc.height() > 2048 * 2048:
            return
        if not any(v["document"] == doc for v in self.connection.linked_images.values()):
            return
        self._send_pixels_now(force=False)

    def get_image_data(self):
        if self.connection is None or self.connection.connection is None:
            return
        logger.info(
            "get_image_data log: linked_doc=%s inside_docs=%s",
            self.connection.linked_document,
            self.connection.linked_document in Krita.instance().documents(),
        )
        try:
            images = asyncio.run(self.connection.request({"type": "GET_IMAGES"}))
        except Exception as e:
            logger.warning("get_image_data failed: %s", e)
            return
        if images and "data" in images:
            self.images_data_signal.emit(images["data"])

    def _on_images_data_ui(self, data):
        self.central_widget.image_search.setText("")
        open_docs = Krita.instance().documents()
        for image_name, img in list(self.connection.linked_images.items()):
            if img["document"] not in open_docs:
                close_and_unlink_shm(img.get("memoryObject"))
                del self.connection.linked_images[image_name]
        doc = Krita.instance().activeDocument()
        if doc is not None and doc.fileName():
            doc_name = os.path.basename(doc.fileName())
            doc_size = [doc.width(), doc.height()]
            already_linked = any(v["document"] == doc for v in self.connection.linked_images.values())
            if (
                not already_linked
                and doc_name not in self.connection.linked_images
                and doc_name not in self.connection.manually_unlinked
            ):
                match_img = next(
                    (img for img in data if img.get("name") == doc_name and img.get("size") == doc_size),
                    None,
                )
                if match_img is not None:
                    link_image(match_img, self.connection)
        ImageList.instance.refresh_signal.emit(data)

    def refresh_document(self, doc):
        root_node = doc.rootNode()
        if root_node and len(root_node.childNodes()) > 0:
            root_node.setBlendingMode(root_node.blendingMode())

    def _dispatch_pixels(self, depth, size, items_with_names):
        def write_mem():
            try:
                for _name, pixelBytes, mem_obj in items_with_names:
                    self.connection.write_memory(pixelBytes, mem_obj)

                if self.refresh_time < time.time() - 3:
                    self.refresh_time = time.time()
                    self.connection.send_message(
                        {
                            "type": "REFRESH",
                            "depth": depth,
                            "requestId": 2137,
                            "data": {
                                "size": size,
                                "names": [name for name, _, _ in items_with_names],
                            },
                        }
                    )
            except Exception as e:
                logger.error("Error writing/sending pixels: %s\n%s", e, traceback.format_exc())

        Thread(target=write_mem, daemon=True).start()

    def _send_pixels_now(self, force: bool = True):
        if self.connection is None or self.connection.connection is None:
            return
        doc = Krita.instance().activeDocument()
        if doc is None:
            return

        dupa_list = [
            (key, value)
            for key, value in list(self.connection.linked_images.items())
            if value["document"] == doc
        ]
        if not dupa_list:
            return

        size = [doc.width(), doc.height()]
        for key, _value in dupa_list:
            blender_image = self.connection.get_image(key)
            if blender_image is None or blender_image["size"] != size:
                self.connection.remove_link(key, manual=False)
                return

            if self.advancedRefresh == 1:
                self.refresh_document(doc)
            elif self.advancedRefresh == 2:
                doc.refreshProjection()

        depth = doc.colorDepth()
        items = []
        for key, value in dupa_list:
            if value["type"] == "layer":
                pixelBytes = value["layer"].projectionPixelData(0, 0, size[0], size[1])
            else:
                pixelBytes = doc.pixelData(0, 0, size[0], size[1])
            raw = pixelBytes.data() if hasattr(pixelBytes, "data") else bytes(pixelBytes)
            sig = (len(raw), zlib.adler32(raw))
            cache_key = (key, id(doc))
            if not force and self._last_sent_checksums.get(cache_key) == sig:
                continue
            self._last_sent_checksums[cache_key] = sig
            items.append((key, raw, value["memoryObject"]))

        if items:
            self._dispatch_pixels(depth, size, items)

    def send_pixels(self):
        if self.connection is None:
            return
        delay = int(self.central_widget.send_delay.value() * 1000)
        self._schedule_send(delay_ms=delay, force=True)

    def on_listen_change(self, checked):
        logger.info("draw Listen changed: %s", checked)
        Settings.setSetting("listenCanvas", checked == 2)

    def on_update_image(self, x):
        logger.debug("listenCanvas: %s", Settings.getSetting("listenCanvas"))
        if not Settings.getSetting("listenCanvas"):
            return
        if x["paint"]:
            delay_ms = max(80, int(self.central_widget.send_delay.value() * 1000))
        else:
            delay_ms = 250
        self._schedule_send(delay_ms=delay_ms, force=True)

    def canvasChanged(self, canvas):
        logger.debug("something Happened on canvas")

    def active_view_changed(self):
        logger.info("active view changed")
        self.get_image_data()
        self.attach_uv_viewer()

    def attach_uv_viewer(self):
        active_window = Krita.instance().activeWindow()
        if active_window is None:
            return
        active_view = active_window.activeView()
        if active_view is None or active_view.window() is None:
            return
        qv = get_q_view(active_view)
        if qv is None:
            return
        overlay = qv.findChild(UvOverlay, "UVOVERLAY")

        if overlay is not None:
            return

        if active_view.document() is None:
            return
        my_overlay = UvOverlay(active_view)
        my_overlay.show()

    def select_uvs(self):
        uvs = asyncio.run(self.connection.request({"type": "SELECT_UVS"}))
        logger.debug("select_uvs: %s", format_message(uvs))

    def get_uv_overlay(self):
        asyncio.run(self.connection.request({"type": "GET_UV_OVERLAY"}))

    def _handle_uv_response_ui(self, message):
        doc = Krita.instance().activeDocument()
        if doc is None:
            return
        action = Krita.instance().action("select_shapes")
        width_height = [doc.width(), doc.height()]
        faces = message["data"]
        if action is not None:
            logger.debug("action 'select_shapes' exists, triggering select")
            for g in faces:
                for f in g:
                    f[0] *= width_height[0]
                    f[1] *= width_height[1]
            action.setData(faces)
            action.trigger()
            action.setData([])

    def uv_to_new_layer(self):
        krita_instance = Krita.instance()
        document = krita_instance.activeDocument()
        if document:
            new_layer = document.createNode("UV_layer", "paintLayer")
            document.rootNode().addChildNode(new_layer, None)
            image = UvOverlay.exportImage(new_layer)

            ptr = image.bits()
            size = image.sizeInBytes() if hasattr(image, "sizeInBytes") else image.byteCount()
            ptr.setsize(size)
            raw_bytes = ptr.asstring() if hasattr(ptr, "asstring") else bytes(ptr)
            new_layer.setPixelData(
                QByteArray(raw_bytes), 0, 0, document.width(), document.height()
            )

            document.refreshProjection()

    def _handle_uv_overlay_ui(self, message):
        logger.debug("handle_uv_overlay")
        UvOverlay.set_polygons(message["data"])
        for ov in UvOverlay.INSTANCES_SET:
            if not sip.isdeleted(ov):
                ov.update_stuff()
