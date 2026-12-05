"""Verify public HTTPS, proxy redirect, static files, and application health."""

from __future__ import annotations

import argparse
import json
import re
import sys
from urllib.parse import urljoin, urlsplit
from urllib.error import HTTPError
from urllib.request import urlopen


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--http-url", required=True, help="Public HTTP base URL, such as http://workforce.example.com")
    parser.add_argument(
        "--https-url", required=True, help="Public HTTPS base URL, such as https://workforce.example.com"
    )
    args = parser.parse_args()
    if not args.http_url.startswith("http://") or not args.https_url.startswith("https://"):
        parser.error("supply an http:// URL and an https:// URL")

    try:
        try:
            with urlopen(args.http_url.rstrip("/") + "/", timeout=10) as response:
                redirect = response.geturl()
        except HTTPError as response:
            redirect = response.geturl()
        redirect_parts = urlsplit(redirect)
        secure_parts = urlsplit(args.https_url)
        if redirect_parts.scheme != "https" or redirect_parts.netloc != secure_parts.netloc:
            raise RuntimeError("HTTP did not redirect to the configured HTTPS origin")

        with urlopen(args.https_url.rstrip("/") + "/", timeout=10) as response:
            html = response.read().decode("utf-8", errors="replace")
            headers = response.headers
            if response.status != 200:
                raise RuntimeError(f"HTTPS page returned HTTP {response.status}")
            if "Secure" not in headers.get("Set-Cookie", ""):
                raise RuntimeError("HTTPS response did not set a Secure cookie")
            if "nosniff" not in headers.get("X-Content-Type-Options", "").lower():
                raise RuntimeError("X-Content-Type-Options: nosniff is missing")
            if "DENY" not in headers.get("X-Frame-Options", "").upper():
                raise RuntimeError("X-Frame-Options: DENY is missing")
            if "Strict-Transport-Security" not in headers:
                raise RuntimeError("HSTS header is missing")
        css_path = re.search(r'href="([^"]*webapp/app\.css[^"]*)"', html)
        if not css_path:
            raise RuntimeError("The HTTPS page did not reference application static files")
        with urlopen(urljoin(args.https_url.rstrip("/") + "/", css_path.group(1)), timeout=10) as response:
            if response.status != 200 or "text/css" not in response.headers.get("Content-Type", ""):
                raise RuntimeError("The reverse proxy did not serve the application stylesheet")

        with urlopen(args.https_url.rstrip("/") + "/api/health", timeout=10) as response:
            if response.status != 200 or json.loads(response.read()).get("status") != "ok":
                raise RuntimeError("HTTPS health endpoint did not return the expected ready response")
        print("HTTPS redirect, secure cookie, security headers, app static references, and health check passed.")
        return 0
    except Exception as exc:
        print(f"Deployment verification failed: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
