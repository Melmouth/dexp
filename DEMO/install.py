#!/usr/bin/env python3
"""Trusted bootstrap for a separately admitted Data Explorer demo distribution."""
import runpy
import sys
from pathlib import Path

sys.dont_write_bytecode = True
runpy.run_path(str(Path(__file__).resolve().parent / 'deployment/manager.py'), run_name='__main__')
