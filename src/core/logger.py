import logging
import sys
from pathlib import Path


LOG_FILE = Path(__file__).resolve().parents[2] / "talven.log"


def configure_logging(
    log_path: str = "",
    level: int = logging.INFO,
) -> logging.Logger:
    """Configure Talven application logging."""
    path = Path(log_path) if log_path else LOG_FILE

    handlers = [
        logging.StreamHandler(sys.stdout),
    ]

    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(
            logging.FileHandler(path, encoding="utf-8")
        )
    except OSError:
        pass

    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )

    return logging.getLogger("Talven")


def get_logger(name: str = "Talven") -> logging.Logger:
    """Get a named Talven logger."""
    return logging.getLogger(name)


def log_task(task: dict) -> None:
    logging.getLogger("Talven.Task").info("Task: %s", task)
