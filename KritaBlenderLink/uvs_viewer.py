# code inspired by https://krita-artists.org/t/canvas-render-how-to/31540
from __future__ import annotations
import os

from krita import Krita, Selection
from .logger import logger
from .qt_compat import (
    Antialiasing,
    EvResize,
    Format_ARGB32,
    Format_Grayscale8,
    NoFocus,
    NoPen,
    QAbstractScrollArea,
    QBrush,
    QColor,
    QImage,
    QMdiArea,
    QMdiSubWindow,
    QObject,
    QOpenGLWidget,
    QPainter,
    QPainterPath,
    QPen,
    QPointF,
    QPolygonF,
    QTransform,
    QWidget,
    SolidLine,
    WA_TransparentForMouseEvents,
    sip,
)
from .settings import Settings


def doc_key(doc) -> str:
    if doc is None:
        return ""
    fname = doc.fileName()
    if fname:
        return os.path.normcase(os.path.normpath(fname))
    return f"unsaved:{id(doc)}"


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
    if window is None:
        return None
    q_window = window.qwindow()
    if q_window is None:
        return None
    q_stacked_widget = q_window.centralWidget()
    if q_stacked_widget is None:
        return None
    q_mdi_area = q_stacked_widget.findChild(QMdiArea)
    if q_mdi_area is None:
        return None
    for v, q_mdi_view in zip(window.views(), q_mdi_area.subWindowList()):
        if v == view:
            return q_mdi_view.widget()
    return None


def get_transform(view):
    canvas = view.canvas()
    document = view.document()
    if canvas is None or document is None:
        return QTransform()

    zoom = canvas.zoomLevel()
    transform = QTransform()
    ftc = view.flakeToCanvasTransform()
    transform.translate(ftc.dx(), ftc.dy())
    transform.rotate(canvas.rotation())
    transform.translate(document.width() * zoom / 2.0, document.height() * zoom / 2.0)
    sx = -zoom if (hasattr(canvas, "mirror") and canvas.mirror()) else zoom
    transform.scale(sx, zoom)
    return transform


def _build_uv_path(polygons, width: float, height: float) -> QPainterPath:
    path = QPainterPath()
    for p in polygons:
        if not p:
            continue
        poly = QPolygonF()
        for v in p:
            poly.append(QPointF((v[0] - 0.5) * width, (v[1] - 0.5) * height))
        path.addPolygon(poly)
        path.closeSubpath()
    return path


def select_uv_faces_in_krita(doc, polygons, crisp: bool = True) -> bool:
    if doc is None or not polygons:
        return False
    w = doc.width()
    h = doc.height()
    if w <= 0 or h <= 0:
        return False

    mask = QImage(w, h, Format_Grayscale8)
    mask.fill(0)
    painter = QPainter(mask)
    try:
        if not crisp:
            painter.setRenderHint(Antialiasing, True)
        painter.setPen(NoPen)
        painter.setBrush(QBrush(QColor(255, 255, 255)))
        for p in polygons:
            if not p:
                continue
            poly = QPolygonF()
            for v in p:
                poly.append(QPointF(v[0] * w, v[1] * h))
            painter.drawPolygon(poly)
    finally:
        painter.end()

    bpl = mask.bytesPerLine()
    ptr = mask.bits()
    total = mask.sizeInBytes() if hasattr(mask, "sizeInBytes") else mask.byteCount()
    ptr.setsize(total)
    raw_stride = ptr.asstring() if hasattr(ptr, "asstring") else bytes(ptr)
    if bpl == w:
        raw = raw_stride[: w * h]
    else:
        raw = b"".join(raw_stride[y * bpl : y * bpl + w] for y in range(h))

    sel = Selection()
    sel.setPixelData(raw, 0, 0, w, h)
    doc.setSelection(sel)
    doc.refreshProjection()
    return True


class VieportResizeListener(QObject):
    def __init__(self, function):
        super().__init__()
        self.function = function

    def eventFilter(self, obj, e):
        if e.type() == EvResize:
            self.function()
        return super().eventFilter(obj, e)


class UvOverlay(QWidget):
    INSTANCES_SET: list[UvOverlay] = []
    DOC_UVS: dict[str, list[list[tuple[float, float]]]] = {}
    POLYGONS: list[list[tuple[float, float]]] = []
    COLOR = QColor(0, 0, 0, 255)

    def __init__(self, view):
        parent = get_q_view(view)
        self.view = view
        self._q_view = parent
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

        self._uv_path = QPainterPath()
        self.update_stuff()

    def update_stuff(self):
        if sip.isdeleted(self.view):
            return
        document = self.view.document()
        if document is None or sip.isdeleted(document):
            return
        key = doc_key(document)
        polygons = UvOverlay.DOC_UVS.get(key, UvOverlay.POLYGONS)
        self._uv_path = _build_uv_path(polygons, float(document.width()), float(document.height()))
        self.resize_handle()
        self.update()

    def paintEvent(self, e):
        if not Settings.getSetting("showUVs"):
            return
        if self._uv_path.isEmpty() or sip.isdeleted(self.view):
            return

        if self.openGL is not None:
            for c in self.openGL.children():
                if c.isVisible() and c.metaObject().className() == "KisPopupPalette":
                    return

        canvas = self.view.canvas()
        if canvas is None:
            return

        painter = QPainter(self)
        try:
            crisp = Settings.getSetting("crispUVs")
            painter.setRenderHint(Antialiasing, not crisp)
            painter.translate(self.rect().topLeft())
            painter.setTransform(get_transform(self.view), combine=True)

            zoom = canvas.zoomLevel() or 1.0
            pen_weight = Settings.getSetting("uv_width")
            if pen_weight is None:
                pen_weight = 1
            painter.setPen(QPen(UvOverlay.COLOR, 0.5 * pen_weight / zoom, SolidLine))
            painter.drawPath(self._uv_path)
        finally:
            painter.end()

    @staticmethod
    def exportImage():
        krita_instance = Krita.instance()
        document = krita_instance.activeDocument()
        if document is None:
            return None
        w = document.width()
        h = document.height()
        image = QImage(w, h, Format_ARGB32)
        image.fill(0)

        polygons = UvOverlay.DOC_UVS.get(doc_key(document), UvOverlay.POLYGONS)
        path = _build_uv_path(polygons, float(w), float(h))
        painter = QPainter(image)
        try:
            painter.translate(w / 2.0, h / 2.0)
            crisp = Settings.getSetting("crispUVs")
            painter.setRenderHint(Antialiasing, not crisp)
            pen_weight = Settings.getSetting("uv_width")
            if pen_weight is None:
                pen_weight = 1
            painter.setPen(QPen(UvOverlay.COLOR, pen_weight, SolidLine))
            painter.drawPath(path)
        finally:
            painter.end()
        return image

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
        self.setGeometry(x, y, q_canvas.geometry().width(), q_canvas.geometry().height())

    @staticmethod
    def set_polygons(polygons, target_doc=None):
        UvOverlay.POLYGONS = polygons
        if target_doc is not None:
            UvOverlay.DOC_UVS[doc_key(target_doc)] = polygons
        else:
            active_doc = Krita.instance().activeDocument()
            if active_doc is not None:
                UvOverlay.DOC_UVS[doc_key(active_doc)] = polygons

        UvOverlay.INSTANCES_SET = [ov for ov in UvOverlay.INSTANCES_SET if not sip.isdeleted(ov)]
        for ov in UvOverlay.INSTANCES_SET:
            ov.update_stuff()
