"""SSRF-safe HTTP/HTTPS URL verifier using socket-pinned http.client connections."""

from __future__ import annotations

import argparse
import concurrent.futures
import contextlib
import html
import http.client
import ipaddress
import json
import re
import socket
import ssl
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

from hyperfocused.models import AuditReport, ExitCode, Finding, Severity

USER_AGENT = "hyperfocused-url-probe/0.1 (read-only link verifier)"
MAX_REDIRECTS = 3
DEFAULT_TIMEOUT = 12
PER_URL_DEADLINE_S = 20.0
MAX_BODY_BYTES = 524_288  # 512 KiB
MAX_ERROR_BODY_BYTES = 65_536  # 64 KiB
MAX_JSONLD_DEPTH = 32
MAX_JSONLD_BYTES = 131_072  # 128 KiB
DEFAULT_WORKERS = 6

_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")
_LINK_LOCAL_V4 = ipaddress.ip_network("169.254.0.0/16")
_LINK_LOCAL_V6 = ipaddress.ip_network("fe80::/10")
_ULA_V6 = ipaddress.ip_network("fc00::/7")

_CONTROL_CHAR_RE = re.compile(r"[\x00-\x1f\x7f]")
_URL_EXTRACT_RE = re.compile(r"https?://[^\s\"'<>)\]]+")
_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_META_TAG_RE = re.compile(r"<meta\s+([^>]+)>", re.IGNORECASE | re.DOTALL)
_META_ATTR_RE = re.compile(
    r"""([a-zA-Z_:][a-zA-Z0-9_.:-]*)\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s"'=<>`]+))"""
)
_JSONLD_SCRIPT_RE = re.compile(
    r"""<script[^>]*type\s*=\s*["']application/ld\+json["'][^>]*>(.*?)</script>""",
    re.IGNORECASE | re.DOTALL,
)
_CHALLENGE_BODY_RE = re.compile(
    r"(?:cf-turnstile|turnstile|cf-challenge|g-recaptcha|recaptcha|hcaptcha|h-captcha|"
    r"altcha|datadome|checking your browser|verify you are human|"
    r"attention required!\s*\|\s*cloudflare|just a moment\.\.\.)",
    re.IGNORECASE,
)


class SSRFError(ValueError):
    """Raised when a URL fails scheme, syntax, DNS, or IP safety validation."""


def validate_url(url: str) -> tuple[str, str, int, str]:
    """Validate URL scheme/host/port/controls and return (scheme, host, port, target)."""
    if not isinstance(url, str) or not url.strip():
        raise SSRFError("URL must be a non-empty string")
    if _CONTROL_CHAR_RE.search(url):
        raise SSRFError("URL contains control characters")

    parsed = urlsplit(url.strip())
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"}:
        raise SSRFError(f"Disallowed URL scheme: {scheme!r}")
    if parsed.username is not None or parsed.password is not None or "@" in parsed.netloc:
        raise SSRFError("Embedded credentials in URL are forbidden")
    if "\\" in parsed.netloc:
        raise SSRFError("Backslashes in URL authority are forbidden")

    host = parsed.hostname
    if not host:
        raise SSRFError("URL is missing host")
    try:
        port = parsed.port
    except ValueError as exc:
        raise SSRFError(f"Invalid port in URL: {exc}") from exc
    if port is None:
        port = 443 if scheme == "https" else 80
    if not (1 <= port <= 65535):
        raise SSRFError(f"Port out of range: {port}")

    path = parsed.path or "/"
    target = f"{path}?{parsed.query}" if parsed.query else path
    return scheme, host, port, target


def is_public_ip(ip_str: str) -> bool:
    """Return True iff ip_str is a globally routable unicast public IP."""
    if not ip_str or "%" in ip_str:
        return False
    try:
        ip = ipaddress.ip_address(ip_str)
    except ValueError:
        return False

    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped

    if isinstance(ip, ipaddress.IPv4Address):
        if ip in _CGNAT_NET or ip in _LINK_LOCAL_V4:
            return False
    else:
        if ip in _LINK_LOCAL_V6 or ip in _ULA_V6:
            return False

    return not (
        not ip.is_global
        or ip.is_private
        or ip.is_loopback
        or ip.is_link_local
        or ip.is_multicast
        or ip.is_reserved
        or ip.is_unspecified
    )


def resolve_and_validate_host(
    host: str,
    port: int,
    *,
    resolver: Callable[..., Any] = socket.getaddrinfo,
) -> list[str]:
    """Resolve host via DNS and validate EVERY returned IP; fail closed on any private IP."""
    # If host is already an IP literal, validate directly without DNS
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:
        if not is_public_ip(host):
            raise SSRFError(f"Blocked non-public IP literal: {host}")
        return [host]

    try:
        infos = resolver(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise SSRFError(f"DNS resolution failed for {host}: {exc}") from exc

    if not infos:
        raise SSRFError(f"DNS returned no addresses for {host}")

    validated: list[str] = []
    seen: set[str] = set()
    for info in infos:
        sockaddr = info[4]
        ip_str = str(sockaddr[0])
        if not is_public_ip(ip_str):
            raise SSRFError(f"Blocked non-public IP {ip_str} for host {host}")
        if ip_str not in seen:
            seen.add(ip_str)
            validated.append(ip_str)
    return validated


def _format_host_header(host: str, scheme: str, port: int) -> str:
    default_port = 443 if scheme == "https" else 80
    host_fmt = f"[{host}]" if ":" in host else host
    if port == default_port:
        return host_fmt
    return f"{host_fmt}:{port}"


class _PinnedHTTPConnection(http.client.HTTPConnection):
    """HTTPConnection that connects directly to a pre-validated IP address."""

    def __init__(self, pinned_ip: str, port: int, timeout: float) -> None:
        super().__init__(pinned_ip, port=port, timeout=timeout)
        self.pinned_ip = pinned_ip

    def connect(self) -> None:
        self.sock = socket.create_connection((self.pinned_ip, self.port), self.timeout)


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to a validated IP while preserving SNI and cert verification."""

    def __init__(self, pinned_ip: str, orig_host: str, port: int, timeout: float) -> None:
        ctx = ssl.create_default_context()
        ctx.check_hostname = True
        ctx.verify_mode = ssl.CERT_REQUIRED
        super().__init__(pinned_ip, port=port, timeout=timeout, context=ctx)
        self.pinned_ip = pinned_ip
        self.orig_host = orig_host

    def connect(self) -> None:
        raw_sock = socket.create_connection((self.pinned_ip, self.port), self.timeout)
        try:
            self.sock = self._context.wrap_socket(raw_sock, server_hostname=self.orig_host)
        except Exception:
            raw_sock.close()
            raise


def _default_connection_factory(
    scheme: str,
    pinned_ip: str,
    orig_host: str,
    port: int,
    timeout: float,
) -> http.client.HTTPConnection:
    if scheme == "https":
        return _PinnedHTTPSConnection(pinned_ip, orig_host, port, timeout)
    return _PinnedHTTPConnection(pinned_ip, port, timeout)


def _jsonld_within_depth(obj: Any, max_depth: int = MAX_JSONLD_DEPTH) -> bool:
    stack: list[tuple[Any, int]] = [(obj, 0)]
    while stack:
        cur, depth = stack.pop()
        if depth > max_depth:
            return False
        if isinstance(cur, dict):
            for v in cur.values():
                if isinstance(v, (dict, list)):
                    stack.append((v, depth + 1))
        elif isinstance(cur, list):
            for v in cur:
                if isinstance(v, (dict, list)):
                    stack.append((v, depth + 1))
    return True


def _extract_html_metadata(body_text: str) -> dict[str, Any]:
    meta: dict[str, Any] = {}
    title_m = _TITLE_RE.search(body_text)
    if title_m:
        meta["title"] = html.unescape(re.sub(r"\s+", " ", title_m.group(1)).strip())[:240]

    for tag_m in _META_TAG_RE.finditer(body_text):
        attrs: dict[str, str] = {}
        for a_m in _META_ATTR_RE.finditer(tag_m.group(1)):
            key = a_m.group(1).lower()
            val = a_m.group(2) if a_m.group(2) is not None else (
                a_m.group(3) if a_m.group(3) is not None else (a_m.group(4) or "")
            )
            attrs[key] = html.unescape(val).strip()
        prop = attrs.get("property", attrs.get("name", "")).lower()
        content = attrs.get("content", "")
        if prop == "og:title" and content:
            meta["og_title"] = content[:240]
        elif prop == "og:description" and content:
            meta["og_description"] = content[:400]
        elif prop == "description" and content and "description" not in meta:
            meta["description"] = content[:400]

    jsonld_items: list[dict[str, Any]] = []
    for j_m in _JSONLD_SCRIPT_RE.finditer(body_text):
        raw_blob = j_m.group(1).strip()
        if not raw_blob or len(raw_blob.encode("utf-8", errors="replace")) > MAX_JSONLD_BYTES:
            continue
        try:
            parsed = json.loads(raw_blob)
        except json.JSONDecodeError:
            continue
        if not _jsonld_within_depth(parsed, MAX_JSONLD_DEPTH):
            continue
        entries = parsed if isinstance(parsed, list) else [parsed]
        for entry in entries:
            if isinstance(entry, dict):
                summary = {
                    k: entry[k]
                    for k in ("@type", "name", "headline", "datePublished", "dateModified")
                    if k in entry
                }
                if summary:
                    jsonld_items.append(summary)
    if jsonld_items:
        meta["json_ld"] = jsonld_items[:5]
    return meta


def _read_bounded(
    response: Any,
    cap: int,
    deadline: float,
) -> tuple[bytes, bool]:
    chunks: list[bytes] = []
    total = 0
    truncated = False
    while total < cap:
        if time.monotonic() >= deadline:
            truncated = True
            break
        remaining = cap - total
        chunk_size = min(16_384, remaining)
        data = response.read(chunk_size)
        if not data:
            break
        chunks.append(data)
        total += len(data)
        if total >= cap:
            # Peek if more bytes remain without storing them
            extra = response.read(1)
            if extra:
                truncated = True
            break
    return b"".join(chunks), truncated


def _has_challenge_markers(headers: dict[str, str], body_text: str) -> bool:
    cf_mitigated = headers.get("cf-mitigated", "").lower()
    if "challenge" in cf_mitigated:
        return True
    server = headers.get("server", "").lower()
    if "datadome" in server:
        return True
    return _CHALLENGE_BODY_RE.search(body_text) is not None


def probe_url(
    url: str,
    *,
    timeout: float = DEFAULT_TIMEOUT,
    resolver: Callable[..., Any] = socket.getaddrinfo,
    connection_factory: Callable[..., Any] | None = None,
) -> dict[str, Any]:
    """Probe a single URL safely with SSRF checks, pinned sockets, and redirect limits."""
    factory = connection_factory or _default_connection_factory
    deadline = time.monotonic() + PER_URL_DEADLINE_S
    current_url = url.strip()
    redirects = 0
    chain: list[str] = [current_url]

    try:
        for hop in range(MAX_REDIRECTS + 1):
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return {
                    "url": url,
                    "final_url": current_url,
                    "verdict": "UNVERIFIED_BLOCKED",
                    "status_code": 0,
                    "redirects": redirects,
                    "error": "per-URL deadline exceeded",
                    "chain": chain,
                }

            scheme, host, port, target = validate_url(current_url)
            ips = resolve_and_validate_host(host, port, resolver=resolver)
            pinned_ip = ips[0]
            eff_timeout = max(0.1, min(float(timeout), remaining))
            host_header = _format_host_header(host, scheme, port)

            conn = factory(scheme, pinned_ip, host, port, eff_timeout)
            try:
                conn.putrequest("GET", target, skip_host=True, skip_accept_encoding=True)
                conn.putheader("Host", host_header)
                conn.putheader("User-Agent", USER_AGENT)
                conn.putheader("Accept", "text/html,application/xhtml+xml,application/json;q=0.9,*/*;q=0.5")
                conn.putheader("Connection", "close")
                conn.endheaders()

                resp = conn.getresponse()
                status_code = int(resp.status)
                raw_headers = resp.getheaders()
                headers = {str(k).lower(): str(v) for k, v in raw_headers}

                if status_code in {301, 302, 303, 307, 308}:
                    location = headers.get("location", "").strip()
                    if not location:
                        return {
                            "url": url,
                            "final_url": current_url,
                            "verdict": "DEAD_LINK",
                            "status_code": status_code,
                            "redirects": redirects,
                            "error": "redirect missing Location header",
                            "chain": chain,
                        }
                    if hop >= MAX_REDIRECTS:
                        return {
                            "url": url,
                            "final_url": current_url,
                            "verdict": "UNVERIFIED_BLOCKED",
                            "status_code": status_code,
                            "redirects": redirects,
                            "error": f"redirect limit exceeded (max {MAX_REDIRECTS})",
                            "chain": chain,
                        }
                    next_url = urljoin(current_url, location)
                    redirects += 1
                    current_url = next_url
                    chain.append(current_url)
                    continue

                body_cap = MAX_ERROR_BODY_BYTES if status_code >= 400 else MAX_BODY_BYTES
                body_bytes, truncated = _read_bounded(resp, body_cap, deadline)
            finally:
                with contextlib.suppress(OSError):
                    conn.close()

            body_text = body_bytes.decode("utf-8", errors="replace")
            content_type = headers.get("content-type", "")

            if status_code in {401, 403, 429, 503} or _has_challenge_markers(headers, body_text):
                return {
                    "url": url,
                    "final_url": current_url,
                    "verdict": "UNVERIFIED_BLOCKED",
                    "status_code": status_code,
                    "redirects": redirects,
                    "bytes_read": len(body_bytes),
                    "truncated": truncated,
                    "content_type": content_type,
                    "pinned_ip": pinned_ip,
                    "user_agent": USER_AGENT,
                    "chain": chain,
                }

            if status_code in {404, 410}:
                return {
                    "url": url,
                    "final_url": current_url,
                    "verdict": "DEAD_LINK",
                    "status_code": status_code,
                    "redirects": redirects,
                    "bytes_read": len(body_bytes),
                    "truncated": truncated,
                    "content_type": content_type,
                    "pinned_ip": pinned_ip,
                    "user_agent": USER_AGENT,
                    "chain": chain,
                }

            if 200 <= status_code < 300:
                meta = _extract_html_metadata(body_text) if "html" in content_type.lower() or "<title" in body_text.lower() else {}
                return {
                    "url": url,
                    "final_url": current_url,
                    "verdict": "HARD_EVIDENCE",
                    "status_code": status_code,
                    "redirects": redirects,
                    "bytes_read": len(body_bytes),
                    "truncated": truncated,
                    "content_type": content_type,
                    "pinned_ip": pinned_ip,
                    "user_agent": USER_AGENT,
                    "metadata": meta,
                    "chain": chain,
                }

            verdict = "DEAD_LINK" if 400 <= status_code < 500 else "UNVERIFIED_BLOCKED"
            return {
                "url": url,
                "final_url": current_url,
                "verdict": verdict,
                "status_code": status_code,
                "redirects": redirects,
                "bytes_read": len(body_bytes),
                "truncated": truncated,
                "content_type": content_type,
                "pinned_ip": pinned_ip,
                "user_agent": USER_AGENT,
                "chain": chain,
            }
    except SSRFError as exc:
        return {
            "url": url,
            "final_url": current_url,
            "verdict": "BLOCKED_SSRF",
            "status_code": 0,
            "redirects": redirects,
            "error": str(exc),
            "chain": chain,
        }
    except (OSError, ssl.SSLError, http.client.HTTPException) as exc:
        return {
            "url": url,
            "final_url": current_url,
            "verdict": "UNVERIFIED_BLOCKED",
            "status_code": 0,
            "redirects": redirects,
            "error": str(exc),
            "chain": chain,
        }

    return {
        "url": url,
        "final_url": current_url,
        "verdict": "UNVERIFIED_BLOCKED",
        "status_code": 0,
        "redirects": redirects,
        "error": f"redirect limit exceeded (max {MAX_REDIRECTS})",
        "chain": chain,
    }


def extract_urls_from_text(text: str) -> list[str]:
    """Extract unique HTTP(S) URLs from text, stripping trailing punctuation."""
    seen: set[str] = set()
    urls: list[str] = []
    for m in _URL_EXTRACT_RE.finditer(text):
        raw = m.group(0).rstrip(".,;:!?'\"")
        if raw and raw not in seen:
            seen.add(raw)
            urls.append(raw)
    return urls


def probe_urls(
    urls: list[str],
    *,
    timeout: float = DEFAULT_TIMEOUT,
    workers: int = DEFAULT_WORKERS,
    fail_on_dead: bool = False,
    resolver: Callable[..., Any] = socket.getaddrinfo,
    connection_factory: Callable[..., Any] | None = None,
) -> AuditReport:
    """Concurrently probe a list of URLs and return an AuditReport."""
    results: list[dict[str, Any]] = []
    if urls:
        max_w = max(1, min(int(workers), len(urls)))
        with concurrent.futures.ThreadPoolExecutor(max_workers=max_w) as pool:
            futs = [
                pool.submit(
                    probe_url,
                    u,
                    timeout=timeout,
                    resolver=resolver,
                    connection_factory=connection_factory,
                )
                for u in urls
            ]
            for fut in futs:
                results.append(fut.result())

    findings: list[Finding] = []
    dead_count = 0
    blocked_count = 0
    ssrf_count = 0
    ok_count = 0

    for res in results:
        verdict = res["verdict"]
        if verdict == "HARD_EVIDENCE":
            ok_count += 1
        elif verdict == "DEAD_LINK":
            dead_count += 1
            findings.append(
                Finding(
                    rule_id="HF-URL-DEAD",
                    severity=Severity.ERROR if fail_on_dead else Severity.WARNING,
                    message=f"DEAD_LINK ({res.get('status_code', 0)}): {res['url']}",
                    context=str(res.get("error", "")),
                )
            )
        elif verdict == "BLOCKED_SSRF":
            ssrf_count += 1
            findings.append(
                Finding(
                    rule_id="HF-URL-SSRF",
                    severity=Severity.ERROR,
                    message=f"SSRF blocked: {res['url']} ({res.get('error', '')})",
                )
            )
        else:
            blocked_count += 1
            findings.append(
                Finding(
                    rule_id="HF-URL-BLOCKED",
                    severity=Severity.WARNING,
                    message=f"UNVERIFIED_BLOCKED ({res.get('status_code', 0)}): {res['url']}",
                    context=str(res.get("error", "")),
                )
            )

    ok = ssrf_count == 0 and not (fail_on_dead and dead_count > 0)
    return AuditReport(
        tool="probe-urls",
        ok=ok,
        findings=findings,
        metrics={
            "total": len(results),
            "hard_evidence": ok_count,
            "dead_link": dead_count,
            "unverified_blocked": blocked_count,
            "blocked_ssrf": ssrf_count,
            "results": results,
        },
    )


def add_parser(subparsers: argparse._SubParsersAction[argparse.ArgumentParser]) -> None:
    parser = subparsers.add_parser(
        "probe-urls",
        help="Verify HTTP/HTTPS URLs from a file using strict SSRF-safe pinned connections.",
    )
    parser.add_argument("file", help="Path to Markdown or text file containing URLs.")
    parser.add_argument("--json-out", default="", help="Write full probe report JSON to path.")
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT,
        help=f"Per-request socket timeout in seconds (default: {DEFAULT_TIMEOUT}).",
    )
    parser.add_argument(
        "--workers",
        type=int,
        default=DEFAULT_WORKERS,
        help=f"Maximum concurrent worker threads (default: {DEFAULT_WORKERS}).",
    )
    parser.add_argument(
        "--fail-on-dead",
        action="store_true",
        help="Exit non-zero if any DEAD_LINK is detected.",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        default=argparse.SUPPRESS,
        help="Emit machine-readable JSON output.",
    )


def run(args: argparse.Namespace) -> int:
    emit_json = bool(getattr(args, "json", False))
    target = Path(args.file)
    if not target.is_file():
        sys.stderr.write(f"hyperfocused probe-urls: file not found: {target}\n")
        return int(ExitCode.USAGE)

    text = target.read_text(encoding="utf-8")
    urls = extract_urls_from_text(text)
    report = probe_urls(
        urls,
        timeout=args.timeout,
        workers=args.workers,
        fail_on_dead=args.fail_on_dead,
    )

    payload = report.to_dict()
    if args.json_out:
        out_path = Path(args.json_out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    if emit_json:
        print(json.dumps(payload, indent=2))
    elif not getattr(args, "quiet", False):
        m = report.metrics
        print(
            f"probe-urls: {m['total']} URL(s) — "
            f"{m['hard_evidence']} HARD_EVIDENCE, "
            f"{m['dead_link']} DEAD_LINK, "
            f"{m['unverified_blocked']} UNVERIFIED_BLOCKED, "
            f"{m['blocked_ssrf']} BLOCKED_SSRF"
        )
        for f in report.findings:
            print(f"[{f.severity.value.upper()}] {f.rule_id}: {f.message}")

    return int(ExitCode.OK if report.ok else ExitCode.FAIL)
