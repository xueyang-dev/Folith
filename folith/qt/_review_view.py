"""Compatibility module: implementation lives in :mod:`folith.application.review_view`."""
import sys

from folith.application import review_view as _review_view

sys.modules[__name__] = _review_view
