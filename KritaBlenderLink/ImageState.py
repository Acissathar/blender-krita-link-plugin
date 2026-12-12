from krita import Krita, Notifier
from .qt_compat import (
    EvKeyRelease,
    EvMouseButtonRelease,
    EvTabletRelease,
    EvTouchEnd,
    Key_Enter,
    Key_Return,
    LeftButton,
    QObject,
    QWidget,
    pyqtSignal,
    sip,
)
from .logger import logger

_CANVAS_CLASSES = ("KisOpenGLCanvas2", "KisQPainterCanvas")


class ImageState(QObject):
    onCanvasEdited = pyqtSignal(bool)
    onImageDataChange = pyqtSignal(object)
    instance = None

    def __init__(self) -> None:
        logger.info("init ImageState....")
        super().__init__()
        ImageState.instance = self
        self.data = {}
        self._actions_hooked = False
        self._attached_canvases: list[QWidget] = []

        app_notifier: Notifier = Krita.instance().notifier()
        app_notifier.setActive(True)
        app_notifier.windowCreated.connect(self.setup_listening)
        app_notifier.imageCreated.connect(lambda _x: self.set_data(self.get_data()))

    def get_data(self):
        document = Krita.instance().activeDocument()
        if document is None:
            return {}
        return {
            "colorProfile": document.colorProfile(),
            "colorModel": document.colorModel(),
            "colorDepth": document.colorDepth(),
            "size": [document.width(), document.height()],
        }

    def set_data(self, data):
        self.data = data

    def on_properties_change(self):
        new_data = self.get_data()
        if new_data != self.data:
            self.onImageDataChange.emit(new_data)
        self.data = new_data

    def setup_listening(self):
        if self._actions_hooked:
            return
        self._actions_hooked = True

        for act_name in ("edit_undo", "edit_redo"):
            act = Krita.instance().action(act_name)
            if act is not None:
                act.triggered.connect(lambda _=False: self.onCanvasEdited.emit(False))

        props_act = Krita.instance().action("image_properties")
        if props_act is not None:
            props_act.triggered.connect(self.on_properties_change)

    def attach_to_widget(self, q_view: QWidget | None):
        if q_view is None or sip.isdeleted(q_view):
            return
        self._attached_canvases = [w for w in self._attached_canvases if not sip.isdeleted(w)]
        for child in q_view.findChildren(QWidget):
            cls_name = child.metaObject().className()
            if cls_name in _CANVAS_CLASSES and child not in self._attached_canvases:
                child.installEventFilter(self)
                self._attached_canvases.append(child)
                logger.debug("Installed event filter on canvas widget %s", cls_name)

    def eventFilter(self, obj, event):
        ev_type = event.type()
        if ev_type == EvTabletRelease or ev_type == EvTouchEnd:
            self.onCanvasEdited.emit(True)
        elif ev_type == EvMouseButtonRelease and event.button() == LeftButton:
            self.onCanvasEdited.emit(True)
        elif ev_type == EvKeyRelease and event.key() in (Key_Return, Key_Enter):
            self.onCanvasEdited.emit(True)
        return False


ImageState()
