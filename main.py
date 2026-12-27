"""Sandbox entrypoint for Calm Probability Desk.

Copies the submission manifest PREDICTED.json into /output/PREDICTED.json so
the evaluation harness can inspect the registered agent metadata.
"""

from pathlib import Path
import shutil
import sys


def _resolve_manifest() -> Path:
    """Return the first existing PREDICTED.json path."""
    container_path = Path("/bot/PREDICTED.json")
    if container_path.is_file():
        return container_path
    return Path(__file__).resolve().parent / "PREDICTED.json"


def main() -> int:
    """Copy PREDICTED.json to /output/PREDICTED.json and exit with status 0."""
    source = _resolve_manifest()
    output_dir = Path("/output")
    output_dir.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, output_dir / "PREDICTED.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
