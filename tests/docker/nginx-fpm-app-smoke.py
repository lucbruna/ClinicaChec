#!/usr/bin/env python3
"""Run the ClinicaChec HTTP authentication smoke suite through Nginx and PHP-FPM."""
from __future__ import annotations

import getpass
import grp
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
from pathlib import Path


def wait_port(host: str, port: int, process: subprocess.Popen, label: str, log: Path) -> None:
    for _ in range(30):
        if process.poll() is not None:
            detail = log.read_text(errors="replace") if log.exists() else ""
            raise RuntimeError(f"{label} exited during startup.\n{detail[-5000:]}")
        try:
            with socket.create_connection((host, port), timeout=1):
                return
        except OSError:
            time.sleep(1)
    detail = log.read_text(errors="replace") if log.exists() else ""
    raise RuntimeError(f"{label} did not listen on {host}:{port}.\n{detail[-5000:]}")


def main() -> int:
    root = Path(__file__).resolve().parents[2]
    fpm = shutil.which("php-fpm8.6") or shutil.which("php-fpm")
    nginx = shutil.which("nginx")
    if not fpm:
        raise RuntimeError("PHP-FPM 8.6 binary was not installed by the PHP setup action.")
    if not nginx:
        raise RuntimeError("Nginx is not installed.")

    version = subprocess.check_output([fpm, "-v"], text=True, stderr=subprocess.STDOUT)
    if "PHP 8.6." not in version:
        raise RuntimeError(f"Expected PHP-FPM 8.6, got: {version.strip()}")

    user = getpass.getuser()
    group = grp.getgrgid(os.getgid()).gr_name
    with tempfile.TemporaryDirectory(prefix="clinicachec-fpm-") as tmp:
        work = Path(tmp)
        sessions = work / "sessions"
        sessions.mkdir(mode=0o700)
        fpm_log = work / "php-fpm.log"
        nginx_log = work / "nginx-error.log"
        nginx_access = work / "nginx-access.log"
        fpm_conf = work / "php-fpm.conf"
        nginx_conf = work / "nginx.conf"

        fpm_conf.write_text(f"""[global]
daemonize = no
error_log = {fpm_log}
log_level = notice

[www]
user = {user}
group = {group}
listen = 127.0.0.1:9000
listen.allowed_clients = 127.0.0.1
pm = ondemand
pm.max_children = 8
pm.process_idle_timeout = 10s
pm.max_requests = 500
clear_env = no
catch_workers_output = yes
chdir = {root}
php_admin_value[session.save_path] = {sessions}
php_admin_flag[log_errors] = on
php_admin_value[error_log] = {work / "php-error.log"}
""")

        nginx_conf.write_text(f"""worker_processes 1;
daemon off;
pid {work / "nginx.pid"};
error_log {nginx_log} notice;
events {{ worker_connections 128; }}
http {{
    access_log {nginx_access};
    client_body_temp_path {work / "client_body"};
    proxy_temp_path {work / "proxy"};
    fastcgi_temp_path {work / "fastcgi"};
    uwsgi_temp_path {work / "uwsgi"};
    scgi_temp_path {work / "scgi"};
    server {{
        listen 127.0.0.1:8081;
        server_name localhost;
        root {root};
        index index.php;
        client_max_body_size 32m;
        location / {{
            try_files $uri $uri/ /index.php?$query_string;
        }}
        location ~ \\.php$ {{
            try_files $uri =404;
            include /etc/nginx/fastcgi_params;
            fastcgi_param SCRIPT_FILENAME $document_root$fastcgi_script_name;
            fastcgi_param DOCUMENT_ROOT $document_root;
            fastcgi_pass 127.0.0.1:9000;
            fastcgi_read_timeout 120s;
        }}
    }}
}}
""")
        for directory in ("client_body", "proxy", "fastcgi", "uwsgi", "scgi"):
            (work / directory).mkdir()

        fpm_process = subprocess.Popen(
            [fpm, "-F", "-y", str(fpm_conf)],
            cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
        )
        nginx_process = None
        try:
            wait_port("127.0.0.1", 9000, fpm_process, "PHP-FPM", fpm_log)
            nginx_process = subprocess.Popen(
                [nginx, "-c", str(nginx_conf), "-p", str(work) + "/"],
                cwd=root, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
            )
            wait_port("127.0.0.1", 8081, nginx_process, "Nginx", nginx_log)

            smoke = subprocess.run(
                [sys.executable, str(root / "tests/docker/http-app-smoke.py"),
                 "--host", "127.0.0.1", "--port", "8081", "--external-server"],
                cwd=root, text=True, check=False,
            )
            if smoke.returncode:
                raise RuntimeError("ClinicaChec authentication smoke tests failed through Nginx/PHP-FPM.")
            print("Nginx -> PHP-FPM 8.6 application authentication smoke test: OK")
            return 0
        finally:
            if nginx_process is not None:
                nginx_process.terminate()
                try:
                    nginx_process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    nginx_process.kill()
                    nginx_process.wait(timeout=5)
            fpm_process.terminate()
            try:
                fpm_process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                fpm_process.kill()
                fpm_process.wait(timeout=5)


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:
        print(f"ERROR: Nginx/PHP-FPM application smoke test failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
