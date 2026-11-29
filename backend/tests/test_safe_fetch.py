"""The GET helper the SSH key preview fetches key pages with (app.safe_fetch), against a
stand-in network: DNS, the clock and the HTTP transport are stubbed."""

import contextlib
import gzip
import ipaddress
import socket
import threading
import time

import httpcore
import httpx
import pytest

from app import safe_fetch
from app.netguard import DestinationError
from app.safe_fetch import NOT_REACHABLE, ONLY_HTTPS

KEY_A = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIA alice@example.com"  # text only: not parsed here
KEY_B = "ssh-rsa AAAAB3NzaC1yc2EAAAADAQAB bob@example.org"
PUBLIC = "93.184.215.14"  # a public address (example.com's range)
OTHER = "93.184.215.15"


class Net:
    """DNS answers by host name, and the requests the transport saw."""

    def __init__(self, monkeypatch, handler, dns: dict[str, list[str]] | None = None) -> None:
        self.dns = dns if dns is not None else {"example.com": [PUBLIC]}
        self.requests: list[httpx.Request] = []
        self.resolved: list[str] = []

        def handle(request: httpx.Request) -> httpx.Response:
            self.requests.append(request)
            return handler(request)

        def resolve(host: str, port: int):
            assert port == 443
            self.resolved.append(host)
            return [ipaddress.ip_address(a) for a in self.dns.get(host, [])]

        monkeypatch.setattr(safe_fetch, "default_transport", httpx.MockTransport(handle))
        monkeypatch.setattr(safe_fetch, "_resolve", resolve)


def _no_request(request: httpx.Request) -> httpx.Response:
    raise AssertionError(f"no request expected, got {request.url}")


def test_a_github_style_page_is_read_from_the_checked_address(monkeypatch) -> None:
    net = Net(monkeypatch, lambda r: httpx.Response(200, text=f"{KEY_A}\n{KEY_B}\n"))
    page = safe_fetch.get_text("https://example.com/jdoe-example.keys")
    assert page == safe_fetch.Page(f"{KEY_A}\n{KEY_B}", False)
    (request,) = net.requests
    assert request.method == "GET"
    assert str(request.url) == f"https://{PUBLIC}/jdoe-example.keys"
    assert request.headers["host"] == "example.com"
    assert request.headers["user-agent"] == "Steerhouse"
    assert request.extensions["sni_hostname"] == "example.com"  # TLS checks the real name
    assert net.resolved == ["example.com"]


def test_query_strings_explicit_port_443_and_ipv6_addresses(monkeypatch) -> None:
    net = Net(
        monkeypatch,
        lambda r: httpx.Response(200, text=KEY_A),
        {"example.com": ["2606:2800:21f:cb07:6820:80da:af6b:8b2c"]},
    )
    safe_fetch.get_text("https://example.com:443/keys?user=a")
    assert (
        str(net.requests[0].url) == "https://[2606:2800:21f:cb07:6820:80da:af6b:8b2c]/keys?user=a"
    )


@pytest.mark.parametrize(
    ("status", "message"),
    [
        (404, "not found (the server answered 404)"),
        (403, "the server refused (it answered 4xx)"),
        (410, "the server refused (it answered 4xx)"),
        (500, "the server refused (it answered 5xx)"),
        (204, "the server refused (it answered 2xx)"),
    ],
)
def test_error_statuses_are_reported_by_class(monkeypatch, status: int, message: str) -> None:
    Net(monkeypatch, lambda r: httpx.Response(status, text="Not here"))
    with pytest.raises(safe_fetch.FetchFailed) as raised:
        safe_fetch.get_text("https://example.com/nobody.keys")
    assert str(raised.value) == message


def test_an_error_status_and_an_empty_page(monkeypatch) -> None:
    Net(monkeypatch, lambda r: httpx.Response(404, text="Not Found"))
    with pytest.raises(safe_fetch.FetchFailed, match="answered 404"):
        safe_fetch.get_text("https://example.com/nobody.keys")
    Net(monkeypatch, lambda r: httpx.Response(200, text=""))
    assert safe_fetch.get_text("https://example.com/empty.keys") == safe_fetch.Page("", False)


@pytest.mark.parametrize(
    "address",
    [
        "10.0.0.5",
        "192.168.1.10",
        "127.0.0.1",
        "169.254.169.254",
        "100.64.0.1",
        "0.0.0.0",  # noqa: S104 - a refused destination, not a bind address
        "224.0.0.1",
        "::1",
        "fe80::1",
        "fd00::1",
        "::ffff:10.0.0.1",
        "64:ff9b::a00:1",
        "::a00:1",
    ],
)
def test_private_addresses_are_refused_whatever_their_form(monkeypatch, address: str) -> None:
    net = Net(monkeypatch, _no_request, {"keys.example.com": [address]})
    with pytest.raises(DestinationError, match="not a reachable public https address"):
        safe_fetch.get_text("https://keys.example.com/a.keys")
    host = f"[{address}]" if ":" in address else address
    with pytest.raises(DestinationError, match="not a reachable public https address"):
        safe_fetch.get_text(f"https://{host}/a.keys")
    assert net.requests == []


def test_one_private_answer_among_public_ones_is_enough_to_refuse(monkeypatch) -> None:
    Net(monkeypatch, _no_request, {"example.com": [PUBLIC, "10.0.0.5"]})
    with pytest.raises(DestinationError, match="not a reachable public https address"):
        safe_fetch.get_text("https://example.com/a.keys")


@pytest.mark.parametrize(
    ("url", "message"),
    [
        ("http://example.com/a.keys", ONLY_HTTPS),
        ("ftp://example.com/a.keys", ONLY_HTTPS),
        ("https://example.com:8443/a.keys", ONLY_HTTPS),
        ("https://example.com:80/a.keys", ONLY_HTTPS),
        ("https:///a.keys", NOT_REACHABLE),
        ("https://example.com:99999/a.keys", NOT_REACHABLE),
        ("https://user:pw@example.com/a.keys", NOT_REACHABLE),
        ("https://[/a.keys", NOT_REACHABLE),
        ("https://[::1/a.keys", NOT_REACHABLE),
        # Same answer for a name that doesn't resolve as for one that isn't public.
        ("https://unknown.example.org/a.keys", NOT_REACHABLE),
        ("https://" + "x" * 70 + ".example.org/a.keys", NOT_REACHABLE),
    ],
)
def test_other_destinations_are_refused_before_any_request(
    monkeypatch, url: str, message: str
) -> None:
    net = Net(monkeypatch, _no_request)
    with pytest.raises(DestinationError) as raised:
        safe_fetch.get_text(url)
    assert str(raised.value) == message
    assert net.requests == []


def test_redirects_are_followed_against_the_host_name_and_checked_again(monkeypatch) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/jdoe-example.keys":
            return httpx.Response(302, headers={"location": "/users/jdoe-example.keys"})
        if request.url.path == "/users/jdoe-example.keys":
            return httpx.Response(301, headers={"location": "https://cdn.example.org/k?u=1"})
        return httpx.Response(200, text=KEY_A)

    net = Net(monkeypatch, handler, {"example.com": [PUBLIC], "cdn.example.org": [OTHER]})
    assert safe_fetch.get_text("https://example.com/jdoe-example.keys").text == KEY_A
    seen = [(r.headers["host"], str(r.url)) for r in net.requests]
    assert seen == [
        ("example.com", f"https://{PUBLIC}/jdoe-example.keys"),
        ("example.com", f"https://{PUBLIC}/users/jdoe-example.keys"),
        ("cdn.example.org", f"https://{OTHER}/k?u=1"),
    ]
    assert net.resolved == ["example.com", "example.com", "cdn.example.org"]


@pytest.mark.parametrize(
    "location",
    [
        "https://lan.example.org/a.keys",
        "https://10.0.0.1/a.keys",
        "https://[::ffff:127.0.0.1]/a.keys",
        "http://example.com/a.keys",
        "https://example.com:8443/a.keys",
    ],
)
def test_a_redirect_to_a_refused_destination_is_refused(monkeypatch, location: str) -> None:
    net = Net(
        monkeypatch,
        lambda r: httpx.Response(302, headers={"location": location}),
        {"example.com": [PUBLIC], "lan.example.org": ["192.168.0.2"]},
    )
    with pytest.raises(DestinationError):
        safe_fetch.get_text("https://example.com/a.keys")
    assert len(net.requests) == 1


def test_too_many_redirects_and_a_redirect_without_an_address(monkeypatch) -> None:
    net = Net(monkeypatch, lambda r: httpx.Response(307, headers={"location": "/again"}))
    with pytest.raises(safe_fetch.FetchFailed, match="more than 3 redirects"):
        safe_fetch.get_text("https://example.com/a.keys")
    assert len(net.requests) == 4
    Net(monkeypatch, lambda r: httpx.Response(302))
    with pytest.raises(safe_fetch.FetchFailed, match="without an address"):
        safe_fetch.get_text("https://example.com/a.keys")


def test_an_oversized_body_is_cut_at_the_last_whole_line(monkeypatch) -> None:
    line = "x" * 99
    sent = []

    def body():
        for _ in range(2000):  # about 200 KB, sent in pieces
            sent.append(1)
            yield (line + "\n").encode()

    Net(monkeypatch, lambda r: httpx.Response(200, content=body()))
    page = safe_fetch.get_text("https://example.com/a.keys", max_lines=10_000)
    assert page.truncated is True
    assert len(page.text.encode()) <= safe_fetch.MAX_BYTES
    assert set(page.text.split("\n")) == {line}
    assert len(sent) < 700  # reading stopped: the rest was never downloaded


@pytest.mark.parametrize(
    ("lines", "truncated"),
    [(100, False), (101, True), (500, True)],
)
def test_at_most_100_lines_are_read(monkeypatch, lines: int, truncated: bool) -> None:
    text = "".join(f"line {i}\n" for i in range(lines))
    Net(monkeypatch, lambda r: httpx.Response(200, text=text))
    page = safe_fetch.get_text("https://example.com/a.keys")
    assert page.truncated is truncated
    assert len(page.text.split("\n")) == min(lines, 100)
    unterminated = "".join(f"line {i}\n" for i in range(100)) + "line 100"
    Net(monkeypatch, lambda r: httpx.Response(200, text=unterminated))
    assert safe_fetch.get_text("https://example.com/a.keys").truncated is True


def test_a_slow_server_hits_the_time_limit(monkeypatch) -> None:
    now = [100.0]
    monkeypatch.setattr(safe_fetch, "_clock", lambda: now[0])

    def drip():
        for _ in range(100):
            now[0] += 3.0  # each piece takes 3 s
            yield b"ssh-ed25519 AAAA\n"

    Net(monkeypatch, lambda r: httpx.Response(200, content=drip()))
    with pytest.raises(safe_fetch.FetchFailed, match="took too long"):
        safe_fetch.get_text("https://example.com/a.keys")
    assert now[0] <= 100.0 + safe_fetch.TIMEOUT_SECONDS + 3.0

    # A deadline already passed (the preview's own): no request at all.
    net = Net(monkeypatch, _no_request)
    with pytest.raises(safe_fetch.FetchFailed, match="took too long"):
        safe_fetch.get_text("https://example.com/a.keys", deadline=now[0] - 1)
    assert net.requests == []


def test_redirect_chains_share_one_deadline(monkeypatch) -> None:
    now = [0.0]
    monkeypatch.setattr(safe_fetch, "_clock", lambda: now[0])

    def handler(request: httpx.Request) -> httpx.Response:
        now[0] += 4.0
        return httpx.Response(302, headers={"location": "/next"})

    net = Net(monkeypatch, handler)
    with pytest.raises(safe_fetch.FetchFailed, match="took too long"):
        safe_fetch.get_text("https://example.com/a.keys")
    assert len(net.requests) == 3  # 12 s > 10 s: no fourth request


@pytest.mark.parametrize(
    ("error", "message"),
    [
        (httpx.ReadTimeout("slow"), "took too long"),
        (httpx.ConnectError("refused"), "not a reachable public https address"),
    ],
)
def test_network_failures(monkeypatch, error: Exception, message: str) -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise error

    Net(monkeypatch, handler)
    with pytest.raises((safe_fetch.FetchFailed, DestinationError), match=message):
        safe_fetch.get_text("https://example.com/a.keys")


def test_proxy_settings_from_the_environment_are_ignored(monkeypatch) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.example.org:3128")
    net = Net(monkeypatch, lambda r: httpx.Response(200, text=KEY_A))
    safe_fetch.get_text("https://example.com/a.keys")
    assert net.requests[0].headers["host"] == "example.com"


# ------------------------------------------------------------------ fix round: limits that hold


def test_only_uncompressed_pages_are_read(monkeypatch) -> None:
    packed = gzip.compress(b"ssh-ed25519 AAAA\n" * 50_000)  # 850 KB once unpacked
    net = Net(
        monkeypatch,
        lambda r: httpx.Response(200, content=packed, headers={"content-encoding": "gzip"}),
    )
    with pytest.raises(safe_fetch.FetchFailed, match="the server sent a compressed page"):
        safe_fetch.get_text("https://example.com/a.keys")
    assert net.requests[0].headers["accept-encoding"] == "identity"
    for encoding in ("identity", ""):
        Net(
            monkeypatch,
            lambda r, e=encoding: httpx.Response(200, text=KEY_A, headers={"content-encoding": e}),
        )
        assert safe_fetch.get_text("https://example.com/a.keys").text == KEY_A


class _Server:
    """A local plain-TCP server: counts connections and answers each with `respond(conn)`."""

    def __init__(self, respond) -> None:
        self.sock = socket.create_server(("127.0.0.1", 0))
        self.port = self.sock.getsockname()[1]
        self.accepted = 0
        self.stop = threading.Event()
        self.respond = respond
        self.thread = threading.Thread(target=self._serve, daemon=True)
        self.thread.start()

    def _serve(self) -> None:
        self.sock.settimeout(0.2)
        while not self.stop.is_set():
            try:
                conn, _ = self.sock.accept()
            except TimeoutError:
                continue
            self.accepted += 1
            threading.Thread(target=self._answer, args=(conn,), daemon=True).start()

    def _answer(self, conn: socket.socket) -> None:
        with conn:
            conn.settimeout(10)
            try:
                while True:
                    request = b""
                    while b"\r\n\r\n" not in request:
                        piece = conn.recv(4096)
                        if not piece:
                            return
                        request += piece
                    if not self.respond(conn, self.stop):
                        return
            except OSError:
                return

    def close(self) -> None:
        self.stop.set()
        self.thread.join(2)
        self.sock.close()


def test_a_server_trickling_its_headers_is_cut_off_at_the_deadline() -> None:
    def trickle(conn: socket.socket, stop: threading.Event) -> bool:
        conn.sendall(b"HTTP/1.1 200 OK\r\nX-Slow: ")
        for _ in range(300):  # one byte every 50 ms: 15 s of headers
            if stop.wait(0.05):
                break
            conn.sendall(b"a")
        return False

    server = _Server(trickle)
    try:
        start = time.monotonic()
        transport = safe_fetch.DeadlineTransport(start + 0.5)
        with httpx.Client(transport=transport) as client, pytest.raises(httpx.TimeoutException):
            # A generous per-operation timeout: only the deadline can stop it.
            client.get(f"http://127.0.0.1:{server.port}/", timeout=30)
        assert time.monotonic() - start < 1.5
    finally:
        server.close()


def test_the_deadline_transport_never_reuses_a_connection() -> None:
    def ok(conn: socket.socket, stop: threading.Event) -> bool:
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        return True  # would serve another request on the same connection

    server = _Server(ok)
    try:
        transport = safe_fetch.DeadlineTransport(time.monotonic() + 5)
        with httpx.Client(transport=transport) as client:
            for _ in range(2):
                assert client.get(f"http://127.0.0.1:{server.port}/").text == "ok"
        assert server.accepted == 2
    finally:
        server.close()


def test_each_redirect_hop_gets_a_connection_of_its_own(monkeypatch) -> None:
    """Two host names on the same address: the second hop must not ride on the first one's
    connection (and certificate check)."""
    made = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.headers["host"] == "example.com":
            return httpx.Response(302, headers={"location": "https://cdn.example.org/a.keys"})
        return httpx.Response(200, text=KEY_A)

    Net(monkeypatch, handler, {"example.com": [PUBLIC], "cdn.example.org": [PUBLIC]})
    real = safe_fetch._new_transport

    def counted(deadline: float, on_connect):
        made.append(deadline)
        return real(deadline, on_connect)

    monkeypatch.setattr(safe_fetch, "_new_transport", counted)
    contacted: list[str] = []
    safe_fetch.get_text("https://example.com/a.keys", contacted=contacted)
    assert len(made) == 2
    assert contacted == ["example.com", "cdn.example.org"]
    # Without a stand-in, each hop's transport is a DeadlineTransport, which keeps no
    # connection for reuse (see the test above).
    monkeypatch.setattr(safe_fetch, "default_transport", None)
    assert isinstance(real(time.monotonic() + 1, lambda: None), safe_fetch.DeadlineTransport)


def test_a_hanging_resolver_stops_at_the_deadline(monkeypatch) -> None:
    release = threading.Event()

    def hang(host: str, port: int):
        release.wait(10)
        return [ipaddress.ip_address(PUBLIC)]

    monkeypatch.setattr(safe_fetch, "_resolve", hang)
    monkeypatch.setattr(safe_fetch, "default_transport", httpx.MockTransport(_no_request))
    start = time.monotonic()
    try:
        with pytest.raises(safe_fetch.FetchFailed, match="took too long"):
            safe_fetch.get_text("https://example.com/a.keys", deadline=start + 0.3)
        assert time.monotonic() - start < 1.0
    finally:
        release.set()


def test_a_resolver_error_is_the_same_answer_as_a_private_address(monkeypatch) -> None:
    def broken(host: str, port: int):
        raise UnicodeError("label too long")

    monkeypatch.setattr(safe_fetch, "_resolve", broken)
    with pytest.raises(DestinationError) as raised:
        safe_fetch.get_text("https://example.com/a.keys")
    assert str(raised.value) == NOT_REACHABLE


@pytest.mark.parametrize(
    "location",
    ["https://exa\x00mple.com/a.keys", "https://example.com/a\nb.keys", "https://[", "//["],
)
def test_a_malformed_redirect_address_is_refused(monkeypatch, location: str) -> None:
    Net(monkeypatch, lambda r: httpx.Response(302, headers={"location": location}))
    with pytest.raises(DestinationError) as raised:
        safe_fetch.get_text("https://example.com/a.keys")
    assert str(raised.value) == NOT_REACHABLE


def test_control_characters_in_the_url_are_refused(monkeypatch) -> None:
    net = Net(monkeypatch, lambda r: httpx.Response(200, text=KEY_A))
    for url in ("https://example.com/a\x00.keys", "https://example.com/a\x7f b.keys"):
        with pytest.raises(DestinationError) as raised:
            safe_fetch.get_text(url)
        assert str(raised.value) == NOT_REACHABLE
    assert net.requests == []


# ------------------------------------------------------------------ host names, SNI, bookkeeping


@pytest.mark.parametrize(
    ("url", "host", "sni"),
    [
        ("https://example.com/a.keys", "example.com", "example.com"),
        ("https://[2606:4700:4700::1111]/a.keys", "[2606:4700:4700::1111]", None),
        ("https://[2606:4700:4700:0::1111]/a.keys", "[2606:4700:4700:0::1111]", None),
        ("https://93.184.215.14/a.keys", "93.184.215.14", None),
    ],
)
def test_the_host_header_and_sni_name(monkeypatch, url: str, host: str, sni: str | None) -> None:
    net = Net(monkeypatch, lambda r: httpx.Response(200, text=KEY_A))
    contacted: list[str] = []
    safe_fetch.get_text(url, contacted=contacted)
    (request,) = net.requests
    assert request.headers["host"] == host
    assert request.extensions.get("sni_hostname") == sni
    assert contacted == [host.strip("[]")]


def _self_signed(tmp_path) -> tuple[str, str]:
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import NameOID

    key = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "localhost")])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(name)
        .issuer_name(name)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(minutes=5))
        .not_valid_after(now + dt.timedelta(hours=1))
        .add_extension(x509.SubjectAlternativeName([x509.DNSName("localhost")]), critical=False)
        .sign(key, hashes.SHA256())
    )
    cert_file, key_file = tmp_path / "cert.pem", tmp_path / "key.pem"
    cert_file.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_file.write_bytes(
        key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        )
    )
    return str(cert_file), str(key_file)


def test_no_sni_name_is_sent_for_an_address(tmp_path) -> None:
    """With no sni_hostname, the TLS handshake gets the address, and Python's ssl module sends
    no SNI for an address (and checks the certificate against it)."""
    import ssl

    seen: list[str | None] = []
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(*_self_signed(tmp_path))
    context.sni_callback = lambda sock, name, ctx: seen.append(name)
    listener = socket.create_server(("127.0.0.1", 0))
    port = listener.getsockname()[1]

    def serve() -> None:
        for _ in range(2):
            conn, _ = listener.accept()
            with conn, contextlib.suppress(OSError, ssl.SSLError):
                conn.settimeout(5)
                context.wrap_socket(conn, server_side=True).close()

    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    try:
        for extensions in ({}, {"sni_hostname": "localhost"}):
            transport = safe_fetch.DeadlineTransport(time.monotonic() + 5)
            with httpx.Client(transport=transport) as client, pytest.raises(httpx.ConnectError):
                # The self-signed certificate fails the check: only the handshake matters here.
                client.get(f"https://127.0.0.1:{port}/", extensions=extensions)
        thread.join(5)
    finally:
        listener.close()
    assert seen == [None, "localhost"]


class _Stream(httpcore.NetworkStream):
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True

    def start_tls(self, *args, **kwargs):  # pragma: no cover - must not be reached
        raise AssertionError("no handshake after the deadline")


def test_a_connection_out_of_time_before_its_handshake_is_closed() -> None:
    inner = _Stream()
    stream = safe_fetch._DeadlineStream(inner, time.monotonic() - 1)
    with pytest.raises(httpcore.TimeoutException):
        stream.start_tls(ssl_context=None, server_hostname="example.com")
    assert inner.closed


def test_only_hosts_a_connection_was_opened_to_are_recorded(monkeypatch) -> None:
    def refuse(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    for handler, url in (
        (lambda r: httpx.Response(200, text=KEY_A), "https://example.com/a\x00.keys"),
        (refuse, "https://example.com/a.keys"),
    ):
        Net(monkeypatch, handler)
        contacted: list[str] = []
        with pytest.raises(DestinationError):
            safe_fetch.get_text(url, contacted=contacted)
        assert contacted == []


def test_the_real_transport_reports_each_connection_it_opens() -> None:
    def ok(conn: socket.socket, stop: threading.Event) -> bool:
        conn.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        return False

    server = _Server(ok)
    opened: list[int] = []
    try:
        transport = safe_fetch.DeadlineTransport(time.monotonic() + 5, lambda: opened.append(1))
        with httpx.Client(transport=transport) as client:
            assert client.get(f"http://127.0.0.1:{server.port}/").text == "ok"
    finally:
        server.close()
    assert opened == [1]
    closed = socket.create_server(("127.0.0.1", 0))
    port = closed.getsockname()[1]
    closed.close()  # nothing listens there now
    transport = safe_fetch.DeadlineTransport(time.monotonic() + 5, lambda: opened.append(2))
    with httpx.Client(transport=transport) as client, pytest.raises(httpx.ConnectError):
        client.get(f"http://127.0.0.1:{port}/")
    assert opened == [1]


def test_the_real_network_path_goes_through_the_deadline_transport(monkeypatch) -> None:
    """Without a stand-in, get_text uses DeadlineTransport, whose pool keeps no connection and
    connects through the deadline backend. If an httpx or httpcore upgrade stops using the
    replaced pool, this fails instead of the deadlines being lost without notice."""
    monkeypatch.setattr(safe_fetch, "default_transport", None)
    monkeypatch.setattr(safe_fetch, "_resolve", lambda host, port: [ipaddress.ip_address(PUBLIC)])
    made: list[httpx.BaseTransport] = []
    real = safe_fetch._new_transport
    monkeypatch.setattr(
        safe_fetch, "_new_transport", lambda d, c: made.append(real(d, c)) or made[-1]
    )
    through_ours: list[tuple[str, int, float]] = []
    elsewhere: list[str] = []

    def ours(self, host, port, timeout=None, local_address=None, socket_options=None):
        through_ours.append((host, port, timeout))
        raise httpcore.ConnectError("not in tests")

    def anything_else(self, host, *args, **kwargs):
        elsewhere.append(host)
        raise httpcore.ConnectError("not in tests")

    monkeypatch.setattr(safe_fetch._DeadlineBackend, "connect_tcp", ours)
    monkeypatch.setattr(httpcore.SyncBackend, "connect_tcp", anything_else)
    with pytest.raises(DestinationError):
        safe_fetch.get_text("https://example.com/a.keys", deadline=time.monotonic() + 3)
    (transport,) = made
    assert isinstance(transport, safe_fetch.DeadlineTransport)
    pool = transport._pool
    assert isinstance(pool, httpcore.ConnectionPool)
    assert pool._max_keepalive_connections == 0
    assert pool._keepalive_expiry == 0
    assert isinstance(pool._network_backend, safe_fetch._DeadlineBackend)
    assert elsewhere == []
    ((host, port, timeout),) = through_ours
    assert (host, port) == (PUBLIC, 443)
    assert timeout is not None and timeout <= 3
