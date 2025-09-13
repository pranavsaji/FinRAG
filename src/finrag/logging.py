# src/finrag/logging.py
import logging, sys

def init_logger(level: int = logging.INFO) -> logging.Logger:
    logger = logging.getLogger("finrag")
    if logger.handlers:  # idempotent
        return logger
    h = logging.StreamHandler(sys.stdout)
    fmt = "%(asctime)s | %(levelname)s | %(name)s | %(message)s"
    h.setFormatter(logging.Formatter(fmt))
    logger.addHandler(h)
    logger.setLevel(level)
    return logger
