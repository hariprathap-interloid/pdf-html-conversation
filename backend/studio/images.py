"""Server-side image fetching for data-image (see docs/template-spec.md §3 and §5).

The print engine never fetches URLs. This module does, with guards:
  * http(s) or data:image/* only
  * every redirect hop is re-checked: the host must resolve only to public addresses
    (loopback, private, link-local, multicast, reserved are refused), and match the
    optional domain allow-list
  * timeout and byte cap while streaming
  * the bytes must decode as a raster image (Pillow), with a pixel cap (decompression bombs)
  * downscaled to a max edge and re-encoded (JPEG, or PNG when there is transparency),
    so 50 large photos cannot make a 200 MB PDF
  * results cached in memory and optionally on disk

Residual risk, documented: DNS could change between our check and httpx's connect
(rebinding). The allow-list closes that for production use.
"""
from __future__ import annotations

import base64
import binascii
import hashlib
import io
import ipaddress
import json
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import httpx
from PIL import Image, UnidentifiedImageError

USER_AGENT = "html-template-studio/1.0 (image fetcher)"


@dataclass
class ImageConfig:
    timeout_s: float = 8.0
    max_bytes: int = 15_000_000
    max_pixels: int = 60_000_000
    max_redirects: int = 4
    max_edge_px: int = 1600          # default downscale target (longest edge)
    jpeg_quality: int = 85
    allow_domains: tuple[str, ...] = ()   # empty = any public host
    block_private: bool = True
    cache_dir: Path | None = None
    cache_ttl_s: float = 24 * 3600


@dataclass
class ImageResult:
    data_uri: str | None
    error: str | None = None
    width: int = 0
    height: int = 0
    cached: bool = False


class ImageFetchError(Exception):
    pass


def _host_allowed(host: str, allow: tuple[str, ...]) -> bool:
    if not allow:
        return True
    h = host.lower().rstrip(".")
    return any(h == d or h.endswith("." + d) for d in (a.lower().lstrip(".") for a in allow))


def _check_public(host: str, port: int) -> None:
    try:
        infos = socket.getaddrinfo(host, port, type=socket.SOCK_STREAM)
    except socket.gaierror as e:
        raise ImageFetchError(f"cannot resolve host {host!r} ({e.strerror or e})") from None
    for info in infos:
        ip = ipaddress.ip_address(info[4][0].split("%")[0])
        if getattr(ip, "ipv4_mapped", None):
            ip = ip.ipv4_mapped
        if not ip.is_global or ip.is_multicast or ip.is_reserved or ip.is_loopback or ip.is_link_local:
            raise ImageFetchError(f"host {host!r} resolves to a non-public address ({ip})")


class ImageFetcher:
    def __init__(self, config: ImageConfig | None = None):
        self.cfg = config or ImageConfig()
        Image.MAX_IMAGE_PIXELS = self.cfg.max_pixels
        self._mem: dict[str, ImageResult] = {}
        self._client = httpx.Client(timeout=self.cfg.timeout_s, follow_redirects=False,
                                    headers={"User-Agent": USER_AGENT, "Accept": "image/*"})
        if self.cfg.cache_dir:
            self.cfg.cache_dir.mkdir(parents=True, exist_ok=True)

    def close(self) -> None:
        self._client.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ------------------------------------------------------------------ public
    def get(self, url: str, max_edge_px: int | None = None) -> ImageResult:
        edge = max_edge_px or self.cfg.max_edge_px
        if not isinstance(url, str) or not url.strip():
            return ImageResult(None, "empty image URL")
        url = url.strip()
        key = hashlib.sha256(f"{edge}|{url}".encode()).hexdigest()
        if key in self._mem:
            r = self._mem[key]
            return ImageResult(r.data_uri, r.error, r.width, r.height, cached=True)
        disk = self._disk_get(key)
        if disk:
            self._mem[key] = disk
            return disk
        try:
            raw = self._load(url)
            result = self._process(raw, edge)
        except ImageFetchError as e:
            result = ImageResult(None, str(e))
        self._mem[key] = result
        if result.data_uri:
            self._disk_put(key, result)
        return result

    # ------------------------------------------------------------------ loading
    def _load(self, url: str) -> bytes:
        scheme = urlsplit(url).scheme.lower()
        if scheme == "data":
            return self._load_data_uri(url)
        if scheme not in ("http", "https"):
            raise ImageFetchError(f"unsupported URL scheme {scheme or '(none)'!r}; only http(s) and data:image")
        current = url
        for _hop in range(self.cfg.max_redirects + 1):
            parts = urlsplit(current)
            if parts.scheme.lower() not in ("http", "https") or not parts.hostname:
                raise ImageFetchError(f"bad URL {current[:120]!r}")
            host = parts.hostname
            if not _host_allowed(host, self.cfg.allow_domains):
                raise ImageFetchError(f"host {host!r} is not in the image allow-list")
            if self.cfg.block_private:
                _check_public(host, parts.port or (443 if parts.scheme.lower() == "https" else 80))
            try:
                with self._client.stream("GET", current) as r:
                    if r.is_redirect:
                        loc = r.headers.get("location")
                        if not loc:
                            raise ImageFetchError(f"redirect without Location from {host}")
                        current = urljoin(current, loc)
                        continue
                    if r.status_code != 200:
                        raise ImageFetchError(f"HTTP {r.status_code} from {host}")
                    declared = r.headers.get("content-length")
                    if declared and declared.isdigit() and int(declared) > self.cfg.max_bytes:
                        raise ImageFetchError(f"image larger than {self.cfg.max_bytes:,} bytes")
                    buf = bytearray()
                    for chunk in r.iter_bytes():
                        buf += chunk
                        if len(buf) > self.cfg.max_bytes:
                            raise ImageFetchError(f"image larger than {self.cfg.max_bytes:,} bytes")
                    return bytes(buf)
            except httpx.TimeoutException:
                raise ImageFetchError(f"timed out after {self.cfg.timeout_s:g}s ({host})") from None
            except httpx.HTTPError as e:
                raise ImageFetchError(f"{type(e).__name__} fetching {host}: {str(e)[:120]}") from None
        raise ImageFetchError(f"more than {self.cfg.max_redirects} redirects")

    def _load_data_uri(self, uri: str) -> bytes:
        head, sep, payload = uri.partition(",")
        if not sep:
            raise ImageFetchError("malformed data: URI")
        meta = head[5:].lower()
        if not meta.startswith("image/"):
            raise ImageFetchError("data: URI is not an image")
        if len(payload) > self.cfg.max_bytes * 4 // 3 + 8:
            raise ImageFetchError(f"image larger than {self.cfg.max_bytes:,} bytes")
        try:
            if meta.endswith(";base64"):
                return base64.b64decode(payload, validate=False)
            from urllib.parse import unquote_to_bytes
            return unquote_to_bytes(payload)
        except (binascii.Error, ValueError):
            raise ImageFetchError("data: URI is not valid base64") from None

    # ------------------------------------------------------------------ decoding
    def _process(self, raw: bytes, edge: int) -> ImageResult:
        if raw.lstrip()[:5].lower() in (b"<?xml", b"<svg ") or b"<svg" in raw[:512].lower():
            raise ImageFetchError("SVG images are not accepted for data-image (raster images only)")
        try:
            with Image.open(io.BytesIO(raw)) as im:
                im.load()
                im = im.convert("RGBA") if im.mode in ("P", "LA", "PA") else im
                if getattr(im, "n_frames", 1) > 1:
                    im.seek(0)
                has_alpha = im.mode == "RGBA" and im.getextrema()[3][0] < 255
                w, h = im.size
                if max(w, h) > edge:
                    im = im.copy()
                    im.thumbnail((edge, edge), Image.Resampling.LANCZOS)
                out = io.BytesIO()
                if has_alpha:
                    im.save(out, format="PNG", optimize=True)
                    mime = "image/png"
                else:
                    im.convert("RGB").save(out, format="JPEG", quality=self.cfg.jpeg_quality, optimize=True)
                    mime = "image/jpeg"
                fw, fh = im.size
        except Image.DecompressionBombError:
            raise ImageFetchError(f"image has more than {self.cfg.max_pixels:,} pixels") from None
        except (UnidentifiedImageError, OSError, SyntaxError, ValueError) as e:
            raise ImageFetchError(f"not a decodable image ({type(e).__name__})") from None
        return ImageResult(f"data:{mime};base64,{base64.b64encode(out.getvalue()).decode()}", None, fw, fh)

    # ------------------------------------------------------------------ disk cache
    def _disk_get(self, key: str) -> ImageResult | None:
        d = self.cfg.cache_dir
        if not d:
            return None
        meta = d / f"{key}.json"
        try:
            if time.time() - meta.stat().st_mtime > self.cfg.cache_ttl_s:
                return None
            m = json.loads(meta.read_text(encoding="utf-8"))
            data = (d / f"{key}.bin").read_bytes()
        except (OSError, ValueError):
            return None
        return ImageResult(f"data:{m['mime']};base64,{base64.b64encode(data).decode()}", None,
                           m["w"], m["h"], cached=True)

    def _disk_put(self, key: str, r: ImageResult) -> None:
        d = self.cfg.cache_dir
        if not d or not r.data_uri:
            return
        head, _, b64 = r.data_uri.partition(",")
        try:
            (d / f"{key}.bin").write_bytes(base64.b64decode(b64))
            (d / f"{key}.json").write_text(json.dumps({"mime": head[5:].split(";")[0], "w": r.width, "h": r.height}),
                                           encoding="utf-8")
        except OSError:
            pass
