"""Compatibility module: implementation lives in :mod:`folith.application.review_role`."""
import sys

from folith.application import review_role as _review_role

sys.modules[__name__] = _review_role
