#!/usr/bin/env python3
"""Compatibility entry point for the standalone historical viewer.

Run with::

    .venv/bin/python scripts/history_viz.py --port 8101

The implementation is kept in ``history-viz.py`` so existing tooling that already
uses that filename continues to work.  This wrapper never imports live_dashboard.py.
"""
import os
import runpy


if __name__ == "__main__":
    runpy.run_path(os.path.join(os.path.dirname(__file__), "history-viz.py"),
                   run_name="__main__")
