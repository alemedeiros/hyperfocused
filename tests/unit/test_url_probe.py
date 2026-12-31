"""Pure-stdlib unit tests for SSRF-safe qa.url_probe."""

from __future__ import annotations

import json
import socket
import unittest

from hyperfocused.qa import url_probe


class _FakeResponse:
    def __init__(self, status: int, headers: list[tuple[str, str]], body: bytes) -> None:
        self.status = status
        self._headers = headers
        self._body = body
        self._pos = 0

    def getheaders(self) -> list[tuple[str, str]]:
        return list(self._headers)

    def read(self, amt: int | None = None) -> bytes:
        if amt is None:
            data = self._body[self._pos :]
            self._pos = len(self._body)
            return data
        data = self._body[self._pos : self._pos + amt]
        self._pos += len(data)
        return data


class _FakeConnection:
    def __init__(
        self,
        response: _FakeResponse,
        record: list[dict],
        *,
        scheme: str,
        pinned_ip: str,
        orig_host: str,
        port: int,
        timeout: float,
    ) -> None:
        self._response = response
        self._entry: dict = {
            "scheme": scheme,
            "pinned_ip": pinned_ip,
            "orig_host": orig_host,
            "port": port,
            "timeout": timeout,
            "headers": {},
            "request": None,
        }
        record.append(self._entry)

    def putrequest(self, method: str, target: str, **kwargs) -> None:
        self._entry["request"] = (method, target, kwargs)

    def putheader(self, name: str, value: str) -> None:
        self._entry["headers"][name.lower()] = value

    def endheaders(self) -> None:
        pass

    def getresponse(self) -> _FakeResponse:
        return self._response

    def close(self) -> None:
        pass


def _make_resolver(mapping: dict[str, list[str]]):
    def _resolve(host: str, port: int, type: int = 0):
        ips = mapping.get(host, [])
        out = []
        for ip in ips:
            fam = socket.AF_INET6 if ":" in ip else socket.AF_INET
            out.append((fam, type, 0, "", (ip, port)))
        return out

    return _resolve


class TestUrlProbeSSRF(unittest.TestCase):
    def test_blocked_ip_ranges(self) -> None:
        blocked = [
            "127.0.0.1",
            "10.0.0.1",
            "172.16.0.1",
            "192.168.1.1",
            "169.254.169.254",
            "100.64.0.1",
            "100.127.255.254",
            "0.0.0.0",
            "::1",
            "fc00::1",
            "fd12:3456::1",
            "fe80::1",
            "::ffff:127.0.0.1",
            "::ffff:169.254.169.254",
            "::ffff:10.0.0.5",
            "fe80::1%eth0",
        ]
        for ip in blocked:
            with self.subTest(ip=ip):
                self.assertFalse(url_probe.is_public_ip(ip))

        self.assertTrue(url_probe.is_public_ip("93.184.216.34"))
        self.assertTrue(url_probe.is_public_ip("2606:2800:220:1:248:1893:25c8:1946"))

    def test_reject_non_http_schemes_creds_and_controls(self) -> None:
        bad_urls = [
            "file" + "://" + "/etc/passwd",
            "ftp://example.com/file",
            "data:text/html,hi",
            "https://user:pass@example.com/",
            "https://example.com/\r\nX-Injected: 1",
            "https://example.com\x00/foo",
            "https:///no-host",
            "",
        ]
        for bad in bad_urls:
            with self.subTest(url=bad):
                res = url_probe.probe_url(bad)
                self.assertEqual(res["verdict"], "BLOCKED_SSRF")

    def test_dual_dns_record_fails_closed(self) -> None:
        resolver = _make_resolver({"mixed.example": ["93.184.216.34", "10.0.0.2"]})
        res = url_probe.probe_url("https://mixed.example/", resolver=resolver)
        self.assertEqual(res["verdict"], "BLOCKED_SSRF")

    def test_redirect_to_private_ip_blocked(self) -> None:
        resolver = _make_resolver(
            {
                "public.example": ["93.184.216.34"],
                "internal.example": ["169.254.169.254"],
            }
        )
        calls: list[dict] = []

        def factory(scheme, pinned_ip, orig_host, port, timeout):
            resp = _FakeResponse(302, [("Location", "http://internal.example/latest/meta-data/")], b"")
            return _FakeConnection(
                resp, calls, scheme=scheme, pinned_ip=pinned_ip, orig_host=orig_host, port=port, timeout=timeout
            )

        res = url_probe.probe_url(
            "https://public.example/start",
            resolver=resolver,
            connection_factory=factory,
        )
        self.assertEqual(res["verdict"], "BLOCKED_SSRF")
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["pinned_ip"], "93.184.216.34")
        self.assertEqual(calls[0]["orig_host"], "public.example")

    def test_four_hop_redirect_abort(self) -> None:
        resolver = _make_resolver({"hop.example": ["93.184.216.34"]})
        calls: list[dict] = []

        def factory(scheme, pinned_ip, orig_host, port, timeout):
            idx = len(calls) + 1
            resp = _FakeResponse(302, [("Location", f"https://hop.example/step{idx}")], b"")
            return _FakeConnection(
                resp, calls, scheme=scheme, pinned_ip=pinned_ip, orig_host=orig_host, port=port, timeout=timeout
            )

        res = url_probe.probe_url(
            "https://hop.example/step0",
            resolver=resolver,
            connection_factory=factory,
        )
        self.assertEqual(res["verdict"], "UNVERIFIED_BLOCKED")
        self.assertIn("redirect limit", res["error"])
        self.assertEqual(len(calls), url_probe.MAX_REDIRECTS + 1)

    def test_512kib_body_cap_and_64kib_error_cap(self) -> None:
        resolver = _make_resolver({"big.example": ["93.184.216.34"]})
        oversized = b"A" * (url_probe.MAX_BODY_BYTES + 10_000)

        def ok_factory(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(200, [("Content-Type", "text/plain")], oversized),
                [],
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        res_ok = url_probe.probe_url("https://big.example/huge", resolver=resolver, connection_factory=ok_factory)
        self.assertEqual(res_ok["bytes_read"], url_probe.MAX_BODY_BYTES)
        self.assertTrue(res_ok["truncated"])

        def err_factory(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(404, [("Content-Type", "text/plain")], oversized),
                [],
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        res_err = url_probe.probe_url("https://big.example/miss", resolver=resolver, connection_factory=err_factory)
        self.assertEqual(res_err["verdict"], "DEAD_LINK")
        self.assertEqual(res_err["bytes_read"], url_probe.MAX_ERROR_BODY_BYTES)
        self.assertTrue(res_err["truncated"])

    def test_verdicts_ua_pinning_and_metadata(self) -> None:
        resolver = _make_resolver({"docs.example": ["93.184.216.34"]})
        jsonld = json.dumps({"@type": "Article", "headline": "Guide"}).encode("utf-8")
        html_body = (
            b'<html><head><title>Hello Docs</title>'
            b'<meta property="og:description" content="Summary">'
            b'<script type="application/ld+json">' + jsonld + b"</script>"
            b"</head><body>ok</body></html>"
        )
        calls: list[dict] = []

        def ok_factory(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(200, [("Content-Type", "text/html; charset=utf-8")], html_body),
                calls,
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        res_200 = url_probe.probe_url("https://docs.example/guide", resolver=resolver, connection_factory=ok_factory)
        self.assertEqual(res_200["verdict"], "HARD_EVIDENCE")
        self.assertEqual(res_200["metadata"]["title"], "Hello Docs")
        self.assertEqual(res_200["metadata"]["og_description"], "Summary")
        self.assertEqual(res_200["metadata"]["json_ld"][0]["headline"], "Guide")
        self.assertEqual(calls[0]["pinned_ip"], "93.184.216.34")
        self.assertEqual(calls[0]["headers"]["host"], "docs.example")
        self.assertEqual(calls[0]["headers"]["user-agent"], url_probe.USER_AGENT)
        self.assertIn("hyperfocused-url-probe", url_probe.USER_AGENT)

        # 403 -> UNVERIFIED_BLOCKED
        def f403(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(403, [("Content-Type", "text/html")], b"Forbidden"),
                [],
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        self.assertEqual(
            url_probe.probe_url("https://docs.example/p", resolver=resolver, connection_factory=f403)["verdict"],
            "UNVERIFIED_BLOCKED",
        )

        # 200 with Turnstile challenge marker -> UNVERIFIED_BLOCKED
        def fchallenge(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(200, [("Content-Type", "text/html")], b'<div class="cf-turnstile"></div>'),
                [],
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        self.assertEqual(
            url_probe.probe_url("https://docs.example/c", resolver=resolver, connection_factory=fchallenge)["verdict"],
            "UNVERIFIED_BLOCKED",
        )

        # 404 -> DEAD_LINK
        def f404(scheme, pinned_ip, orig_host, port, timeout):
            return _FakeConnection(
                _FakeResponse(404, [("Content-Type", "text/html")], b"Not Found"),
                [],
                scheme=scheme,
                pinned_ip=pinned_ip,
                orig_host=orig_host,
                port=port,
                timeout=timeout,
            )

        self.assertEqual(
            url_probe.probe_url("https://docs.example/gone", resolver=resolver, connection_factory=f404)["verdict"],
            "DEAD_LINK",
        )

    def test_jsonld_depth_cap(self) -> None:
        deep: dict = {"a": "end"}
        for _ in range(url_probe.MAX_JSONLD_DEPTH + 5):
            deep = {"nested": deep}
        self.assertFalse(url_probe._jsonld_within_depth(deep))
        shallow = {"@type": "WebPage", "name": "Ok"}
        self.assertTrue(url_probe._jsonld_within_depth(shallow))

    def test_pinned_https_closes_raw_sock_on_tls_error(self) -> None:
        from unittest import mock

        raw_sock = mock.Mock()
        conn = url_probe._PinnedHTTPSConnection("93.184.216.34", "docs.example", 443, 5.0)
        with (
            mock.patch("hyperfocused.qa.url_probe.socket.create_connection", return_value=raw_sock),
            mock.patch.object(conn._context, "wrap_socket", side_effect=OSError("tls failed")),
            self.assertRaises(OSError),
        ):
            conn.connect()
        raw_sock.close.assert_called_once()


if __name__ == "__main__":
    unittest.main()
