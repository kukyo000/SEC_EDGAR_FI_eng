import datetime
import json
import logging
import atexit
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

ROOT_LOGGER_NAME = "sec_engine"

# Attributes every LogRecord has; anything else came from `extra={...}`
_RESERVED = set(logging.makeLogRecord({}).__dict__) | {"message", "asctime"}


class JsonFormatter(logging.Formatter):
    def format(self, record):
        log_record = {
            "timestamp": datetime.datetime.fromtimestamp(record.created, datetime.timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
            "module": record.module,
            "function": record.funcName,
            "line": record.lineno,
        }

        extras = {k: v for k, v in record.__dict__.items() if k not in _RESERVED}
        if extras:
            log_record["extra"] = extras

        if record.exc_info:
            log_record["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_record, default=str)

def _log_shutdown():
    """Runs automatically when the Python process exits."""
    logging.getLogger(ROOT_LOGGER_NAME).info("Service shutting down.")


def setup_logging(log_dir=None,filename="logs.jsonl",console_level=logging.INFO,file_level=logging.DEBUG,):
    """Configure the project's root logger. Safe to call more than once."""
    logger = logging.getLogger(ROOT_LOGGER_NAME)
    if logger.handlers:  # already configured -> don't add duplicates
        return logger

    logger.setLevel(logging.DEBUG)
    logger.propagate = False  # keeps the root logger from double-printing

    # Resolve log directory: argument > LOG_DIR env var > <project_root>/logs
    default_dir = Path(__file__).resolve().parent.parent / "logs"
    log_dir = Path(log_dir or os.getenv("LOG_DIR") or default_dir)
    log_dir.mkdir(parents=True, exist_ok=True)

    console_handler = logging.StreamHandler()
    console_handler.setLevel(console_level)
    console_handler.setFormatter(logging.Formatter("%(asctime)s | %(levelname)-8s | %(name)s:%(funcName)s:%(lineno)d | %(message)s",datefmt="%H:%M:%S",)
    )

    file_handler = RotatingFileHandler(log_dir / filename,maxBytes=5_000_000,backupCount=5,encoding="utf-8",)
    
    file_handler.setLevel(file_level)
    file_handler.setFormatter(JsonFormatter())

    logger.addHandler(console_handler)
    logger.addHandler(file_handler)
    
    logger.info("Service booting up...")
    atexit.register(_log_shutdown)  # fires once, when the script ends
    
    return logger


def get_logger(name=None):
    """Return a child logger; sets up logging on first use."""
    setup_logging()
    return logging.getLogger(f"{ROOT_LOGGER_NAME}.{name}" if name else ROOT_LOGGER_NAME)