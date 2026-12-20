"""Compatibility module: implementation lives in :mod:`folith.application.explain_outcome`."""
import sys

from folith.application import explain_outcome as _explain_outcome

sys.modules[__name__] = _explain_outcome
