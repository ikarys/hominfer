class LaunchError(Exception):
    """An error meant for the user: its message is shown as is in the page (HTTP 409)."""


class NoVram(LaunchError):
    """Not enough free VRAM to start a model: may clear up once a stopped model has released it."""
