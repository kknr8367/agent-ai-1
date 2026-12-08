"""Registry remotes are identifiers, never transport credentials."""

from urllib.parse import urlsplit, urlunsplit


def display_remote(value: str) -> str:
    if not value or len(value) > 1024 or any(not c.isprintable() for c in value) or "\\" in value:
        return ""
    if "://" not in value:
        return value if not any(c in value for c in "?#") else ""
    try:
        parts = urlsplit(value)
        if (parts.scheme not in {"https", "http", "ssh", "git", "file"} or
                not parts.hostname and parts.scheme != "file"):
            return ""
        if not (parts.query or parts.fragment or parts.password is not None or
                parts.username is not None and parts.scheme != "ssh"):
            return value
        hostname = parts.hostname or ""
        if ":" in hostname:
            hostname = f"[{hostname}]"
        host = hostname + (f":{parts.port}" if parts.port is not None else "")
        return urlunsplit((parts.scheme, host, parts.path, "", ""))
    except ValueError:
        return ""
