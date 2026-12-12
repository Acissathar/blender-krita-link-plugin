import os
import time
import traceback
import zlib

from krita import DockWidget, Extension, Krita, Notifier
from KritaBlenderLink.uvs_viewer import (
    UvOverlay,
    get_q_view,
    select_uv_faces_in_krita,
)
from .ImageState import ImageState
from .connection import ConnectionManager, change_memory, link_image
from .lb import ColorButtonFilter, close_and_unlink_shm, decode_uv_payload
from .logger import logger
from .qt_compat import (
    Checked,
    HexArgb,
    QByteArray,
    QCheckBox,
    QColor,
    QColorDialog,
    QTimer,
    ShowAlphaChannel,
    Unchecked,
    pyqtSignal,
    sip,
    uic,
)
from .settings import Settings
from .ui.ImageList import ImageList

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
    connected_signal = pyqtSignal()
    disconnected_signal = pyqtSignal()
    message_signal = pyqtSignal(object)

    def __init__(self):
        super().__init__()
        logger.info("Docker init")
        self.connection = ConnectionManager(on_message_cb=self.message_signal.emit)
        self.connection.on_link_created = self._on_link_created
        self.connection.on_link_changed = self._update_ui_state

        self.avc_connected = False
        self._shortcuts_attached = False
        self._in_flight = False
        self._dirty = False
        self._dirty_force = False
        self._last_sent_checksums = {}

        self.connected_signal.connect(self._on_connected_ui)
        self.disconnected_signal.connect(self._on_disconnected_ui)
        self.message_signal.connect(self._on_message_ui)

        self._inflight_timeout_timer = QTimer(self)
        self._inflight_timeout_timer.setSingleShot(True)
        self._inflight_timeout_timer.setInterval(3000)
        self._inflight_timeout_timer.timeout.connect(self._on_inflight_timeout)

        self._safety_poll_timer = QTimer(self)
        self._safety_poll_timer.setInterval(1000)
        self._safety_poll_timer.timeout.connect(self._poll_safety_net)
        self._safety_poll_timer.start()

        self._reconnect_timer = QTimer(self)
        self._reconnect_timer.setInterval(2000)
        self._reconnect_timer.timeout.connect(self._try_auto_connect)

        ImageState.instance.onImageDataChange.connect(
            lambda _x: change_memory(self.connection)
        )
        ImageState.instance.onCanvasEdited.connect(self._on_canvas_edited)

        app_notifier: Notifier = Krita.instance().notifier()
        app_notifier.viewCreated.connect(self._on_view_created)
        app_notifier.viewClosed.connect(self.get_image_data)
        app_notifier.imageClosed.connect(self.get_image_data)

        self.setWindowTitle(DOCKER_TITLE)
        self.central_widget = uic.loadUi(
            os.path.join(
                os.path.dirname(os.path.realpath(__file__)), "BlenderKritaLinkUI.ui"
            )
        )
        self.setWidget(self.central_widget)

        self.auto_connect_checkbox = QCheckBox("Auto-connect", self.central_widget)
        self.auto_connect_checkbox.setToolTip("Automatically connect to Blender on startup and retry if disconnected")
        self.auto_connect_checkbox.setCheckState(
            Checked if Settings.getSetting("autoConnect") else Unchecked
        )
        self.auto_connect_checkbox.stateChanged.connect(self._on_auto_connect_changed)
        self.central_widget.connection.layout().addWidget(self.auto_connect_checkbox)

        self.crisp_uv_checkbox = QCheckBox("Crisp UVs (pixel art)", self.central_widget)
        self.crisp_uv_checkbox.setToolTip("Disable antialiasing on UV overlay and UV face selection")
        self.crisp_uv_checkbox.setCheckState(
            Checked if Settings.getSetting("crispUVs") else Unchecked
        )
        self.crisp_uv_checkbox.stateChanged.connect(self._on_crisp_uv_changed)
        self.central_widget.uvs.layout().addWidget(self.crisp_uv_checkbox)

        self.central_widget.SendOnDrawCheckbox.setCheckState(
            Checked if Settings.getSetting("listenCanvas") else Unchecked
        )
        self.central_widget.SendOnDrawCheckbox.stateChanged.connect(self.on_listen_change)

        def on_uv_show(state):
            Settings.setSetting("showUVs", state == 2)
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        self.central_widget.ShowUVCheckbox.setCheckState(
            Checked if Settings.getSetting("showUVs") else Unchecked
        )
        self.central_widget.ShowUVCheckbox.stateChanged.connect(on_uv_show)

        def open_color_dialog():
            cur = Settings.getSetting("uvColor") or "#ff000000"
            color = QColorDialog.getColor(initial=QColor(cur), options=ShowAlphaChannel)
            if not color.isValid():
                return
            UvOverlay.COLOR = color
            self.central_widget.UVColorButton.setStyleSheet(
                f"background-color: {color.name(HexArgb)};border: 2px solid #000000;"
            )
            Settings.setSetting("uvColor", color.name(HexArgb))
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        def wheel_handler(delta):
            cur = Settings.getSetting("uvColor") or "#ff000000"
            color = list(QColor(cur).getHsv())
            color[2] = max(0, min(255, color[2] + delta.y() // 12))
            c = QColor()
            c.setHsv(color[0], color[1], color[2], color[3])
            UvOverlay.COLOR = c
            Settings.setSetting("uvColor", c.name(HexArgb))
            self.central_widget.UVColorButton.setStyleSheet(
                f"background-color: {c.name(HexArgb)};border: 2px solid #000000;"
            )
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        self.filter = ColorButtonFilter(open_color_dialog, wheel_handler=wheel_handler)
        init_color = QColor(Settings.getSetting("uvColor") or "#ff000000")
        self.central_widget.UVColorButton.setStyleSheet(
            f"background-color: {init_color.name(HexArgb)};border: 2px solid #000000;"
        )
        self.central_widget.UVColorButton.installEventFilter(self.filter)

        def on_port_finished():
            new_port = int(self.central_widget.connection_port.value())
            if new_port != ConnectionManager.port:
                if self.connection.connection is not None:
                    self.connection.disconnect()
                ConnectionManager.port = new_port
            Settings.setSetting("port", ConnectionManager.port)
            logger.info("port set to: %s", ConnectionManager.port)

        self.central_widget.connection_port.setValue(
            ConnectionManager.port
            if Settings.getSetting("port") is None
            else int(Settings.getSetting("port"))
        )
        self.central_widget.connection_port.editingFinished.connect(on_port_finished)

        self.central_widget.uv_width.setValue(
            1 if Settings.getSetting("uv_width") is None else Settings.getSetting("uv_width")
        )
        self.central_widget.uv_width.valueChanged.connect(
            lambda n: (
                Settings.setSetting("uv_width", n),
                [uo.update() for uo in UvOverlay.INSTANCES_SET if not sip.isdeleted(uo)],
            )
        )

        self.central_widget.ConnectButton.clicked.connect(self.connect_blender)
        self.central_widget.DisconnectButton.clicked.connect(self._on_manual_disconnect)
        self.central_widget.SendDataButton.clicked.connect(lambda: self._request_send(force=True))
        self.central_widget.RefreshImagesButton.clicked.connect(self.get_image_data)
        self.central_widget.ExportUVButton.clicked.connect(self.uv_to_new_layer)
        self.central_widget.SelectUVIslandsButton.clicked.connect(self.select_uvs)
        self.central_widget.UVOverlayButton.clicked.connect(self.get_uv_overlay)

        ImageList(parent=self.central_widget.ImagesFrame, con_manager=self.connection)
        self.central_widget.ImagesFrame.layout().addWidget(ImageList.instance)

        self.central_widget.image_search.textChanged.connect(ImageList.instance.set_filter)

        self._update_ui_state()
        if Settings.getSetting("autoConnect"):
            self._reconnect_timer.start()
            QTimer.singleShot(300, self._try_auto_connect)

    def _on_auto_connect_changed(self, state):
        enabled = state == 2
        Settings.setSetting("autoConnect", enabled)
        if enabled:
            self._reconnect_timer.start()
            self._try_auto_connect()
        else:
            self._reconnect_timer.stop()

    def _on_crisp_uv_changed(self, state):
        Settings.setSetting("crispUVs", state == 2)
        for uo in UvOverlay.INSTANCES_SET:
            if not sip.isdeleted(uo):
                uo.update()

    def _try_auto_connect(self):
        if not Settings.getSetting("autoConnect"):
            return
        if self.connection.connection is None:
            self.central_widget.ConnectionStatus.setText(
                f"Status: waiting for Blender (port {ConnectionManager.port})..."
            )
            self.connect_blender()

    def _on_manual_disconnect(self):
        self._reconnect_timer.stop()
        self.connection.disconnect()

    def _update_ui_state(self):
        connected = self.connection is not None and self.connection.connection is not None
        self.central_widget.DisconnectButton.setEnabled(connected)
        self.central_widget.ConnectButton.setEnabled(not connected)
        self.central_widget.blender_images.setEnabled(connected)
        self.central_widget.uvs.setEnabled(connected)

        doc = Krita.instance().activeDocument()
        link_in_doc = connected and doc is not None and any(
            value["document"] == doc for value in self.connection.linked_images.values()
        )
        self.central_widget.SendDataButton.setEnabled(link_in_doc)

    def _on_view_created(self, view=None):
        self.attach_uv_viewer()
        self.attach_shortcuts_listeners()
        if view is not None:
            ImageState.instance.attach_to_widget(get_q_view(view))
        else:
            win = Krita.instance().activeWindow()
            if win is not None and win.activeView() is not None:
                ImageState.instance.attach_to_widget(get_q_view(win.activeView()))
        self._update_ui_state()

    def attach_shortcuts_listeners(self):
        if self._shortcuts_attached:
            return
        self._shortcuts_attached = True

        def uv_show_toggle(_=False):
            toggled = not Settings.getSetting("showUVs")
            Settings.setSetting("showUVs", toggled)
            self.central_widget.ShowUVCheckbox.setCheckState(Checked if toggled else Unchecked)
            for uo in UvOverlay.INSTANCES_SET:
                if not sip.isdeleted(uo):
                    uo.update()

        for act_name, handler in (
            ("UVsToggleOnOff", uv_show_toggle),
            ("sendImage", lambda _=False: self._request_send(force=True)),
            ("refreshUVs", lambda _=False: self.get_uv_overlay()),
        ):
            act = Krita.instance().action(act_name)
            if act is not None:
                act.triggered.connect(handler)

    def connect_blender(self):
        self.connection.connect(
            self.connected_signal.emit,
            self.disconnected_signal.emit,
        )
        active_win = Krita.instance().activeWindow()
        if active_win is not None and not self.avc_connected:
            active_win.qwindow().activeViewChanged.connect(self.active_view_changed)
            self.avc_connected = True

    def _on_connected_ui(self):
        self._in_flight = False
        self._dirty = False
        self._inflight_timeout_timer.stop()
        self._reconnect_timer.stop()
        self.central_widget.ConnectionStatus.setText("Status: connected")
        self._update_ui_state()
        self.get_image_data()

    def _on_disconnected_ui(self):
        self._in_flight = False
        self._dirty = False
        self._inflight_timeout_timer.stop()
        self._last_sent_checksums.clear()
        if Settings.getSetting("autoConnect"):
            self.central_widget.ConnectionStatus.setText(
                f"Status: waiting for Blender (port {ConnectionManager.port})..."
            )
            if not self._reconnect_timer.isActive():
                self._reconnect_timer.start()
        else:
            self.central_widget.ConnectionStatus.setText("Status: blender disconnected")
        UvOverlay.set_polygons([])
        ImageList.instance.clear_signal.emit()
        self._update_ui_state()

    def _on_message_ui(self, message):
        if not isinstance(message, dict) or "type" not in message:
            return
        self.connection.resolve_reply(message)
        msg_type = message["type"]
        if msg_type == "REFRESH":
            self._on_refresh_ack()
        elif msg_type == "GET_IMAGES" and "data" in message:
            self._on_images_data_ui(message["data"])
        elif msg_type == "GET_UV_OVERLAY" and "data" in message:
            self._handle_uv_overlay_ui(message["data"])
        elif msg_type == "SELECT_UVS" and "data" in message:
            self._handle_uv_response_ui(message["data"])

    def _on_link_created(self, image_name: str):
        for k in list(self._last_sent_checksums.keys()):
            if k[0] == image_name:
                del self._last_sent_checksums[k]
        self._request_send(force=True)

    def get_image_data(self):
        if self.connection is None or self.connection.connection is None:
            return
        self.connection.send_request(
            {"type": "GET_IMAGES", "data": ""},
            on_timeout=lambda: self.central_widget.ConnectionStatus.setText(
                "Status: Blender busy (GET_IMAGES timeout)"
            ),
        )

    def _on_images_data_ui(self, data):
        open_docs = Krita.instance().documents()
        removed_any = False
        for image_name, img in list(self.connection.linked_images.items()):
            if img["document"] not in open_docs:
                close_and_unlink_shm(img.get("memoryObject"))
                del self.connection.linked_images[image_name]
                removed_any = True
        if removed_any:
            self.connection.send_link_state()

        doc = Krita.instance().activeDocument()
        if doc is not None and doc.fileName():
            doc_norm = os.path.normcase(os.path.normpath(doc.fileName()))
            doc_size = [doc.width(), doc.height()]
            already_linked = any(v["document"] == doc for v in self.connection.linked_images.values())
            if not already_linked:
                for img in data:
                    kp = img.get("kra_path")
                    if not kp:
                        continue
                    if (
                        os.path.normcase(os.path.normpath(kp)) == doc_norm
                        and img.get("size") == doc_size
                        and img["name"] not in self.connection.linked_images
                        and img["name"] not in self.connection.manually_unlinked
                    ):
                        link_image(img, self.connection)
                        break

        ImageList.instance.update_images_list(data, self.central_widget.image_search.text())
        self._update_ui_state()

    def _on_canvas_edited(self, is_paint: bool):
        if not Settings.getSetting("listenCanvas"):
            return
        if self.connection is None or self.connection.connection is None:
            return
        delay = 0 if is_paint else 150
        QTimer.singleShot(delay, self._on_fast_change)

    def _on_fast_change(self):
        doc = Krita.instance().activeDocument()
        if doc is None or self.connection is None or self.connection.connection is None:
            return
        if not any(v["document"] == doc for v in self.connection.linked_images.values()):
            return
        try:
            doc.waitForDone()
        except Exception:
            pass
        self._request_send(force=False)

    def _poll_safety_net(self):
        if not Settings.getSetting("listenCanvas"):
            return
        if self.connection is None or self.connection.connection is None:
            return
        doc = Krita.instance().activeDocument()
        if doc is None:
            return
        if not any(v["document"] == doc for v in self.connection.linked_images.values()):
            return
        self._request_send(force=False)

    def _on_refresh_ack(self):
        self._inflight_timeout_timer.stop()
        self._in_flight = False
        if self._dirty:
            force = self._dirty_force
            self._dirty = False
            self._dirty_force = False
            self._request_send(force=force)

    def _on_inflight_timeout(self):
        self._in_flight = False
        self.central_widget.ConnectionStatus.setText("Status: Blender busy / sync timeout")
        if self._dirty:
            force = self._dirty_force
            self._dirty = False
            self._dirty_force = False
            self._request_send(force=force)

    def _request_send(self, force: bool = False):
        if self.connection is None or self.connection.connection is None:
            return
        if self._in_flight:
            self._dirty = True
            self._dirty_force = self._dirty_force or force
            return

        doc = Krita.instance().activeDocument()
        if doc is None:
            return

        linked_items = [
            (key, value)
            for key, value in list(self.connection.linked_images.items())
            if value["document"] == doc
        ]
        if not linked_items:
            return

        size = [doc.width(), doc.height()]
        for key, _value in linked_items:
            blender_image = self.connection.get_image(key)
            if blender_image is None or blender_image["size"] != size:
                self.central_widget.ConnectionStatus.setText(
                    f"Status: unlinked {key} (size mismatch)"
                )
                self.connection.remove_link(key, manual=False)
                return

        depth = doc.colorDepth()
        items_to_send = []
        for key, value in linked_items:
            if value["type"] == "layer" and value.get("layer") is not None:
                pixel_bytes = value["layer"].projectionPixelData(0, 0, size[0], size[1])
            else:
                pixel_bytes = doc.pixelData(0, 0, size[0], size[1])
            raw = pixel_bytes.data() if hasattr(pixel_bytes, "data") else bytes(pixel_bytes)
            sig = (len(raw), zlib.crc32(raw))
            cache_key = (key, id(doc))
            if not force and self._last_sent_checksums.get(cache_key) == sig:
                continue
            self._last_sent_checksums[cache_key] = sig
            items_to_send.append((key, raw, value["memoryObject"]))

        if not items_to_send:
            return

        for _name, raw, mem_obj in items_to_send:
            self.connection.write_memory(raw, mem_obj)

        self._in_flight = True
        self._dirty = False
        self._dirty_force = False
        self._inflight_timeout_timer.start()
        self.connection.send_message(
            {
                "type": "REFRESH",
                "depth": depth,
                "requestId": -1,
                "data": {
                    "size": size,
                    "names": [name for name, _, _ in items_to_send],
                },
            }
        )

    def on_listen_change(self, checked):
        Settings.setSetting("listenCanvas", checked == 2)

    def active_view_changed(self):
        self.attach_uv_viewer()
        win = Krita.instance().activeWindow()
        if win is not None and win.activeView() is not None:
            ImageState.instance.attach_to_widget(get_q_view(win.activeView()))
        self._update_ui_state()
        self.get_image_data()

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
        ImageState.instance.attach_to_widget(qv)
        if qv.findChild(UvOverlay, "UVOVERLAY") is not None:
            return
        if active_view.document() is None:
            return
        my_overlay = UvOverlay(active_view)
        my_overlay.show()

    def select_uvs(self):
        self.connection.send_request(
            {"type": "SELECT_UVS", "data": ""},
            on_timeout=lambda: self.central_widget.ConnectionStatus.setText(
                "Status: Blender busy (Select UVs timeout)"
            ),
        )

    def get_uv_overlay(self):
        self.attach_uv_viewer()
        self.connection.send_request(
            {"type": "GET_UV_OVERLAY", "data": ""},
            on_timeout=lambda: self.central_widget.ConnectionStatus.setText(
                "Status: Blender busy (UV Refresh timeout)"
            ),
        )

    def _handle_uv_response_ui(self, data):
        doc = Krita.instance().activeDocument()
        if doc is None:
            return
        faces = decode_uv_payload(data)
        if not faces:
            self.central_widget.ConnectionStatus.setText(
                "Status: no UV faces selected in Blender Edit Mode"
            )
            return
        crisp = bool(Settings.getSetting("crispUVs"))
        select_uv_faces_in_krita(doc, faces, crisp=crisp)

    def uv_to_new_layer(self):
        document = Krita.instance().activeDocument()
        if document is None:
            return
        new_layer = document.createNode("UV_layer", "paintLayer")
        document.rootNode().addChildNode(new_layer, None)
        image = UvOverlay.exportImage()
        if image is None:
            return
        ptr = image.bits()
        size = image.sizeInBytes() if hasattr(image, "sizeInBytes") else image.byteCount()
        ptr.setsize(size)
        raw_bytes = ptr.asstring() if hasattr(ptr, "asstring") else bytes(ptr)
        new_layer.setPixelData(QByteArray(raw_bytes), 0, 0, document.width(), document.height())
        document.refreshProjection()

    def _handle_uv_overlay_ui(self, data):
        polygons = decode_uv_payload(data)
        UvOverlay.set_polygons(polygons)

    def canvasChanged(self, canvas):
        pass
