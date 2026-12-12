from ..qt_compat import (
    QHBoxLayout,
    QLabel,
    QMenu,
    QSizePolicy,
    QSpacerItem,
    QWidget,
    SizeExpanding,
    SizeFixed,
    SizeMinimum,
    SizeMinimumExpanding,
    SizePreferred,
)
from krita import Krita
from KritaBlenderLink.connection import (
    ConnectionManager,
    blender_image_as_new_layer,
    link_image,
    link_layer,
    open_as_new_document,
)
from ..logger import logger


class ImageItem(QWidget):
    def __init__(self, image, conn_manager: ConnectionManager, parent=None):
        super().__init__(parent)
        self.image = image
        self.conn_manager = conn_manager
        height = 0
        width = 0
        active_doc = None
        if hasattr(Krita, "instance") and Krita.instance():
            active_doc = Krita.instance().activeDocument()
            if active_doc is not None:
                height = active_doc.height()
                width = active_doc.width()

        self.setObjectName("ListItem")
        sizePolicy1 = QSizePolicy(SizePreferred, SizePreferred)
        self.setSizePolicy(sizePolicy1)
        self.horizontalLayout_2 = QHBoxLayout(self)
        self.horizontalLayout_2.setContentsMargins(0, 0, 0, 0)

        display_name = image["name"]
        link_entry = self.conn_manager.linked_images.get(image["name"])
        if link_entry is not None:
            if link_entry["type"] == "layer" and link_entry.get("layer") is not None:
                display_name = f"{image['name']} [Layer: {link_entry['layer'].name()}]"
            else:
                display_name = f"{image['name']} [Doc]"

        self.label_9 = QLabel(text=display_name, parent=self)
        self.label_9.setObjectName("label_9")
        self.image_size = image["size"]

        if link_entry is not None:
            if link_entry["document"] == active_doc:
                self.label_9.setStyleSheet("font-weight: bold; color: green;")
            else:
                self.label_9.setStyleSheet("font-weight: bold; color: #3a7d3a;")
        elif not (self.image_size[0] == width and self.image_size[1] == height):
            self.label_9.setStyleSheet("color: #cc4444;")

        self.horizontalLayout_2.addWidget(self.label_9)
        size_label = f"{image['size'][0]}x{image['size'][1]}"
        self.label_size = QLabel(text=size_label, parent=self)
        self.label_size.setObjectName("label_size")

        self.horizontalSpacer_2 = QSpacerItem(40, 10, SizeExpanding, SizeMinimum)
        self.horizontalLayout_2.addItem(self.horizontalSpacer_2)
        self.horizontalLayout_2.addWidget(self.label_size)

        self.setSizePolicy(QSizePolicy(SizeMinimumExpanding, SizeFixed))
        self.setLayout(self.horizontalLayout_2)

    def contextMenuEvent(self, event):
        cmenu = QMenu(self)
        cmenu.addSection(self.image["name"])

        openAct = cmenu.addAction("Blender image to new Layer")
        linkImageAct = cmenu.addAction("Link image")
        linkLayerAct = cmenu.addAction("Link Layer/Group Layer")
        unlinkImageAct = cmenu.addAction("Unlink image")
        openAsNewDocumentLinkAct = cmenu.addAction("Open in new document and link")
        openAsNewDocumentAct = cmenu.addAction("Open in new document")

        is_linked = self.image["name"] in self.conn_manager.linked_images
        unlinkImageAct.setDisabled(not is_linked)
        linkImageAct.setDisabled(is_linked)
        linkLayerAct.setDisabled(is_linked)

        width = 0
        height = 0
        has_doc = False
        if hasattr(Krita, "instance") and Krita.instance() and Krita.instance().activeDocument():
            document = Krita.instance().activeDocument()
            height = document.height()
            width = document.width()
            has_doc = True

        if not has_doc:
            openAct.setDisabled(True)
        if not has_doc or not (self.image_size[0] == width and self.image_size[1] == height):
            linkImageAct.setDisabled(True)
            linkLayerAct.setDisabled(True)

        action = cmenu.exec(self.mapToGlobal(event.pos()))
        if action == linkImageAct:
            link_image(self.image, self.conn_manager)
        elif action == linkLayerAct:
            link_layer(self.image, self.conn_manager)
        elif action == unlinkImageAct:
            self.conn_manager.remove_link(self.image["name"], manual=True)
        elif action == openAct:
            blender_image_as_new_layer(self.image, self.conn_manager)
        elif action == openAsNewDocumentAct:
            open_as_new_document(self.image, self.conn_manager, link=False)
        elif action == openAsNewDocumentLinkAct:
            open_as_new_document(self.image, self.conn_manager, link=True)

    def mouseDoubleClickEvent(self, a0) -> None:
        if self.image["name"] in self.conn_manager.linked_images:
            return
        active_doc = (
            Krita.instance().activeDocument()
            if hasattr(Krita, "instance") and Krita.instance()
            else None
        )
        if active_doc is not None and (
            self.image_size[0] == active_doc.width()
            and self.image_size[1] == active_doc.height()
        ):
            link_image(self.image, self.conn_manager)
        else:
            open_as_new_document(self.image, self.conn_manager, link=True)
