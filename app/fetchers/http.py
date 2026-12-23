"""Shared HTTP helper: browser-like User-Agent, 25 s timeout, 2 retries.

Errors are re-raised as FetchError with the method, URL and underlying reason, so callers
(and the per-source summary) always know what failed and why.
"""
import gzip
import json
import time
import urllib.error
import urllib.request
import zlib

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/130.0 Safari/537.36")
TIMEOUT = 25
RETRIES = 2


class FetchError(RuntimeError):
    """A request failed after all retries. The message carries the URL and the reason."""


def _decode_body(raw: bytes, encoding: str) -> bytes:
    encoding = (encoding or "").lower()
    if "gzip" in encoding:
        return gzip.decompress(raw)
    if "deflate" in encoding:
        try:
            return zlib.decompress(raw)
        except zlib.error:
            return zlib.decompress(raw, -zlib.MAX_WBITS)
    return raw


def request(url: str, method: str = "GET", json_body=None, headers=None, as_text: bool = False,
            timeout: float = TIMEOUT, retries: int = RETRIES):
    """Return parsed JSON (default) or text (as_text=True). Raises FetchError with context."""
    hdrs = {
        "User-Agent": UA,
        "Accept-Language": "en-US,en;q=0.9",
        "Accept": "text/html,application/json,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Encoding": "gzip, deflate",
    }
    data = None
    if json_body is not None:
        data = json.dumps(json_body).encode("utf-8")  # no BOM
        hdrs["Content-Type"] = "application/json"
        hdrs["Accept"] = "application/json"
    hdrs.update(headers or {})
    last = None
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, data=data, headers=hdrs, method=method)
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = _decode_body(resp.read(), resp.headers.get("Content-Encoding", ""))
                charset = resp.headers.get_content_charset() or "utf-8"
            text = raw.decode(charset, errors="replace")
            if as_text:
                return text
            try:
                return json.loads(text)
            except ValueError as e:
                raise FetchError(f"{method} {url}: invalid JSON ({e}); body starts {text[:80]!r}") from e
        except FetchError:
            raise
        except urllib.error.HTTPError as e:
            last = f"HTTP {e.code} {e.reason}"
            if e.code in (400, 401, 403, 404, 405, 410):  # not worth retrying
                break
        except Exception as e:  # URLError, timeouts, connection resets, decode errors
            last = f"{type(e).__name__}: {e}"
        if attempt < retries:
            time.sleep(1.5 * (attempt + 1))
    raise FetchError(f"{method} {url}: {last}")


def get_json(url: str, **kw):
    return request(url, **kw)


def get_text(url: str, **kw):
    return request(url, as_text=True, **kw)


def post_json(url: str, body, **kw):
    return request(url, method="POST", json_body=body, **kw)
