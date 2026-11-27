from pathlib import Path


def setup():
    Path("data/projects").mkdir(
        parents=True,
        exist_ok=True,
    )

    print("ForgeAI directories are ready.")


if __name__ == "__main__":
    setup()
