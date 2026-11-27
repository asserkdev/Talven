from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.database.db import Database
from src.utils.config import load_config
from src.core.logger import configure_logging


def main():
    config = load_config()
    configure_logging()

    database = Database(
        config["database_path"]
    )

    print("ForgeAI initialized.")
    print(
        f"Database: {config['database_path']}"
    )

    database.close()


if __name__ == "__main__":
    main()
