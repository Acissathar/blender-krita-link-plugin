import hashlib
import time
from .qt_compat import QObject, QTimer, EvMouseButtonPress, EvWheel
from multiprocessing import shared_memory
from contextlib import contextmanager
from .logger import logger


def make_shm_name(port: int, image_name: str) -> str:
    digest = hashlib.sha1(image_name.encode("utf-8")).hexdigest()[:16]
    return f"krita-blender-{port}-{digest}"


def close_and_unlink_shm(shm):
    if shm is None:
        return
    try:
        shm.close()
    except Exception:
        pass
    try:
        shm.unlink()
    except Exception:
        pass


class Debouncer:
    def __init__(self, fn, time, non_debounced=lambda: None) -> None:
        self.fn = fn
        self.time = time
        self.last_time = 0
        self.finished = True
        self._pending = False
        self._timer_scheduled = False
        self.non_debounced = non_debounced

    def _run(self):
        self._timer_scheduled = False
        self._pending = False
        if not self.finished:
            self._pending = True
            return
        try:
            self.finished = False
            self.last_time = time.time()
            self.fn()
        finally:
            self.finished = True
            logger.debug("Debouncer execute finished: time=%s", self.last_time)
            if self._pending and not self._timer_scheduled:
                self._schedule_trailing()

    def _schedule_trailing(self):
        self._timer_scheduled = True
        delay_ms = max(1, int(self.time * 1000))
        QTimer.singleShot(delay_ms, self._run)

    def cal(self):
        time_now = time.time()
        logger.debug("Debouncer.cal called: time_now=%s", time_now)
        self.non_debounced()
        if time_now - self.last_time > self.time and self.finished and not self._timer_scheduled:
            self._run()
        else:
            self._pending = True
            if not self._timer_scheduled:
                self._schedule_trailing()


class ColorButtonFilter(QObject):
    def __init__(self, function, wheel_handler=None):
        super().__init__()
        self.function = function
        self.wheel_handler = wheel_handler

    def eventFilter(self, obj, event):
        if event.type() == EvMouseButtonPress:
            if self.function:
                self.function()
            return True
        if event.type() == EvWheel:
            logger.debug("ColorButtonFilter wheel event delta: %s", event.angleDelta())
            if self.wheel_handler:
                self.wheel_handler(event.angleDelta())
        return super().eventFilter(obj, event)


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


def check_shared_memory_exists(name):
    try:
        shm = shared_memory.SharedMemory(name=name)
        shm.close()
        return True
    except FileNotFoundError:
        return False
