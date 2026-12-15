"""Exceptions the tool shows as plain messages instead of tracebacks."""


class Oops(Exception):
    """Something you can fix. Shown as a plain message."""


class LetterRefused(Oops):
    """The mail service would not send this one letter; the others still go."""


class QuitRequested(Exception):
    """The user confirmed that they want to leave the interactive session."""
