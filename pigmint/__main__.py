"""Module entrypoint for `python -m pigmint`."""

import sys

from pigmint.cli import main

if __name__ == "__main__":
    sys.exit(main())
