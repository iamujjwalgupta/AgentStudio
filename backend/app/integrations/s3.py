"""S3 and S3-compatible storage with AWS Signature Version 4, signed by hand as the
Next.js app does (src/lib/aws-s3.ts), so no SDK is needed."""

import hashlib
import hmac
import re
from datetime import UTC, datetime
from typing import Any
from urllib.parse import quote, urlsplit

import httpx


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _hmac(key: bytes, data: str) -> bytes:
    return hmac.new(key, data.encode("utf-8"), hashlib.sha256).digest()


def _component(s: str) -> str:
    """encodeURIComponent."""
    return quote(s, safe="-_.!~*'()")


def _uri(s: str) -> str:
    """encodeURI."""
    return quote(s, safe="-_.!~*'();/?:@&=+$,#")


def endpoint_of(config: dict[str, Any]) -> tuple[str, str]:
    """The host to sign for, and the URL prefix requests go to."""
    region = str(config.get("region") or "").strip() or "us-east-1"
    bucket = str(config.get("bucket") or "").strip()
    custom = str(config.get("endpoint") or "").strip()
    if custom:
        raw = custom[:-1] if custom.endswith("/") else custom  # one slash, as .replace(/\/$/, "")
        parsed = urlsplit(raw if raw.startswith("http") else f"https://{raw}")
        # URL.host: the name and a port that is not the scheme's own.
        default = {"https": 443, "http": 80}.get(parsed.scheme)
        port = parsed.port if parsed.port and parsed.port != default else None
        host = f"{parsed.hostname or ''}{f':{port}' if port else ''}"
        prefix = "" if parsed.path in ("", "/") else parsed.path
        return host, f"{parsed.scheme}://{host}{prefix}/{bucket}"
    host = f"{bucket}.s3.amazonaws.com" if region == "us-east-1" else f"{bucket}.s3.{region}.amazonaws.com"
    return host, f"https://{host}"


def sign_request(
    *,
    method: str,
    path: str,
    config: dict[str, Any],
    secret_access_key: str,
    query: dict[str, str] | None = None,
    payload: bytes = b"",
    content_type: str | None = None,
    now: datetime | None = None,
) -> tuple[str, dict[str, str]]:
    """The URL and the signed headers for one request."""
    region = str(config.get("region") or "").strip() or "us-east-1"
    access_key_id = str(config.get("accessKeyId") or "").strip()
    host, prefix = endpoint_of(config)
    clean = path if path.startswith("/") else f"/{path}"
    t = (now or datetime.now(UTC)).astimezone(UTC)
    date_stamp, amz_date = t.strftime("%Y%m%d"), t.strftime("%Y%m%dT%H%M%SZ")
    payload_hash = _sha256(payload)
    q = query or {}
    canonical_query = "&".join(f"{_component(k)}={_component(q[k])}" for k in sorted(q))
    signed: dict[str, str] = {"host": host, "x-amz-content-sha256": payload_hash, "x-amz-date": amz_date}
    if content_type:
        signed["content-type"] = content_type
    keys = sorted(signed)
    canonical_headers = "".join(f"{k.lower()}:{signed[k].strip()}\n" for k in keys)
    signed_headers = ";".join(k.lower() for k in keys)
    canonical_request = "\n".join(
        [method, _uri(clean), canonical_query, canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{date_stamp}/{region}/s3/aws4_request"
    string_to_sign = "\n".join(["AWS4-HMAC-SHA256", amz_date, scope, _sha256(canonical_request.encode("utf-8"))])
    k = _hmac(f"AWS4{secret_access_key}".encode(), date_stamp)
    for part in (region, "s3", "aws4_request"):
        k = _hmac(k, part)
    signature = hmac.new(k, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()
    auth = f"AWS4-HMAC-SHA256 Credential={access_key_id}/{scope}, SignedHeaders={signed_headers}, Signature={signature}"
    url = f"{prefix}{clean}{'?' + canonical_query if canonical_query else ''}"
    return url, {**signed, "authorization": auth}


async def test_s3(http: httpx.AsyncClient, config: dict[str, Any], secret: str) -> dict[str, Any]:
    """A signed list of at most one key: proves the credentials and the bucket."""
    try:
        url, headers = sign_request(
            method="GET", path="/", query={"max-keys": "1"}, config=config, secret_access_key=secret
        )
        # host is set by the client from the URL; sending it twice upsets some servers.
        headers = {k: v for k, v in headers.items() if k != "host"}
        res = await http.get(url, headers=headers, timeout=10)
        if res.is_success:
            region = config.get("region") or "us-east-1"
            return {"ok": True, "detail": f'Bucket "{config.get("bucket")}" accessible ({region})'}
        m = re.search(r"<Message>(.*?)</Message>", res.text, re.I)
        return {"ok": False, "detail": f"S3 error: {m.group(1) if m else f'HTTP {res.status_code}'}"}
    except Exception as e:  # noqa: BLE001 - reported to the person testing, as in Next.js
        return {"ok": False, "detail": str(e) or type(e).__name__}
