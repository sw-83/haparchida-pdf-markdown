# SPDX-License-Identifier: AGPL-3.0-only
"""Allow `python -m pdf_markdown ...`."""

import sys

from .cli import main

if __name__ == "__main__":
    sys.exit(main())
