"""Compatibility module: the desktop catalogue lives in :mod:`folith.i18n`."""
import sys

from folith import i18n as _i18n

sys.modules[__name__] = _i18n
