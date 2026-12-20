"""Compatibility module: implementation lives in :mod:`folith.application.ai_explain`."""
import sys

from folith.application import ai_explain as _ai_explain

sys.modules[__name__] = _ai_explain
