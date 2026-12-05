"""Domain services. Plain functions over a sqlite3 connection, shared by the web UI,
the AI tools and the ACP agent, so every path runs the same checks."""


class ServiceError(Exception):
    """A rule was violated; the message is safe to show to the user."""
