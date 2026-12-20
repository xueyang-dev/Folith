"""Compatibility module: implementation lives in :mod:`folith.application.note_store`."""
import sys

from folith.application import note_store as _note_store

sys.modules[__name__] = _note_store
