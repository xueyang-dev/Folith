"""Frontend-neutral error type shared by application commands and the Qt adapter."""
from __future__ import annotations

from folith.application.commands import ApplicationError


class AdapterError(ApplicationError):
    """A user-facing failure with a message that can be shown verbatim."""
