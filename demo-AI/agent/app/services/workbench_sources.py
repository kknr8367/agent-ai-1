"""Read-only, synchronous workbench sources. Returned text is untrusted data."""

from __future__ import annotations

import http.client
import io
import ipaddress
import json
import re
import socket
import ssl
import threading
import time
from contextlib import ExitStack
from dataclasses import dataclass
from email.message import Message
from functools import wraps
from html.parser import HTMLParser
from urllib.parse import parse_qs, parse_qsl, urljoin, urlsplit, urlunsplit

_TIMEOUT = 10.0  # One monotonic budget, including DNS, redirects and README.
_PUBLIC_BYTES = 256 * 1024
_JSON_BYTES = 1024 * 1024
_README_BYTES = 32 * 1024
_TEXT_CHARS = 32_000
_FRAMING_BYTES = 64 * 1024  # Status, headers and chunk framing also consume budget.
_REDIRECTS = 3
_PAGE_SIZE = 30
_API = "https://api.github.com"
_TLS = ssl.create_default_context()
_DNS_SLOTS = threading.BoundedSemaphore(8)
_LABEL = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", re.I)
_REPO = re.compile(r"[A-Za-z0-9](?:[A-Za-z0-9_-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9._-]{1,100}")
_V6_UNICAST = ipaddress.ip_network("2000::/3")
# Exclude protocol assignments, transition/tunnel addresses and documentation
# even on Python versions whose is_global database predates those assignments.
_UNSAFE_V6 = tuple(map(ipaddress.ip_network, ("2001::/23", "2002::/16", "3fff::/20")))
_UNSAFE_V4 = tuple(map(ipaddress.ip_network, ("192.0.0.0/24", "192.88.99.0/24", "168.63.129.16/32")))


class _Rejected(ValueError):
    """Only constant, safe-to-display messages may be used here."""


def _boundary(fn):
    @wraps(fn)
    def safe(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except _Rejected as exc:
            message = str(exc)
        except (OSError, ValueError, RecursionError, http.client.HTTPException):
            message = "Source could not be read."
        # Do not expose a URL, credential, upstream body, or chained exception.
        raise ValueError(message)
    return safe


def _remaining(deadline):
    remaining = deadline - time.monotonic()
    if remaining <= 0:
        raise _Rejected("Source read timed out.")
    return remaining


def _url_chars(value):
    if (not isinstance(value, str) or not 1 <= len(value) <= 4096 or
            not value.isascii() or not value.isprintable() or " " in value or "\\" in value):
        raise _Rejected("Invalid source URL.")


@dataclass(frozen=True)
class _Target:
    scheme: str
    host: str
    port: int
    authority: str
    path: str
    url: str


def _target(url):
    _url_chars(url)
    parts = urlsplit(url)
    if any(re.search(r"(?:token|signature|secret|password|credential|api[-_]?key|^sig$|^key$)", k, re.I)
           for k, _ in parse_qsl(parts.query, keep_blank_values=True, max_num_fields=100)):
        raise _Rejected("Use a public URL without access tokens, signed links or credentials.")
    port = {"http": 80, "https": 443}.get(parts.scheme)
    host = parts.hostname
    if (port is None or not host or parts.username is not None or
            parts.port not in (port, None) or "%" in host):
        raise _Rejected("Invalid source URL.")
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if (len(host) > 253 or "." not in host or
                not all(_LABEL.fullmatch(label) for label in host.split("."))):
            raise _Rejected("Invalid source host.")
        authority = host
    else:
        authority = f"[{host}]" if literal.version == 6 else host
    if parts.netloc.lower() not in (authority, f"{authority}:{port}"):
        raise _Rejected("Invalid source authority.")
    path = urlunsplit(("", "", parts.path or "/", parts.query, ""))
    return _Target(parts.scheme, host, port, authority, path, f"{parts.scheme}://{authority}{path}")


def _public_ip(raw):
    ip = ipaddress.ip_address(raw)
    denied = _UNSAFE_V4 if ip.version == 4 else _UNSAFE_V6
    if (not ip.is_global or ip.is_multicast or "%" in str(ip) or
            (ip.version == 6 and ip not in _V6_UNICAST) or any(ip in net for net in denied)):
        raise _Rejected("Source host is not publicly routable.")
    return ip


def _resolve(host, port, deadline):
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        return _public_ip(literal)

    # libc DNS has no per-call timeout. A timed-out lookup can finish in its
    # daemon thread but cannot open a socket; cap even those abandoned lookups.
    if not _DNS_SLOTS.acquire(blocking=False):
        raise _Rejected("Source resolver is busy.")
    done = threading.Event()
    addresses = []

    def lookup():
        try:
            records = socket.getaddrinfo(host + ".", port, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)
            if len(records) > 64:
                return
            for family, _, _, _, addr in records:
                if family not in (socket.AF_INET, socket.AF_INET6) or (family == socket.AF_INET6 and addr[3]):
                    addresses.clear()
                    break
                addresses.append(addr[0])
        except OSError:
            addresses.clear()
        finally:
            _DNS_SLOTS.release()
            done.set()

    try:
        threading.Thread(target=lookup, daemon=True).start()
    except RuntimeError:
        _DNS_SLOTS.release()
        raise _Rejected("Source resolver is busy.")
    if not done.wait(_remaining(deadline)):
        raise _Rejected("Source read timed out.")
    if not addresses:
        raise _Rejected("Source host could not be resolved.")
    # Reject mixed public/private answers. Connect using *only* this pin.
    return [_public_ip(address) for address in addresses][0]


class _Wire(io.RawIOBase):
    """Give the stdlib HTTP parser a byte and time budget per socket read."""

    def __init__(self, sock, budget, deadline):
        self.sock, self.budget, self.deadline = sock, budget, deadline

    def readable(self):
        return True

    def readinto(self, buf):
        if self.budget <= 0:
            raise _Rejected("Source response is too large.")
        self.sock.settimeout(_remaining(self.deadline))
        count = self.sock.recv_into(memoryview(buf)[:self.budget])
        self.budget -= count
        return count

    def makefile(self, mode):
        return io.BufferedReader(self)


@dataclass
class _Reply:
    status: int
    headers: Message
    body: bytes


def _header(headers, name):
    values = headers.get_all(name, [])
    if len(values) > 1:
        raise _Rejected("Invalid source response headers.")
    return values[0].strip() if values else ""


def _get(target, *, accept, token, limit, deadline, prefix=False):
    # The origin check is adjacent to credential attachment, independent of
    # call-site assumptions. No cookies, proxy discovery or automatic redirects.
    headers = [
        f"GET {target.path} HTTP/1.1", f"Host: {target.authority}", f"Accept: {accept}",
        "User-Agent: agent-workbench/1", "Accept-Encoding: identity", "Connection: close",
    ]
    if token is not None:
        if (target.scheme != "https" or target.port != 443 or
                not target.host == target.authority == "api.github.com"):
            raise _Rejected("Invalid credential destination.")
        headers.append(f"Authorization: Bearer {token}")
    pin = _resolve(target.host, target.port, deadline)
    family = socket.AF_INET if pin.version == 4 else socket.AF_INET6
    with ExitStack() as stack:
        sock = stack.enter_context(socket.socket(family, socket.SOCK_STREAM))
        sock.settimeout(_remaining(deadline))
        sock.connect((str(pin), target.port))
        if target.scheme == "https":
            sock.settimeout(_remaining(deadline))
            sock = stack.enter_context(_TLS.wrap_socket(sock, server_hostname=target.host))
        sock.settimeout(_remaining(deadline))
        sock.sendall(("\r\n".join(headers) + "\r\n\r\n").encode("ascii"))
        wire = _Wire(sock, limit + _FRAMING_BYTES + 1, deadline)
        response = stack.enter_context(http.client.HTTPResponse(wire))
        response.begin()
        body = b""
        if response.status == 200:
            encoding = _header(response.headers, "Content-Encoding").lower()
            size = _header(response.headers, "Content-Length")
            transfer = _header(response.headers, "Transfer-Encoding").lower()
            if (encoding not in ("", "identity") or transfer not in ("", "chunked") or
                    (transfer and size) or (size and not re.fullmatch(r"[0-9]{1,19}", size))):
                raise _Rejected("Unsupported source response encoding.")
            if not prefix and size and int(size) > limit:
                raise _Rejected("Source response is too large.")
            body = response.read(limit if prefix else limit + 1)
            if len(body) > limit:
                raise _Rejected("Source response is too large.")
            if size and len(body) != min(int(size), limit):
                raise _Rejected("Incomplete source response.")
        _remaining(deadline)
        return _Reply(response.status, response.headers, body)


class _Page(HTMLParser):
    def __init__(self):
        super().__init__()
        self.text, self.title = [], []
        self.hidden = []
        self.in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in {"script", "style", "template", "noscript"}:
            self.hidden.append(tag)
        elif tag == "title":
            self.in_title = True

    def handle_endtag(self, tag):
        if self.hidden and self.hidden[-1] == tag:
            self.hidden.pop()
        elif tag == "title":
            self.in_title = False

    def handle_data(self, data):
        if not self.hidden:
            (self.title if self.in_title else self.text).append(data)


def _clean(text):
    return "".join(ch for ch in text if ch.isprintable() or ch in "\n\r\t").strip()


@_boundary
def fetch_public(url: str) -> dict:
    """Fetch bounded HTML or plain/Markdown text; return the final canonical URL."""
    deadline = time.monotonic() + _TIMEOUT
    target = _target(url)
    for hop in range(_REDIRECTS + 1):
        response = _get(target, accept="text/html,text/plain,text/markdown,application/xhtml+xml",
                        token=None, limit=_PUBLIC_BYTES, deadline=deadline)
        if response.status not in (301, 302, 303, 307, 308):
            break
        if hop == _REDIRECTS:
            raise _Rejected("Too many source redirects.")
        location = _header(response.headers, "Location")
        _url_chars(location)
        following = _target(urljoin(target.url, location))
        if target.scheme == "https" and following.scheme != "https":
            raise _Rejected("Unsafe source redirect.")
        target = following
    if response.status != 200:
        raise _Rejected("Public source is unavailable.")
    media_type, *params = _header(response.headers, "Content-Type").lower().split(";")
    content_type = media_type.strip()
    if content_type not in {"text/html", "application/xhtml+xml", "text/plain", "text/markdown"}:
        raise _Rejected("Unsupported public source type.")
    # Do not let RFC 2231 encoded parameters select an arbitrary Python codec.
    charsets = []
    for param in params:
        key, _, value = param.partition("=")
        if key.strip().startswith("charset"):
            if key.strip() != "charset" or charsets:
                raise _Rejected("Invalid public source charset.")
            charsets.append(value.strip().strip('"'))
    charset = charsets[0] if charsets else "utf-8"
    if charset not in {
        "utf-8", "utf8", "us-ascii", "ascii", "iso-8859-1", "windows-1252",
    }:
        raise _Rejected("Unsupported public source charset.")
    text = response.body.decode(charset, errors="replace")
    title = target.host
    if content_type in {"text/html", "application/xhtml+xml"}:
        page = _Page()
        try:
            for offset in range(0, len(text), 4096):
                _remaining(deadline)
                page.feed(text[offset:offset + 4096])
                if len(page.rawdata) > 32 * 1024:
                    raise _Rejected("Source HTML section is too large.")
            page.close()
        except AssertionError:  # HTMLParser on malformed marked sections in older Python.
            raise _Rejected("Invalid source HTML.")
        title = _clean(" ".join(" ".join(page.title).split()))[:200] or title
        text = " ".join(" ".join(page.text).split())
    text = _clean(text)[:_TEXT_CHARS]
    if not text:
        raise _Rejected("Public source has no readable text; choose a static HTML, Markdown or plain-text page.")
    _remaining(deadline)
    return {"title": title, "url": target.url, "text": text}


def _repo_name(value):
    if (not isinstance(value, str) or not _REPO.fullmatch(value) or
            value.split("/")[1] in (".", "..")):
        raise _Rejected("Invalid GitHub repository name.")
    return value


def _credential(token):
    if not isinstance(token, str) or not re.fullmatch(r"[A-Za-z0-9._=-]{1,512}", token):
        raise _Rejected("Invalid GitHub credential.")
    return token


def _json(path, token, deadline):
    reply = _get(_target(_API + path), accept="application/vnd.github+json", token=token,
                 limit=_JSON_BYTES, deadline=deadline)
    if reply.status != 200:
        raise _Rejected("GitHub source is unavailable or access was denied.")
    return json.loads(reply.body), reply.headers


def _repo(entry):
    if not isinstance(entry, dict) or type(entry.get("private")) is not bool:
        raise _Rejected("Invalid GitHub repository metadata.")
    name = _repo_name(entry.get("full_name"))
    visibility = entry.get("visibility")
    if visibility not in (None, "public", "private", "internal"):
        raise _Rejected("Invalid GitHub repository metadata.")
    return {"full_name": name, "private": entry["private"] or visibility in ("private", "internal"),
            "url": "https://github.com/" + name}


@_boundary
def github_repos(token: str, page: int) -> dict:
    """Return one authenticated page; the caller receives a number, never a cursor URL."""
    _credential(token)
    if type(page) is not int or not 1 <= page <= 1_000_000:
        raise _Rejected("Invalid GitHub page.")
    entries, headers = _json(f"/user/repos?per_page={_PAGE_SIZE}&page={page}", token,
                             time.monotonic() + _TIMEOUT)
    if not isinstance(entries, list) or len(entries) > _PAGE_SIZE:
        raise _Rejected("Invalid GitHub repository list.")
    next_page = None
    for link in ",".join(headers.get_all("Link", [])).split(","):
        match = re.fullmatch(r'\s*<([^>]+)>;\s*rel="next"\s*', link)
        if match:
            # Never follow a server-supplied link, even if it looks first-party.
            following = urlsplit(match[1])
            if (following.scheme != "https" or following.netloc != "api.github.com" or
                    following.path != "/user/repos" or
                    parse_qs(following.query).get("page") != [str(page + 1)] or page >= 1_000_000):
                raise _Rejected("Invalid GitHub pagination.")
            next_page = page + 1
    return {"repos": [_repo(entry) for entry in entries], "next_page": next_page}


@_boundary
def github_source(full_name: str, token: str | None = None) -> dict:
    """Return repository metadata and a prefix of the root README, if present."""
    name = _repo_name(full_name)
    if token is not None:
        _credential(token)
    deadline = time.monotonic() + _TIMEOUT
    path = "/repos/" + name
    metadata, _ = _json(path, token, deadline)
    repo = _repo(metadata)
    if repo["full_name"].lower() != name.lower() or (token is None and repo["private"]):
        raise _Rejected("GitHub repository is unavailable.")
    description = metadata.get("description")
    if description is not None and not isinstance(description, str):
        raise _Rejected("Invalid GitHub repository metadata.")
    pieces = [repo["full_name"], _clean(description or "")[:2048]]
    readme = _get(_target(_API + path + "/readme"), accept="application/vnd.github.raw+json",
                  token=token, limit=_README_BYTES, deadline=deadline, prefix=True)
    if readme.status == 200:
        pieces.append(_clean(readme.body.decode("utf-8", errors="replace")))
    elif readme.status != 404:
        raise _Rejected("GitHub README is unavailable or access was denied.")
    return {"title": repo["full_name"], "url": repo["url"], "private": repo["private"],
            "text": "\n\n".join(filter(None, pieces))[:_TEXT_CHARS]}
