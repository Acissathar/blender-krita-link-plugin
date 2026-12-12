import json
from krita import Krita
from .logger import logger

_DEFAULTS = {
    "listenCanvas": True,
    "autoConnect": True,
    "crispUVs": True,
    "port": 65431,
    "logLevel": "WARNING",
}


class Settings:
    data = {}
    instance = None

    def __init__(self) -> None:
        Settings.instance = self
        x = Krita.instance().readSetting("", "blenderKritaSettings", "")
        logger.debug("Read settings raw string: %s", x)
        loaded = {}
        if x:
            try:
                loaded = json.loads(x)
            except Exception:
                loaded = {}
        self.data = dict(_DEFAULTS)
        if isinstance(loaded, dict):
            self.data.update(loaded)
        Krita.instance().writeSetting("", "blenderKritaSettings", json.dumps(self.data))

    @staticmethod
    def save_settings():
        settings = Settings.instance.data if Settings.instance else dict(_DEFAULTS)
        Krita.instance().writeSetting("", "blenderKritaSettings", json.dumps(settings))

    @staticmethod
    def getSetting(name: str):
        settings = Settings.instance.data if Settings.instance else _DEFAULTS
        return settings.get(name)

    @staticmethod
    def setSetting(name: str, value):
        if Settings.instance is None:
            Settings()
        Settings.instance.data[name] = value
        Krita.instance().writeSetting(
            "", "blenderKritaSettings", json.dumps(Settings.instance.data)
        )


Settings()
