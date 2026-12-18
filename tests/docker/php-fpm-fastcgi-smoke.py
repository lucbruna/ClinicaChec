#!/usr/bin/env python3
"""Send one real FastCGI request to a running PHP-FPM service."""

import argparse
import socket
import struct
import sys


FCGI_VERSION_1 = 1
FCGI_BEGIN_REQUEST = 1
FCGI_END_REQUEST = 3
FCGI_PARAMS = 4
FCGI_STDIN = 5
FCGI_STDOUT = 6
FCGI_STDERR = 7
FCGI_RESPONDER = 1
REQUEST_ID = 1


def record(record_type, content=b""):
    if len(content) > 65535:
        raise ValueError("FastCGI record is too large")
    return struct.pack("!BBHHBB", FCGI_VERSION_1, record_type, REQUEST_ID,
                       len(content), 0, 0) + content


def encode_length(length):
    if length < 128:
        return bytes([length])
    return struct.pack("!I", length | 0x80000000)


def encode_params(params):
    encoded = bytearray()
    for name, value in params.items():
        name_bytes = name.encode()
        value_bytes = value.encode()
        encoded += encode_length(len(name_bytes))
        encoded += encode_length(len(value_bytes))
        encoded += name_bytes + value_bytes
    return bytes(encoded)


def recv_exact(sock, size):
    chunks = bytearray()
    while len(chunks) < size:
        chunk = sock.recv(size - len(chunks))
        if not chunk:
            raise RuntimeError("PHP-FPM closed the FastCGI connection early")
        chunks.extend(chunk)
    return bytes(chunks)


def request(host, port, script_filename, timeout, expected_marker):
    params = {
        "GATEWAY_INTERFACE": "CGI/1.1",
        "REQUEST_METHOD": "GET",
        "SCRIPT_FILENAME": script_filename,
        "SCRIPT_NAME": "/index.php",
        "REQUEST_URI": "/index.php",
        "QUERY_STRING": "",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "SERVER_SOFTWARE": "ClinicaChec-PHP-FPM-Smoke",
        "SERVER_NAME": "localhost",
        "SERVER_ADDR": "127.0.0.1",
        "SERVER_PORT": str(port),
        "REMOTE_ADDR": "127.0.0.1",
        "REMOTE_PORT": "40000",
        "DOCUMENT_ROOT": "/var/www/html",
        "CONTENT_LENGTH": "0",
        "CONTENT_TYPE": "",
    }

    begin_body = struct.pack("!HB5s", FCGI_RESPONDER, 0, b"\x00" * 5)
    payload = (
        record(FCGI_BEGIN_REQUEST, begin_body)
        + record(FCGI_PARAMS, encode_params(params))
        + record(FCGI_PARAMS)
        + record(FCGI_STDIN)
    )

    stdout = bytearray()
    stderr = bytearray()
    with socket.create_connection((host, port), timeout=timeout) as sock:
        sock.settimeout(timeout)
        sock.sendall(payload)
        while True:
            header = recv_exact(sock, 8)
            version, record_type, request_id, content_length, padding_length, _ = struct.unpack(
                "!BBHHBB", header
            )
            if version != FCGI_VERSION_1 or request_id != REQUEST_ID:
                raise RuntimeError("Invalid FastCGI response header")
            content = recv_exact(sock, content_length) if content_length else b""
            if padding_length:
                recv_exact(sock, padding_length)
            if record_type == FCGI_STDOUT:
                stdout.extend(content)
            elif record_type == FCGI_STDERR:
                stderr.extend(content)
            elif record_type == FCGI_END_REQUEST:
                if len(content) != 8:
                    raise RuntimeError("Invalid FastCGI END_REQUEST record")
                app_status, protocol_status, _reserved = struct.unpack("!IB3s", content)
                if protocol_status != 0 or app_status != 0:
                    raise RuntimeError(
                        f"FastCGI request failed (app={app_status}, protocol={protocol_status})"
                    )
                break

    response = stdout.decode("utf-8", errors="replace")
    if expected_marker not in response:
        detail = stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(
            "PHP-FPM responded, but the expected PHP output was missing. "
            + (f"FastCGI stderr: {detail}" if detail else "")
            + f" Response: {response[:1000]}"
        )
    return response


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=9000)
    parser.add_argument("--script-filename", default="/var/www/html/index.php")
    parser.add_argument("--timeout", type=float, default=10)
    parser.add_argument("--expected-marker", default="PHP-FPM-FASTCGI-OK")
    args = parser.parse_args()

    try:
        response = request(args.host, args.port, args.script_filename, args.timeout, args.expected_marker)
    except Exception as exc:
        print(f"ERROR: FastCGI smoke test failed: {exc}", file=sys.stderr)
        return 1

    print("FastCGI request completed successfully.")
    print(f"PHP response contained the expected marker: {args.expected_marker}")
    print(response.strip())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
