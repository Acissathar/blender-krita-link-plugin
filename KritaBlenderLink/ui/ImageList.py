from ..qt_compat import (
    QListWidget,
    QListWidgetItem,
    QSize,
    QSizePolicy,
    QWidget,
    SizePreferred,
    pyqtSignal,
)
from .ImageItem import ImageItem
from KritaBlenderLink.connection import ConnectionManager
from ..logger import logger


class ImageList(QListWidget):
    image_list = []
    refresh_signal = pyqtSignal(object)
    clear_signal = pyqtSignal()

    def __init__(self, con_manager: ConnectionManager, parent: QWidget) -> None:
        super().__init__(parent)
        ImageList.instance = self
        self.conn_manager = con_manager
        self._current_filter = ""
        self.setObjectName("scrollArea")
        self.setMinimumSize(QSize(0, 40))
        logger.info("ImageList initialized successfully")
        self.scrollAreaWidgetContents = QWidget()
        self.scrollAreaWidgetContents.setObjectName("scrollAreaWidgetContents")
        sizePolicy = QSizePolicy(SizePreferred, SizePreferred)
        sizePolicy.setHorizontalStretch(0)
        sizePolicy.setVerticalStretch(1)
        sizePolicy.setHeightForWidth(
            self.scrollAreaWidgetContents.sizePolicy().hasHeightForWidth()
        )
        self.setSizePolicy(sizePolicy)
        self.refresh_signal.connect(self.update_images_list)
        self.clear_signal.connect(self.clear_images_list)

    def set_filter(self, text: str):
        self._current_filter = text or ""
        self.update_images_list(ImageList.image_list, self._current_filter)

    def update_images_list(self, images_list: list[object], str_filter: str | None = None):
        if str_filter is None:
            str_filter = self._current_filter
        else:
            self._current_filter = str_filter
        active_filter = str_filter.strip() if str_filter and str_filter.strip() else None

        logger.debug("update_images_list called with %s images", len(images_list))
        self.clear_images_list()

        ImageList.image_list = list(images_list)
        ordered = sorted(
            ImageList.image_list,
            key=lambda x: (
                0 if x["name"] in self.conn_manager.linked_images else 1,
                x["name"].lower(),
            ),
        )

        for image in ordered:
            if active_filter is not None and active_filter.upper() not in image["name"].upper():
                continue
            if image["size"][0] == 0 or image["size"][1] == 0:
                continue
            listItem = QListWidgetItem(self)
            item = ImageItem(
                image=image,
                parent=self.scrollAreaWidgetContents,
                conn_manager=self.conn_manager,
            )
            listItem.setSizeHint(item.sizeHint())
            self.addItem(listItem)
            self.setItemWidget(listItem, item)

    def clear_images_list(self):
        self.clear()
