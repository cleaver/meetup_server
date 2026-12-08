# /// script
# requires-python = ">=3.10"
# dependencies = ["Jinja2>=3.1,<4", "PyYAML>=6,<7"]
# ///

"""Validate our rendered overlay against the actual pinned upstream release."""
import argparse
import base64
import hashlib
from html.parser import HTMLParser
from http.cookies import SimpleCookie
import ipaddress
import json
from pathlib import Path
import secrets
import subprocess
import sys
import tarfile
from tempfile import TemporaryDirectory
import time
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener, urlopen

from jinja2 import Environment, FileSystemLoader, StrictUndefined
import yaml

ROOT = Path(__file__).resolve().parents[1]


def check(directory, smoke=False):
    release = yaml.safe_load((ROOT / "ansible/release.yml").read_text())
    tag = release["jitsi_release"]
    url = f"https://codeload.github.com/jitsi/docker-jitsi-meet/tar.gz/refs/tags/{tag}"
    with urlopen(url, timeout=30) as download:
        archive_bytes = download.read()
    if hashlib.sha256(archive_bytes).hexdigest() != release["jitsi_archive_sha256"]:
        raise RuntimeError("Upstream archive digest differs from the release lock")
    archive = directory / "jitsi.tgz"
    archive.write_bytes(archive_bytes)

    with tarfile.open(archive) as source:
        for upstream, destination in {
            "docker-compose.yml": "docker-compose.yml",
            "prosody/rootfs/defaults/conf.d/jitsi-meet.cfg.lua": "upstream-prosody.lua",
        }.items():
            (directory / destination).write_bytes(
                source.extractfile(f"docker-jitsi-meet-{tag}/{upstream}").read()
            )

    environment = Environment(
        loader=FileSystemLoader(ROOT / "ansible/templates"),
        undefined=StrictUndefined, keep_trailing_newline=True,
    )
    environment.filters["to_json"] = json.dumps
    vars_ = {
        **release, "meetup_hostname": "meet.example.com", "turn_hostname": "turn.example.com",
        "meetup_ip": "192.0.2.10", "jicofo_password": "a" * 64,
        "jvb_password": "b" * 64, "turn_secret": "c" * 64,
        "organizers": [{"username": "example", "password": 'test"\\password'}],
    }
    for template, filename in {
        "compose.meetup.yml": "compose.meetup.yml", "realm.json": "realm.json",
        "jitsi.env": ".env", "edge.conf": "edge.conf", "turnserver.conf": "turnserver.conf",
        "custom-config.js": "config/web/custom-config.js",
    }.items():
        (directory / filename).parent.mkdir(parents=True, exist_ok=True)
        (directory / filename).write_text(
            environment.get_template(template + ".j2").render(vars_)
        )
    realm = json.loads((directory / "realm.json").read_text())
    assert realm["users"][0]["credentials"][0]["value"] == vars_["organizers"][0]["password"]
    assert realm["registrationAllowed"] is False
    client = realm["clients"][0]
    assert not client["fullScopeAllowed"] and not client["directAccessGrantsEnabled"]
    mapper = client["protocolMappers"][0]
    assert mapper["protocolMapper"] == "oidc-audience-mapper"
    assert mapper["config"]["included.custom.audience"] == release["jitsi_audience"]
    assert mapper["config"]["access.token.claim"] == "true"

    prosody = subprocess.check_output([
        sys.executable, ROOT / "scripts/prosody-template.py", directory / "upstream-prosody.lua"
    ], text=True)
    assert 'cache_keys_url = "{{ .Env.MEETUP_JWKS_URL }}"' in prosody
    assert '"persistent_lobby";' in prosody
    (directory / "oidc-prosody.cfg.lua").write_text(prosody)

    compose = json.loads(subprocess.check_output([
        "docker", "compose", "-f", "docker-compose.yml", "-f", "compose.meetup.yml",
        "config", "--format", "json",
    ], cwd=directory, text=True))
    services = compose["services"]
    assert set(services) == {"web", "prosody", "jicofo", "jvb", "keycloak"}
    for service in services.values():
        assert "@sha256:" in service["image"]
    for name, service in services.items():
        for port in service.get("ports", []):
            if name == "jvb" and int(port["target"]) == 10000 and port["protocol"] == "udp":
                continue
            assert ipaddress.ip_address(port["host_ip"]).is_loopback, (name, port)
    assert services["jicofo"]["environment"]["ENABLE_AUTO_OWNER"] == "0"
    assert services["prosody"]["environment"]["XMPP_MUC_MODULES"] == "muc_wait_for_host"
    assert services["prosody"]["environment"]["ENABLE_GUESTS"] == "1"
    assert services["prosody"]["environment"]["JWT_ACCEPTED_AUDIENCES"] == release["jitsi_audience"]
    assert services["keycloak"]["labels"]["meetup.realm-revision"] == release["keycloak_realm_revision"]
    assert services["jvb"]["environment"]["JVB_ADVERTISE_IPS"] == vars_["meetup_ip"]

    if smoke:
        smoke_test(directory, vars_)


class LoginForm(HTMLParser):
    action = None

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "form" and attributes.get("id") == "kc-form-login":
            self.action = attributes.get("action")


class RejectRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def check_organizer_token(address, settings):
    hostname = settings["meetup_hostname"]
    issuer = f"https://{hostname}/realms/meetup"
    redirect_uri = f"https://{hostname}/static/sso.html"
    oidc = "/realms/meetup/protocol/openid-connect"
    verifier = secrets.token_urlsafe(48)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    headers = {"Host": hostname, "X-Forwarded-Host": hostname, "X-Forwarded-Proto": "https",
               "X-Forwarded-Port": "443"}
    opener = build_opener(RejectRedirect())
    params = urlencode({"client_id": "jitsi", "response_type": "code", "scope": "openid",
                        "redirect_uri": redirect_uri, "code_challenge": challenge,
                        "code_challenge_method": "S256"})
    base = f"http://{address}"
    with opener.open(Request(f"{base}{oidc}/auth?{params}", headers=headers), timeout=8) as response:
        form = LoginForm()
        form.feed(response.read().decode())
        cookies = SimpleCookie()
        for item in response.headers.get_all("Set-Cookie") or []:
            cookies.load(item)
    if not form.action:
        raise RuntimeError("Keycloak did not show the organizer login form")
    login = urlsplit(form.action)
    credentials = dict(settings["organizers"][0])
    credentials["credentialId"] = ""
    try:
        request = Request(f"{base}{login.path}?{login.query}", data=urlencode(credentials).encode(),
                          headers={**headers, "Cookie": "; ".join(
                              f"{name}={cookie.coded_value}" for name, cookie in cookies.items()
                          )})
        with opener.open(request, timeout=8):
            raise RuntimeError("Organizer login did not redirect to Jitsi")
    except HTTPError as error:
        if error.code not in {302, 303}:
            raise
        location = error.headers["Location"]
        target = urlsplit(location)
        if target._replace(query="", fragment="").geturl() != redirect_uri:
            raise RuntimeError(f"Organizer login redirected to {target.path} "
                               f"with action {parse_qs(target.query).get('execution', ['unknown'])[0]}")
        code = parse_qs(target.query)["code"][0]
    payload = urlencode({"grant_type": "authorization_code", "client_id": "jitsi",
                         "redirect_uri": redirect_uri, "code": code, "code_verifier": verifier})
    with opener.open(Request(f"{base}{oidc}/token", data=payload.encode(), headers=headers),
                     timeout=8) as response:
        jwt = json.load(response)["access_token"]
    claims = json.loads(base64.urlsafe_b64decode(jwt.split(".")[1] + "==="))
    audiences = claims.get("aud", [])
    if isinstance(audiences, str):
        audiences = [audiences]
    if claims["iss"] != issuer or settings["jitsi_audience"] not in audiences:
        raise RuntimeError("Organizer access token does not match Prosody's issuer and audience")


def smoke_test(directory, settings):
    directory.chmod(0o755)
    for name in (
        "web/custom-ca", "prosody/config", "prosody/prosody-plugins-custom",
        "prosody/custom-ca", "jicofo/custom-ca", "jvb/custom-ca", "storage/web",
        "storage/prosody", "storage/transcripts", "tmp/web-crontabs", "tmp/web-load-test",
    ):
        mount = directory / "config" / name
        mount.mkdir(parents=True, exist_ok=True)
        # Test data only. Ansible gives these mounts to the container UID on the event host.
        mount.chmod(0o777)
    (directory / "smoke.yml").write_text("""
services:
  web:
    ports: !override ["127.0.0.1::8000"]
  jicofo:
    ports: !reset []
  jvb:
    ports: !reset []
  keycloak:
    ports: !override ["127.0.0.1::8080"]
""")
    command = [
        "docker", "compose", "-p", directory.name, "-f", "docker-compose.yml",
        "-f", "compose.meetup.yml", "-f", "smoke.yml",
    ]

    def run(*args, capture=False):
        return subprocess.run(
            command + list(args), cwd=directory, check=True, capture_output=capture, text=True
        ).stdout

    def response(service, port, path):
        address = run("port", service, port, capture=True).strip()
        with urlopen(f"http://{address}{path}", timeout=3) as result:
            return result.read()

    try:
        run("up", "-d", "--wait", "--wait-timeout", "90")
        for _ in range(45):
            try:
                web = response("web", "8000", "/config.js")
                jwks = response("keycloak", "8080", "/realms/meetup/protocol/openid-connect/certs")
                jicofo = run("logs", "jicofo", capture=True)
                if (b"config.tokenAuthInline = true;" in web and json.loads(jwks)["keys"]
                        and "Added new videobridge" in jicofo):
                    break
            except (OSError, KeyError, ValueError):
                pass
            time.sleep(2)
        else:
            raise RuntimeError("Local Jitsi config, Keycloak JWKS or bridge registration failed")
        run("exec", "-T", "prosody", "prosodyctl", "--config",
            "/run/prosody/config/prosody.cfg.lua", "check", "config")
        check_organizer_token(run("port", "keycloak", "8080", capture=True).strip(), settings)
        print("Local Jitsi config, Keycloak organizer token, Prosody config and bridge registration passed.")
    except Exception:
        run("logs", "--tail", "30")
        raise
    finally:
        run("down", "--volumes")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--smoke", action="store_true", help="also start an isolated local container stack")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="meetup-test-") as temp:
        check(Path(temp), args.smoke)
