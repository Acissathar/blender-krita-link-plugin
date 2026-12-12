import logging

logger = logging.getLogger("BlenderKritaLink")

_LEVEL_MAP = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
    "CRITICAL": logging.CRITICAL,
}


def configure_logger(level_name: str = "WARNING"):
    for handler in logger.handlers[:]:
        logger.removeHandler(handler)

    logger.setLevel(_LEVEL_MAP.get(str(level_name).upper(), logging.WARNING))

    handler = logging.StreamHandler()
    formatter = logging.Formatter("[BlenderKritaLink] %(levelname)s: %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False
