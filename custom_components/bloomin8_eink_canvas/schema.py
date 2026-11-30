"""Use the schema package native to this Home Assistant release."""

try:
    import probatio as vol
except ImportError:  # Home Assistant releases before the switch to Probatio.
    import voluptuous as vol  # type: ignore[no-redef]

__all__ = ["vol"]
