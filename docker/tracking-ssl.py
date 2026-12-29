"""Run from the Sendra compose directory under a single host timer."""
import re
import subprocess
import time
from pathlib import Path

NGINX = "nginx-app-1"
DATA = Path("/root/nginx/data")
CONFIG = DATA / "nginx/custom"
CERTS = Path("/root/nginx/letsencrypt/sendra")
WEBROOT = "/data/letsencrypt-acme-challenge"
LABEL = r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?"
DOMAIN = re.compile(rf"(?:{LABEL}\.)+[a-z]{{2,63}}")


def nginx(*args):
    user = ["--user", "npm"] if args[0] == "nginx" else []
    subprocess.run(["docker", "exec", *user, NGINX, *args], check=True, timeout=150)


def allow_certificate_read(domain):
    # Certbot runs as root, but the proxy master reloads as npm.
    base = "/etc/letsencrypt/sendra"
    for folder in ("live", "archive"):
        path = f"{base}/{folder}"
        nginx("chgrp", "npm", path, f"{path}/{domain}")
        nginx("chmod", "g+x", path, f"{path}/{domain}")
    files = [f"{base}/live/{domain}/{name}.pem" for name in ("fullchain", "privkey")]
    nginx("chgrp", "npm", *files)
    nginx("chmod", "g+r", *files)


def install(path, content):
    if path.exists() and path.read_text() == content:
        return
    previous = path.read_bytes() if path.exists() else None
    tmp = path.with_suffix(".tmp")
    tmp.write_text(content)
    tmp.replace(path)
    try:
        nginx("nginx", "-t")
        nginx("nginx", "-s", "reload")
    except subprocess.SubprocessError:
        if previous is None:
            path.unlink()
        else:
            path.write_bytes(previous)
        raise


def provision(domain):
    if not DOMAIN.fullmatch(domain) or len(domain) > 253:
        return
    name = "sendra-" + domain
    site = CONFIG / (name + ".conf")
    cert = CERTS / "live" / domain / "fullchain.pem"
    http = f"""server {{
    listen 80;
    server_name {domain};
    location ^~ /.well-known/acme-challenge/ {{ root {WEBROOT}; }}
    location / {{ return 404; }}
}}
"""
    if not site.exists():
        if any(domain in conf.read_text().replace(";", " ").split() for conf in (DATA / "nginx/proxy_host").glob("*.conf")):
            return
        install(site, http)
    stamp = CONFIG / (name + ".attempt")
    renewed = False
    if not stamp.exists() or time.time() - stamp.stat().st_mtime > 43200:
        stamp.touch()
        before = cert.resolve()
        nginx("/opt/certbot/bin/certbot", "certonly", "--non-interactive",
              "--agree-tos", "--register-unsafely-without-email", "--webroot", "-w", WEBROOT,
              "--config-dir", "/etc/letsencrypt/sendra", "--work-dir", "/tmp/sendra-acme",
              "--logs-dir", "/data/logs/sendra-acme", "--keep-until-expiring", "-d", domain)
        renewed = before != cert.resolve()
    if cert.exists():
        if renewed or "listen 443 ssl;" not in site.read_text():
            allow_certificate_read(domain)
        https = f"""server {{
    listen 443 ssl;
    server_name {domain};
    ssl_certificate /etc/letsencrypt/sendra/live/{domain}/fullchain.pem;
    ssl_certificate_key /etc/letsencrypt/sendra/live/{domain}/privkey.pem;
    location ~ ^/campaign-events/(health$|unsubscribe/[^/]+$|[A-Za-z0-9_-]+/(open[.]gif|[0-9]+)$) {{
        proxy_pass http://187.77.255.235:17483;
        proxy_set_header Host app.sendra.lat;
        proxy_set_header X-Real-IP $remote_addr;
        proxy_set_header X-Forwarded-Proto https;
        proxy_set_header Cookie "";
        proxy_hide_header Set-Cookie;
        client_max_body_size 16k;
    }}
    location / {{ return 404; }}
}}
"""
        if renewed and site.read_text() == http + https:
            nginx("nginx", "-t")
            nginx("nginx", "-s", "reload")
        else:
            install(site, http + https)


def main():
    result = subprocess.run(["docker", "compose", "exec", "-T", "web", "python", "-c",
        "from wsgi import app; from app.modules.emails.tracking import refresh; "
        "ctx=app.app_context(); ctx.push(); refresh()"], check=True, capture_output=True, text=True, timeout=240)
    for line in result.stdout.splitlines():
        if DOMAIN.fullmatch(line):
            try:
                provision(line)
            except (OSError, subprocess.SubprocessError) as exc:
                print("AutoSSL", line, exc)


if __name__ == "__main__":
    main()
