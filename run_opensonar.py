#!/usr/bin/env python3
"""Top-level launcher for OpenSonar (source, Windows .exe, and Linux .deb)."""

import sys
from opensonar.app import main

if __name__ == "__main__":
    sys.exit(main())
