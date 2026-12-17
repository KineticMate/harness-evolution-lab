"""Run the same offline demonstration as the hel demo command."""

import sys

from hel.cli import main

if __name__ == "__main__":
    raise SystemExit(main(["demo", *sys.argv[1:]]))
