"""Sandbox entrypoint: copy PREDICTED.json to /output/PREDICTED.json."""
import os
import shutil
import sys


def main():
    here = os.path.dirname(os.path.abspath(__file__))
    src = "/bot/PREDICTED.json" if os.path.exists("/bot/PREDICTED.json") else os.path.join(here, "PREDICTED.json")
    os.makedirs("/output", exist_ok=True)
    shutil.copyfile(src, "/output/PREDICTED.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
