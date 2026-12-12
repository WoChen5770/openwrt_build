#!/usr/bin/env python3
"""Firmware builder entry point (Python 3.11+)."""
if __package__:
    from .builder.cli import main
else:
    from builder.cli import main

if __name__ == '__main__':
    main()
