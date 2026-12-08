from pathlib import Path


def setup():
    Path("data/projects").mkdir(
        parents=True,
        exist_ok=True,
    )

    print("Talven directories are ready.")


if __name__ == "__main__":
    setup()
