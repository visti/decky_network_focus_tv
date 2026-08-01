#!/usr/bin/env python3
"""Run bscpylgtv from the vendored py_modules, under the system Python.

Decky's sandboxed Python cannot import `ssl`, so this must never be imported
in-process by main.py -- it is always invoked as a subprocess with a cleaned
environment. See README, "Decky's PyInstaller environment".
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "py_modules"))

from bscpylgtv.utils import bscpylgtvcommand

if __name__ == "__main__":
    sys.exit(bscpylgtvcommand())
