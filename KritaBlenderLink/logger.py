import logging

logger = logging.getLogger("KritaBlenderLink")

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
    formatter = logging.Formatter("[KritaBlenderLink] %(levelname)s: %(message)s")
    handler.setFormatter(formatter)
    logger.addHandler(handler)
    logger.propagate = False
