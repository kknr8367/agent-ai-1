"""Exercise parsing, pinning and HTTP framing without DNS or outbound sockets."""

import io
import json
import socket
import ssl
import threading

import pytest

from app.services import workbench_sources as s


PIN = "93.184.216.34"
TOKEN = "github_pat_mock_secret"


def reply(body=b"", *, status=200, headers=()):
    return (f"HTTP/1.1 {status} Status\r\n".encode() +
            b"".join(f"{key}: {value}\r\n".encode() for key, value in headers) +
            b"\r\n" + body)


def api(obj, **kwargs):
    return reply(json.dumps(obj).encode(), **kwargs)


def repo(private=False, **extra):
    return {"full_name": "Acme/Example", "private": private, **extra}


class Network:
    def __init__(self):
        self.responses = []
        self.requests = []
        self.lookups = []
        self.tls = []
        self.peers = []
        self.dns = lambda host: [PIN]
        self.read_size = 8192
        self.on_read = lambda: None
        self.received = 0

    def resolve(self, host, port, **kwargs):
        self.lookups.append(host)
        return [
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", (ip, port, 0, 0)) if ":" in ip else
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))
            for ip in self.dns(host)
        ]

    def wrap_socket(self, sock, *, server_hostname):
        self.tls.append(server_hostname)
        return sock

    def open(self, family, kind):
        assert self.responses, "unexpected outbound request"
        stream = io.BytesIO(self.responses.pop(0))
        network = self

        class FakeSocket:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                pass

            def settimeout(self, seconds):
                assert 0 < seconds <= s._TIMEOUT

            def connect(self, peer):
                network.peers.append(peer)

            def sendall(self, data):
                network.requests.append(data.decode("ascii"))

            def recv_into(self, buffer):
                network.on_read()
                count = stream.readinto(buffer[:network.read_size])
                network.received += count
                return count

        return FakeSocket()


@pytest.fixture
def net(monkeypatch):
    network = Network()
    assert s._TLS.check_hostname and s._TLS.verify_mode == ssl.CERT_REQUIRED
    monkeypatch.setattr(s.socket, "getaddrinfo", network.resolve)
    monkeypatch.setattr(s.socket, "socket", network.open)
    monkeypatch.setattr(s, "_TLS", network)
    return network


def test_public_pins_ip_preserves_tls_hostname_and_rechecks_relative_redirect(net):
    net.responses = [
        reply(status=302, headers=[("Location", "/guide#intro"), ("Set-Cookie", "secret=cookie")]),
        reply(b"<title>Guide &amp; API</title><p>Hello</p><script>hidden</script><b>there!</b>",
              headers=[("Content-Type", "text/html; charset=utf-8")]),
    ]
    assert s.fetch_public("https://Docs.Example:443/start") == {
        "title": "Guide & API", "url": "https://docs.example/guide", "text": "Hello there!",
    }
    assert net.lookups == ["docs.example."] * 2
    assert net.peers == [(PIN, 443)] * 2
    assert net.tls == ["docs.example"] * 2
    assert net.requests[1].startswith("GET /guide HTTP/1.1\r\n")
    for request in net.requests:
        assert "Host: docs.example\r\n" in request
        assert "Cookie:" not in request and "Authorization:" not in request


@pytest.mark.parametrize("location", [
    "https://127.0.0.1/admin", "https://[::1]/", "https://169.254.169.254/",
    "http://public.example/plain", "https://user:pass@public.example/",
    "//public.example:8080/", "file:///etc/hosts", "https://rebound.example/",
    "/relative",  # Even a same-host redirect gets a fresh DNS validation.
])
def test_redirect_cannot_reach_unsafe_destination(net, location):
    net.dns = lambda host: [PIN] if len(net.lookups) == 1 else [PIN, "10.1.2.3"]
    net.responses = [reply(status=307, headers=[("Location", location)])]
    with pytest.raises(ValueError):
        s.fetch_public("https://public.example/")
    assert net.peers == [(PIN, 443)]


@pytest.mark.parametrize("url", [
    "https://0.0.0.0/", "http://100.64.0.1/", "http://127.255.0.1/", "http://224.0.0.1/",
    "http://168.63.129.16/", "https://[fc00::1]/", "https://[ff0e::1]/",
    "https://[::ffff:8.8.8.8]/", "https://[64:ff9b::a00:1]/", "https://[2002:7f00:1::1]/",
    "https://[fe80::1%25lo0]/", "https://[2001:db8::1]/", "ftp://public.example/",
    "https://public.example:\r\nX-Bad:1", "https://public.example\\@other.example/",
    "https://public.example:abc/", "https://public.example:444/", "https://localhost/",
])
def test_invalid_public_target_never_connects(net, url):
    with pytest.raises(ValueError):
        s.fetch_public(url)
    assert not net.peers


def test_mixed_family_dns_answer_rejects_all_addresses(net):
    net.dns = lambda host: [PIN, "::1"]
    with pytest.raises(ValueError, match="publicly routable"):
        s.fetch_public("http://public.example/")
    assert not net.peers


def test_tls_failure_does_not_send_request(net, monkeypatch):
    def fail(*args, **kwargs):
        raise ssl.SSLCertVerificationError("sensitive upstream message")

    monkeypatch.setattr(net, "wrap_socket", fail)
    net.responses = [b""]
    with pytest.raises(ValueError, match="^Source could not be read\\.$") as exc:
        s.github_repos(TOKEN, 1)
    assert not net.requests and exc.value.__context__ is None


def test_public_redirect_count_is_bounded(net):
    net.responses = [reply(status=302, headers=[("Location", "/again")])] * 4
    with pytest.raises(ValueError, match="Too many"):
        s.fetch_public("https://public.example/")
    assert len(net.peers) == 4


def test_signed_redirect_and_script_only_pages_are_not_research_evidence(net):
    net.responses = [reply(status=302, headers=[("Location", "https://cdn.example/file?X-Amz-Signature=hidden")])]
    with pytest.raises(ValueError, match="signed links"):
        s.fetch_public("https://public.example/")
    assert len(net.peers) == 1
    net.responses = [reply(b"<script>alert(1)</script>", headers=[("Content-Type", "text/html")])]
    with pytest.raises(ValueError, match="no readable text"):
        s.fetch_public("https://public.example/")


@pytest.mark.parametrize("body,headers", [
    (b"x" * 17, [("Content-Type", "text/plain")]),  # No declared length.
    (b"", [("Content-Length", "1700")]),
    (b"x", [("Content-Length", "2")]),
    (b"x", [("Content-Length", "1"), ("Content-Length", "1")]),
    (b"x", [("Content-Encoding", "gzip")]),
    (b"x", [("Transfer-Encoding", "chunked"), ("Content-Length", "1")]),
    (b"x", [("Content-Type", "application/octet-stream")]),
    (b"x", [("Content-Type", "text/plain; charset=utf-7")]),
    (b"11\r\n" + b"x" * 17 + b"\r\n0\r\n\r\n", [("Transfer-Encoding", "chunked")]),
])
def test_oversized_ambiguous_or_unsupported_public_data(net, monkeypatch, body, headers):
    monkeypatch.setattr(s, "_PUBLIC_BYTES", 16)
    if not any(key == "Content-Type" for key, _ in headers):
        headers = [*headers, ("Content-Type", "text/plain")]
    net.responses = [reply(body, headers=headers)]
    with pytest.raises(ValueError):
        s.fetch_public("https://public.example/")


def test_chunked_utf8_and_http(net):
    net.responses = [reply(b"4\r\ncaf\xc3\r\n1\r\n\xa9\r\n0\r\n\r\n",
                           headers=[("Content-Type", "text/plain"), ("Transfer-Encoding", "chunked")])]
    assert s.fetch_public("http://8.8.8.8/help?q=1#fragment") == {
        "title": "8.8.8.8", "url": "http://8.8.8.8/help?q=1", "text": "café",
    }
    assert not net.lookups and not net.tls
    assert net.requests[0].startswith("GET /help?q=1 HTTP/1.1")


def test_slow_trickle_cannot_reset_deadline(net, monkeypatch):
    now = [0.0]
    monkeypatch.setattr(s.time, "monotonic", lambda: now[0])
    net.on_read = lambda: now.__setitem__(0, now[0] + 1)
    net.read_size = 1
    net.responses = [reply(b"text", headers=[("Content-Type", "text/plain")])]
    with pytest.raises(ValueError, match="timed out"):
        s.fetch_public("http://8.8.8.8/help")
    assert net.received <= int(s._TIMEOUT)


def test_stalled_dns_does_not_hold_caller_or_open_socket(net, monkeypatch):
    release = threading.Event()
    done = threading.Event()

    def stall(_):
        try:
            release.wait(2)
            return [PIN]
        finally:
            done.set()

    net.dns = stall
    monkeypatch.setattr(s, "_TIMEOUT", 0.02)
    try:
        with pytest.raises(ValueError, match="timed out"):
            s.fetch_public("http://public.example/")
    finally:
        release.set()
        assert done.wait(2)
    assert not net.peers


def test_repository_list_returns_only_safe_fields_and_integer_pages(net):
    entry = repo(True, html_url="https://attacker.example", ignored="sensitive data")
    net.responses = [
        api([entry], headers=[("Link", '<https://api.github.com/user/repos?per_page=30&page=3>; rel="next"')]),
        api([]),
    ]
    assert s.github_repos(TOKEN, 2) == {
        "repos": [{"full_name": "Acme/Example", "private": True, "url": "https://github.com/Acme/Example"}],
        "next_page": 3,
    }
    assert s.github_repos(TOKEN, 3) == {"repos": [], "next_page": None}
    for page, request in enumerate(net.requests, 2):
        assert request.startswith(f"GET /user/repos?per_page=30&page={page} HTTP/1.1\r\n")
        assert f"Authorization: Bearer {TOKEN}\r\n" in request
    assert net.tls == ["api.github.com"] * 2


@pytest.mark.parametrize("token,page", [(None, 1), ("", 1), ("bad\r\nCookie: x", 1),
                                        (TOKEN, True), (TOKEN, 0), (TOKEN, "1"), (TOKEN, 1_000_001)])
def test_invalid_repo_listing_arguments(net, token, page):
    with pytest.raises(ValueError):
        s.github_repos(token, page)
    assert not net.lookups


def test_arbitrary_pagination_url_is_never_followed(net):
    net.responses = [api([], headers=[("Link", '<https://evil.example/secret?page=2>; rel="next"')])]
    with pytest.raises(ValueError, match="pagination"):
        s.github_repos(TOKEN, 1)
    assert net.tls == ["api.github.com"]


@pytest.mark.parametrize("name", ["foo", "../x", "owner/.", "owner/..", "owner/%2f..",
                                   "owner/repo?x", "owner/repo\n", "a/b/c", "//evil.example/x",
                                   "a" * 40 + "/x", "a/" + "x" * 101, None])
def test_invalid_repo_names_rejected_without_network(net, name):
    with pytest.raises(ValueError, match="Invalid GitHub repository name"):
        s.github_source(name, TOKEN)
    assert not net.lookups


@pytest.mark.parametrize("token,private", [(TOKEN, True), (None, False)])
def test_fixed_repository_metadata_and_raw_readme(net, token, private):
    net.responses = [
        api(repo(private, description="short description", html_url="https://evil.example",
                 contents_url="https://evil.example/download")),
        reply(b"## Getting started\nhello"),
    ]
    assert s.github_source("acme/example", token) == {
        "title": "Acme/Example", "url": "https://github.com/Acme/Example", "private": private,
        "text": "Acme/Example\n\nshort description\n\n## Getting started\nhello",
    }
    assert net.tls == ["api.github.com"] * 2
    assert net.requests[0].startswith("GET /repos/acme/example HTTP/1.1")
    assert net.requests[1].startswith("GET /repos/acme/example/readme HTTP/1.1")
    assert "Accept: application/vnd.github.raw+json\r\n" in net.requests[1]
    for request in net.requests:
        assert "Host: api.github.com\r\n" in request
        assert ("Authorization:" in request) == (token is not None)


@pytest.mark.parametrize("metadata", [repo(True), repo(visibility="internal"), repo(visibility="private"),
                                      repo(full_name="Other/Repo"), repo(private=0), {}])
def test_anonymous_source_requires_matching_public_metadata(net, metadata):
    net.responses = [api(metadata)]
    with pytest.raises(ValueError):
        s.github_source("acme/example")
    assert len(net.requests) == 1


def test_missing_readme_and_large_readme(net):
    net.responses = [api(repo()), reply(status=404)]
    assert s.github_source("acme/example")["text"] == "Acme/Example"
    net.received = 0
    size = 10 * s._README_BYTES
    net.responses = [api(repo()), reply(b"z" * size, headers=[("Content-Length", str(size))])]
    text = s.github_source("acme/example")["text"]
    assert text.startswith("Acme/Example\n\nzz") and len(text) == s._TEXT_CHARS
    assert net.received < 2 * s._README_BYTES


@pytest.mark.parametrize("response", [
    reply(b"invalid JSON"), api({"message": "unexpected shape"}), api([repo()] * 31),
    reply(b"private information", status=401), reply(status=403), reply(status=429),
    reply(headers=[("Content-Length", str(s._JSON_BYTES + 1))]),
])
def test_invalid_github_page_is_not_partial_or_leaked(net, response):
    net.responses = [response]
    with pytest.raises(ValueError) as exc:
        s.github_repos(TOKEN, 1)
    assert "private information" not in str(exc.value) and exc.value.__context__ is None


@pytest.mark.parametrize("attempt", ["listing", "metadata", "readme"])
def test_github_never_follows_redirects_or_exposes_error_body(net, attempt):
    net.responses = [api(repo(True))] if attempt == "readme" else []
    net.responses.append(reply(TOKEN.encode(), status=302,
                               headers=[("Location", f"https://evil.example/?key={TOKEN}")]))
    with pytest.raises(ValueError) as exc:
        if attempt == "listing":
            s.github_repos(TOKEN, 1)
        else:
            s.github_source("acme/example", TOKEN)
    assert TOKEN not in str(exc.value) and "evil.example" not in str(exc.value)
    assert exc.value.__context__ is None
    assert net.tls == ["api.github.com"] * (2 if attempt == "readme" else 1)


def test_credential_guard_is_independent_of_caller(net):
    with pytest.raises(ValueError, match="credential destination"):
        s._get(s._target("https://public.example/"), accept="text/plain", token=TOKEN,
               limit=100, deadline=s.time.monotonic() + 1)
    assert not net.lookups and not net.requests
