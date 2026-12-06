"""Allow python -m bench to behave like python -m bench.run."""

import sys

from .run import main

if __name__ == "__main__":
    sys.exit(main())
