#!/usr/bin/env python3
"""End-to-end HTTP smoke tests for ClinicaChec login, CSRF, session, and logout."""
from __future__ import annotations

import argparse
import http.cookiejar
import os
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


def request(opener, url: str, data: dict[str, str] | None = None):
    encoded = urllib.parse.urlencode(data).encode() if data is not None else None
    req = urllib.request.Request(url, data=encoded)
    try:
        with opener.open(req, timeout=20) as response:
            return response.status, response.geturl(), response.read().decode("utf-8", errors="replace")
    except urllib.error.HTTPError as response:
        return response.code, response.geturl(), response.read().decode("utf-8", errors="replace")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--external-server", action="store_true", help="Use an already running HTTP server instead of starting php -S")
    args = parser.parse_args()

    username = os.environ.get("CLINICACHEC_TEST_USERNAME")
    password = os.environ.get("CLINICACHEC_TEST_PASSWORD")
    if not username or not password:
        fail("CLINICACHEC_TEST_USERNAME and CLINICACHEC_TEST_PASSWORD must be set.")

    root = Path(__file__).resolve().parents[2]
    base_url = f"http://{args.host}:{args.port}/"
    login_url = base_url + "interface/login/login.php?site=default"
    server = None
    if not args.external_server:
        server = subprocess.Popen(
            ["php", "-S", f"{args.host}:{args.port}", "-t", str(root)],
            cwd=root,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
        )

    try:
        # Start with a clean browser session and verify the public login page.
        valid_cookies = http.cookiejar.CookieJar()
        valid_browser = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(valid_cookies)
        )
        for _ in range(30):
            if server is not None and server.poll() is not None:
                fail("PHP built-in HTTP server exited during startup.", server)
            try:
                status, final_url, body = request(valid_browser, base_url)
                if status in (200, 301, 302, 303, 307, 308):
                    break
            except urllib.error.URLError:
                pass
            time.sleep(1)
        else:
            fail("PHP built-in HTTP server did not become ready.", server)

        parsed = urllib.parse.urlparse(final_url)
        if status != 200:
            fail(f"Root request returned HTTP {status}.", server)
        if parsed.path.rstrip("/") != "/interface/login/login.php":
            fail(f"Root did not reach the login page; final URL was {final_url}.", server)
        if 'id="login_form"' not in body or 'name="authUser"' not in body or 'name="clearPass"' not in body:
            fail("Login page did not render the expected username/password form.", server)
        if not list(valid_cookies):
            fail("Login page did not establish an HTTP session cookie.", server)

        # Authenticate with the disposable administrator created by the CI installer.
        login_data = {
            "new_login_session_management": "1",
            "languageChoice": "1",
            "authUser": username,
            "clearPass": password,
        }
        status, authenticated_url, authenticated_body = request(
            valid_browser,
            base_url + "interface/main/main_screen.php?auth=login&site=default",
            login_data,
        )
        authenticated = urllib.parse.urlparse(authenticated_url)
        authenticated_query = urllib.parse.parse_qs(authenticated.query)
        if status != 200 or authenticated.path.rstrip("/") != "/interface/main/tabs/main.php":
            fail(
                "Valid credentials did not reach the authenticated main application "
                f"(HTTP {status}, final URL {authenticated_url}).",
                server,
            )
        if not authenticated_query.get("token_main"):
            fail("Authenticated main page URL did not contain its session-bound token.", server)
        if "login_screen.php?error=1" in authenticated_body:
            fail("Valid credentials were redirected back to the login screen.", server)

        # An authenticated session must reject a state-changing POST without a CSRF token.
        csrf_status, _, csrf_body = request(
            valid_browser,
            base_url + "interface/main/main_screen.php?site=default",
            {},
        )
        if csrf_status != 403 or "Authentication Error" not in csrf_body:
            fail(
                "A POST without a CSRF token was not rejected with HTTP 403 "
                f"(received HTTP {csrf_status}).",
                server,
            )

        # Logout must invalidate the authenticated session and direct the browser to login.
        logout_status, _, logout_body = request(
            valid_browser,
            base_url + "interface/main/main_screen.php?auth=logout&site=default",
        )
        if logout_status != 200 or "login_screen.php?error=1&site=default" not in logout_body:
            fail("Logout did not return the expected redirect-to-login script.", server)

        # Use an independent browser session to prove invalid credentials are rejected.
        invalid_cookies = http.cookiejar.CookieJar()
        invalid_browser = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(invalid_cookies)
        )
        status, _, _ = request(invalid_browser, login_url)
        if status != 200:
            fail(f"Fresh login page returned HTTP {status}.", server)
        invalid_data = dict(login_data)
        invalid_data["clearPass"] = "definitely-not-the-ci-password"
        status, _, invalid_response = request(
            invalid_browser,
            base_url + "interface/main/main_screen.php?auth=login&site=default",
            invalid_data,
        )
        if status != 200 or "login_screen.php?error=1" not in invalid_response:
            excerpt = " ".join(invalid_response.split())[:500]
            fail(
                "Invalid credentials did not trigger the expected login failure flow "
                f"(HTTP {status}; response excerpt: {excerpt!r}).",
                server,
            )
        status, _, failure_page = request(invalid_browser, login_url)
        if status != 200 or "Invalid username or password" not in failure_page:
            fail("The login page did not display the invalid-credentials message.", server)

        print(f"Login page and session cookie: OK ({len(list(valid_cookies))} cookie(s))")
        print("Valid credentials: OK (authenticated main application reached)")
        print("CSRF protection: OK (POST without token rejected with HTTP 403)")
        print("Logout: OK (session closed and login redirect returned)")
        print("Invalid credentials: OK (authentication rejected and error displayed)")
        return 0
    finally:
        if server is not None:
            server.terminate()
            try:
                server.wait(timeout=5)
            except subprocess.TimeoutExpired:
                server.kill()
                server.wait(timeout=5)


if __name__ == "__main__":
    raise SystemExit(main())
