#!/usr/bin/env python3
"""HTTP smoke test for the installed ClinicaChec login page and PHP session."""
from __future__ import annotations

import argparse
import http.cookiejar
import subprocess
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path


def fail(message: str, server: subprocess.Popen[str] | None = None) -> None:
    print(f"ERROR: {message}", file=sys.stderr)
    if server is not None and server.poll() is not None:
        output = server.stdout.read() if server.stdout else ""
        if output:
            print("--- PHP server output ---", file=sys.stderr)
            print(output, file=sys.stderr)
    raise SystemExit(1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    args = parser.parse_args()

    root = Path(__file__).resolve().parents[2]
    base_url = f"http://{args.host}:{args.port}/"
    server = subprocess.Popen(
        ["php", "-S", f"{args.host}:{args.port}", "-t", str(root)],
        cwd=root,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
    )

    try:
        opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

        # Wait until PHP's HTTP server accepts connections.
        for _ in range(30):
            if server.poll() is not None:
                fail("PHP built-in HTTP server exited during startup.", server)
            try:
                with opener.open(base_url, timeout=3) as response:
                    first_response = response
                    first_body = response.read().decode("utf-8", errors="replace")
                    first_url = response.geturl()
                    first_status = response.status
                break
            except urllib.error.URLError:
                time.sleep(1)
        else:
            fail("PHP built-in HTTP server did not become ready.", server)

        parsed = urllib.parse.urlparse(first_url)
        if first_status != 200:
            fail(f"Root request returned HTTP {first_status}.", server)
        if parsed.path.rstrip("/") != "/interface/login/login.php":
            fail(f"Root did not reach the login page; final URL was {first_url}.", server)
        if "<form" not in first_body.lower():
            fail("Login page returned HTTP 200 but no HTML form was found.", server)

        cookie_jar = opener.handlers[0].cookiejar
        cookies_after_first = {
            cookie.name: cookie.value for cookie in cookie_jar
        }
        if not cookies_after_first:
            fail("Login page did not establish an HTTP session cookie.", server)

        login_url = base_url + "interface/login/login.php?site=default"
        with opener.open(login_url, timeout=15) as response:
            second_body = response.read().decode("utf-8", errors="replace")
            second_status = response.status

        cookies_after_second = {
            cookie.name: cookie.value for cookie in cookie_jar
        }
        if second_status != 200 or "<form" not in second_body.lower():
            fail(f"Second login-page request returned HTTP {second_status} without a form.", server)
        if not any(
            cookies_after_second.get(name) == value
            for name, value in cookies_after_first.items()
        ):
            fail("The session cookie was not preserved across consecutive HTTP requests.", server)

        print(f"HTTP root redirect: OK ({first_url})")
        print("Login page response: HTTP 200 with HTML form")
        print(f"Session cookie: OK ({len(cookies_after_first)} cookie(s) retained)")
        print("Consecutive login-page request: OK")
        return 0
    finally:
        server.terminate()
        try:
            server.wait(timeout=5)
        except subprocess.TimeoutExpired:
            server.kill()
            server.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
