"""Validate publicly reachable citation URLs before submitting notes to X."""

import http.client
import ipaddress
import re
import socket
import ssl
from collections.abc import Iterator
from functools import lru_cache
from html.parser import HTMLParser
from itertools import pairwise
from unicodedata import normalize
from urllib.parse import quote, urljoin, urlsplit

import requests

_TLS = ssl.create_default_context()
_REDIRECTS = {301, 302, 303, 307, 308}
_MAX_PAGE_BYTES = 1_500_000
_DNS_RESOLVERS = ("https://1.1.1.1/dns-query", "https://dns.google/resolve")
_CJK_SPAN = re.compile(r"[\u3040-\u30ff\u3400-\u4dbf\u4e00-\u9fff]+")


def comparable_text(text: str) -> str:
    return " ".join(normalize("NFKC", text).casefold().split())


def _passage_terms(text: str) -> set[str]:
    terms = set(re.findall(r"[^\W_]{3,}", text))
    # Japanese and Chinese words often have no whitespace between them.
    for span in _CJK_SPAN.findall(text):
        terms.update(first + second for first, second in pairwise(span))
    return terms


class _PageText(HTMLParser):
    _hidden = frozenset({"script", "style", "template", "noscript", "head", "title"})
    _blocks = frozenset({
        "article", "blockquote", "br", "dd", "div", "dt", "figcaption", "h1", "h2", "h3",
        "h4", "h5", "h6", "li", "main", "p", "pre", "section", "td", "th", "tr",
    })

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.hidden: list[str] = []

    def handle_starttag(self, tag, attrs):
        # HTML permits omitting </head> before the body.
        if self.hidden == ["head"] and (tag == "body" or tag in self._blocks):
            self.hidden.pop()
        if tag in self._hidden:
            self.hidden.append(tag)
        elif not self.hidden and tag in self._blocks:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.hidden and tag == self.hidden[-1]:
            self.hidden.pop()
        elif not self.hidden and tag in self._blocks:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.hidden:
            self.parts.append(re.sub(r"\s+", " ", data))


@lru_cache(maxsize=256)
def _public_addresses(host: str) -> tuple[str, ...]:
    # Ask a public resolver over HTTPS, including on networks that require the system proxy.
    # Only the resolver request uses the proxy; source connections still pin a public address.
    with requests.Session() as session:
        for resolver in _DNS_RESOLVERS:
            try:
                for query_type, record_type in (("A", 1), ("AAAA", 28)):
                    response = session.get(
                        resolver, params={"name": host, "type": query_type},
                        headers={"Accept": "application/dns-json"}, timeout=5, allow_redirects=False,
                    )
                    response.raise_for_status()
                    answer = response.json()
                    if answer.get("Status") not in (0, 3):
                        raise ValueError("The public resolver could not process the query")
                    addresses = tuple(dict.fromkeys(
                        row["data"] for row in answer.get("Answer", []) if row.get("type") == record_type
                    ))
                    if addresses:
                        parsed = (ipaddress.ip_address(ip) for ip in addresses)
                        return addresses if all(ip.is_global and not ip.is_multicast for ip in parsed) else ()
                return ()
            except (requests.RequestException, KeyError, ValueError):
                continue
    return ()


def _url_connection(url: str) -> tuple[str, int, tuple[str, ...], str]:
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("Expected an HTTP URL")
    if parts.username is not None or parts.password is not None or "\\" in url:
        raise ValueError("Unexpected URL credentials or escape")
    port = 443 if parts.scheme == "https" else 80
    if parts.port not in (None, port):
        raise ValueError("Unexpected URL port")
    hostname = parts.hostname.encode("idna").decode("ascii").lower().rstrip(".")
    if not re.fullmatch(r"[a-z0-9.-]+\.[a-z][a-z0-9-]*", hostname):
        raise ValueError("Expected a public domain name")
    addresses = _public_addresses(hostname)
    if not addresses:
        raise ValueError("URL does not resolve to a public address")
    path = parts.path or "/"
    if parts.query:
        path += "?" + parts.query
    return hostname, port, addresses, quote(path, safe="/%?:@!$&'()*+,;=[]")


def _get(url: str, *, read_text: bool) -> tuple[int, str | None, str]:
    host, port, addresses, path = _url_connection(url)
    # Connect to a verified IP to avoid DNS changing between validation and access.
    last_error = OSError("Public URL did not respond")
    for ip in addresses[:2]:
        try:
            with socket.create_connection((ip, port), timeout=5) as connection:
                client = http.client.HTTPConnection(host, port, timeout=5)
                client.sock = _TLS.wrap_socket(connection, server_hostname=host) if port == 443 else connection
                try:
                    client.request("GET", path, headers={"Host": host, "Connection": "close", "Accept-Encoding": "identity"})
                    with client.getresponse() as response:
                        content = ""
                        media_type = response.headers.get_content_type()
                        if read_text and response.status == 200 and media_type in {"text/html", "text/plain", "application/xhtml+xml"}:
                            encoding = response.headers.get_content_charset() or "utf-8"
                            content = response.read(_MAX_PAGE_BYTES).decode(encoding, errors="replace")
                            if media_type != "text/plain":
                                parser = _PageText()
                                parser.feed(content)
                                parser.close()
                                content = "".join(parser.parts)
                        return response.status, response.getheader("Location"), content
                finally:
                    client.close()
        except OSError as error:
            last_error = error
    raise last_error


def _resolve_page(url: str, *, read_text: bool, failure: list[str] | None = None) -> tuple[str, str] | None:
    reason = "redirect_limit"
    retried = False
    try:
        for _ in range(5):
            try:
                status, location, content = _get(url, read_text=read_text)
            except (TimeoutError, ConnectionResetError, http.client.RemoteDisconnected):
                if retried:
                    raise
                retried = True
                status, location, content = _get(url, read_text=read_text)
            if status == 200:
                return url, content
            if status not in _REDIRECTS or not location:
                reason = f"http_{status}"
                break
            url = urljoin(url, location)
    except (OSError, ValueError, LookupError, http.client.HTTPException):
        reason = "page_unreachable"
    if failure is not None:
        failure.append(reason)
    return None


def returns_http_200(url: str) -> bool:
    return _resolve_page(url, read_text=False) is not None


def verify_quotation(url: str, excerpt: str, *, rejections: dict[str, str] | None = None) -> str | None:
    """Return the final citation URL when the fetched page contains the quote."""
    quote = comparable_text(excerpt)
    if not 30 <= len(quote) <= 450:
        reason = "invalid_quote_length"
    else:
        failure: list[str] = []
        page = _resolve_page(url, read_text=True, failure=failure)
        if page is None:
            reason = failure[0] if failure else "page_unreachable"
        else:
            final_url, content = page
            readable = comparable_text(content)
            if quote in readable:
                return final_url
            reason = "quote_mismatch" if readable else "page_has_no_readable_text"
    if rejections is not None:
        rejections[url] = reason
    return None


def _passage_candidates(content: str) -> Iterator[str]:
    pending = ""
    for block in content.splitlines():
        passage = " ".join(block.split())
        if not passage:
            continue
        # Keep short labels and adjacent table cells together in page order.
        if pending and len(comparable_text(passage)) < 30:
            passage = f"{pending} {passage}".strip()
        if len(comparable_text(passage)) < 30:
            pending = passage
            continue
        pending = ""
        if len(passage) <= 450:
            yield passage
            continue

        # Slice the original text so punctuation and unspaced scripts survive.
        # Overlap windows when a single sentence exceeds the quotation limit.
        start = 0
        for end in re.finditer(r"""[.!?]["'”’)]*(?=\s)|[。！？][」』”’]*|\Z""", passage):
            stop = end.end()
            if stop - start < 30:
                continue
            if 0 < len(passage) - stop < 30 and len(passage) - start <= 450:
                continue
            while stop - start > 450:
                cut = passage.rfind(" ", start + 350, start + 451)
                yield passage[start:cut if cut != -1 else start + 450].strip()
                boundary = passage.find(" ", start + 250, start + 301)
                start = boundary + 1 if boundary != -1 else start + 300
            yield passage[start:stop].strip()
            start = stop + int(passage.startswith(" ", stop))


def citation_passages(url: str, query: str) -> list[str]:
    """Find a few contiguous passages from a reachable public page for source review."""
    page = _resolve_page(url, read_text=True)
    if page is None:
        return []
    terms = _passage_terms(comparable_text(query))
    matches = []
    for excerpt in _passage_candidates(page[1]):
        comparable = comparable_text(excerpt)
        if 30 <= len(comparable) <= 450:
            overlap = len(terms.intersection(_passage_terms(comparable)))
            if overlap:
                matches.append((overlap, excerpt))
    matches.sort(key=lambda match: match[0], reverse=True)
    return list(dict.fromkeys(excerpt for _, excerpt in matches))[:3]


def load_post_photo(url: str) -> tuple[str, bytes] | None:
    """Read a small, publicly served X attachment for the research session only."""
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "pbs.twimg.com" or not re.fullmatch(r"/media/[\w.-]+", parts.path):
        return None
    return _load_x_image(f"https://pbs.twimg.com{parts.path}?format=jpg&name=small")


def load_post_video_preview(url: str) -> tuple[str, bytes] | None:
    parts = urlsplit(url)
    if parts.scheme != "https" or parts.netloc != "pbs.twimg.com":
        return None
    if not re.fullmatch(r"/(?:media|tweet_video_thumb|(?:amplify_video_thumb|ext_tw_video_thumb)/[0-9]+/img)/[\w.-]+",
                        parts.path):
        return None
    if parts.path.startswith("/media/"):
        return load_post_photo(url)
    return _load_x_image(f"https://pbs.twimg.com{parts.path}")


def _load_x_image(url: str) -> tuple[str, bytes] | None:
    try:
        with requests.get(url, stream=True, allow_redirects=False, timeout=(5, 8)) as response:
            media_type = response.headers.get("Content-Type", "").split(";", 1)[0]
            if response.status_code != 200 or media_type not in {"image/jpeg", "image/png", "image/webp"}:
                return None
            data = bytearray()
            for chunk in response.iter_content(16_384):
                data.extend(chunk)
                if len(data) > 512_000:
                    return None
            return (media_type, bytes(data)) if data else None
    except requests.RequestException:
        return None
