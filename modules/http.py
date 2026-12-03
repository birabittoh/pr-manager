"""HTTP client for PressReader.

PressReader's Cloudflare blocks clients by TLS fingerprint: python-requests gets a 403
"Attention Required!" page on IssueInfo/GetPageKeys and on the image CDN, whatever the token
or headers. curl_cffi impersonates a real browser's TLS/HTTP2 handshake and gets through.
Don't set a custom User-Agent on these calls: it would contradict the impersonated browser.
"""
from curl_cffi import requests as _cffi

IMPERSONATE = "chrome"

Response = _cffi.Response


def get(url: str, **kwargs) -> Response:
    return _cffi.get(url, impersonate=IMPERSONATE, **kwargs)


def post(url: str, **kwargs) -> Response:
    return _cffi.post(url, impersonate=IMPERSONATE, **kwargs)
