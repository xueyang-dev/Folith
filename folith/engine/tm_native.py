"""Optional compute-only scoring. Broken installations must be visible."""
import logging

try:
    import folith_tm_native as backend
except ImportError as error:
    if not isinstance(error, ModuleNotFoundError) or error.name != "folith_tm_native":
        logging.getLogger(__name__).warning("Cannot load native TM scorer", exc_info=True)
    backend = None
