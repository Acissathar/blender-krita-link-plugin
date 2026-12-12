# code heavily inspired from https://krita-artists.org/t/canvas-render-how-to/31540
from __future__ import annotations

from .settings import Settings
from .logger import logger
from krita import Krita
from .qt_compat import (
    sip,
    QEvent,
    QObject,
    QPointF,
    Qt,
    QColor,
    QPainter,
    QPen,
    QPolygonF,
    QTransform,
    QImage,
    QAbstractScrollArea,
    QMdiArea,
    QMdiSubWindow,
    QWidget,
    QOpenGLWidget,
    EvResize,
    WA_TransparentForMouseEvents,
    NoFocus,
    Antialiasing,
    NoPen,
    SolidLine,
    Format_ARGB32,
)

def ruler_correction():
    active_win = Krita.instance().activeWindow()
    if active_win is None:
        return [0, 0]
    qwin = active_win.qwindow()
    if qwin is None:
        return [0, 0]
    pobj = qwin.findChild(QMdiSubWindow)
    if pobj is None:
        return [0, 0]

    view = None
    for c in pobj.children():
        if c.metaObject().className() == "KisView":
            view = c
    if view is None:
        return [0, 0]
    x = 0
    y = 0
    for c in view.children():
        if c.metaObject().className() == "KoRuler" and c.isVisible():
            h = c.size().height()
            w = c.size().width()
            if h >= w:
                x = w
            if w >= h:
                y = h
    return [x, y]


def get_q_view(view):
    window = view.window()
    q_window = window.qwindow()
    q_stacked_widget = q_window.centralWidget()
    q_mdi_area = q_stacked_widget.findChild(QMdiArea)
    for v, q_mdi_view in zip(window.views(), q_mdi_area.subWindowList()):
        if v == view:
            return q_mdi_view.widget()


def get_transform(view):
    canvas = view.canvas()
    document = view.document()
    q_view = get_q_view(view)
    if q_view is None:
        logger.warning("get_transform: view is None")
        return QTransform()

    zoom = (canvas.zoomLevel())
    transform = QTransform()

    transform.translate(view.flakeToCanvasTransform().dx(),view.flakeToCanvasTransform().dy())
    transform.rotate(canvas.rotation())

    transform.translate(document.width()*zoom/2,document.height()*zoom/2)

    transform.scale(zoom, zoom)
    return transform


class VieportResizeListener(QObject):
    def __init__(self, function):
        super().__init__()
        self.function = function

    def eventFilter(self, obj, e):
        if e.type() == EvResize:
            logger.debug("VieportResizeListener: resize handle from canvas triggered")
            self.function()
        return super().eventFilter(obj, e)


class UvOverlay(QWidget):
    INSTANCES_SET: list[UvOverlay] = []

    POLYGONS = []
    ACTIVE_VIEW = None
    INSTANCE = None
    COLOR = QColor(0, 0, 0, 255)

    def __init__(self, view):
        parent = get_q_view(view)
        self.view = view
        self.openGL = parent.findChild(QOpenGLWidget)
        super().__init__(parent)
        n = Settings.getSetting("uvColor")
        UvOverlay.COLOR = QColor(n if n is not None else "#ff000000")
        UvOverlay.INSTANCES_SET.append(self)
        self.setObjectName("UVOVERLAY")

        self.setAttribute(WA_TransparentForMouseEvents)
        self.setFocusPolicy(NoFocus)
        q_canvas = parent.findChild(QAbstractScrollArea).viewport()

        self.ls = VieportResizeListener(self.resize_handle)
        q_canvas.installEventFilter(self.ls)

        parent.installEventFilter(self)
        ruler_act = Krita.instance().action("view_ruler")
        if ruler_act is not None:
            ruler_act.triggered.connect(self.resize_handle)
        self._polygons = []
        self.update_stuff()

    def update_stuff(self):
        active_window = Krita.instance().activeWindow()
        if active_window is None or sip.isdeleted(active_window):
            return
        active_view = active_window.activeView()
        if active_view is None or sip.isdeleted(self.view) or sip.isdeleted(active_view) or active_view != self.view:
            return
        document = self.view.document()
        if document is None or sip.isdeleted(document):
            return
        width = float(document.width())
        height = float(document.height())
        self._polygons = []

        for p in UvOverlay.POLYGONS:
            polygon = QPolygonF()
            for v in p:
                polygon.append(QPointF((v[0] - 0.5) * width, (v[1] - 0.5) * height))
            self._polygons.append(polygon)

        self.resize_handle()

    def update_polygons(self, polygons):
        self._polygons = polygons
        self.update()

    def paintEvent(self, e):
        document = self.view.document()
        view = self.view

        if self.openGL is not None:
            for (
                c
            ) in self.openGL.children():  # hide uvs so they dont cover palette popup
                if c.isVisible() and c.metaObject().className() == "KisPopupPalette":
                    return

        canvas = view.canvas()
        painter = QPainter(self)
        show_uv = Settings.getSetting("showUVs")

        if not show_uv:
            return
        try:
            painter.setRenderHint(Antialiasing, True)
            painter.translate(self.rect().topLeft())
            painter.setTransform(get_transform(self.view), combine=True)
            painter.setPen(NoPen)

            document = view.document()
            zoom = (canvas.zoomLevel())
            pen_weight = Settings.getSetting("uv_width") if Settings.getSetting("uv_width") is not None else 1
            painter.setPen(QPen(UvOverlay.COLOR, 0.5 * pen_weight / zoom, SolidLine))
            for p in self._polygons:
                painter.drawPolygon(p)

        finally:
            painter.end()

    @staticmethod
    def exportImage(layer): 
        krita_instance = Krita.instance()
        document = krita_instance.activeDocument()
        if document:
            width = float(document.width())
            height = float(document.height())
            image_data = layer.projectionPixelData(0, 0, document.width(), document.height())

            image = QImage(image_data, document.width(), document.height(), Format_ARGB32)
            logger.debug("exportImage QImage created: %s", image)

            painter = QPainter(image)
            painter.translate(width / 2, height / 2)
            painter.setRenderHint(Antialiasing, True)
            pen_weight = Settings.getSetting("uv_width") if Settings.getSetting("uv_width") is not None else 1
            painter.setPen(QPen(UvOverlay.COLOR, pen_weight, SolidLine))

            for p in UvOverlay.POLYGONS:
                polygon = QPolygonF()
                for v in p:
                    polygon.append(QPointF((v[0] - 0.5) * width, (v[1] - 0.5) * height))
                painter.drawPolygon(polygon)
            painter.end()
            return image

        else:
            return None

    def eventFilter(self, obj, e):
        if e.type() == EvResize:
            self.resize_handle()
        return super().eventFilter(obj, e)

    def resize_handle(self):
        parent = self.parent()
        if parent is None:
            return
        scroll = parent.findChild(QAbstractScrollArea)
        if scroll is None or scroll.viewport() is None:
            return
        q_canvas = scroll.viewport()
        x, y = ruler_correction()
        self.setGeometry(
            x, y, q_canvas.geometry().width(), q_canvas.geometry().height()
        )

    @staticmethod
    def set_polygons(polygons):
        UvOverlay.POLYGONS = []
        for f in polygons:
            pp = []
            for v in f:
                pp.append([v[0], v[1]])
            UvOverlay.POLYGONS.append(pp)

        UvOverlay.INSTANCES_SET = [ov for ov in UvOverlay.INSTANCES_SET if not sip.isdeleted(ov)]
        for ov in UvOverlay.INSTANCES_SET:
            ov.update_stuff()
            ov.update()
