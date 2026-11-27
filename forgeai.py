from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent

if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from src.database.db import Database
from src.utils.config import load_config
from src.core.logger import configure_logging


def main():
    config = load_config()
    configure_logging()

    Path(config["project_path"]).mkdir(
        parents=True,
        exist_ok=True,
    )

    database = Database(
        config["database_path"]
    )

    print()
    print("================================")
    print("          FORGEAI")
    print("================================")
    print("ForgeAI foundation initialized.")
    print(
        f"Database: {config['database_path']}"
    )
    print(
        f"Model: {config['local_llm_model']}"
    )
    print()

    database.close()


if __name__ == "__main__":
    main()
