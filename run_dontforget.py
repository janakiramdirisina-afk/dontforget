"""Run the checkout from any workspace without pip or shell activation."""

from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from dontforget.cli import main

if __name__ == "__main__":
    raise SystemExit(main())
