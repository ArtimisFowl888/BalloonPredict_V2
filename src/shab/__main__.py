"""``python -m shab`` does the same as the ``shab`` command."""

import sys

from .cli import main

sys.exit(main())
