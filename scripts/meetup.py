#!/usr/bin/env python3
"""Reconcile one event using provider APIs and the Ansible deployment playbook."""
import argparse
from contextlib import contextmanager
from datetime import datetime, timezone
import fcntl
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import shutil
import socket
import subprocess
import sys
import time
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

ROOT = Path(__file__).resolve().parents[1]
STATE = ROOT / ".state"
LABEL = "meetup-server"
DNS_TTL = 60


class APIError(RuntimeError):
    def __init__(self, method, path, status, code):
        super().__init__(f"{method} {path.split('?')[0]} failed ({status}, {code})")
        self.code = code


class API:
    def __init__(self, base, token, cloudflare=False):
        self.base = base
        self.token = token
        self.cloudflare = cloudflare

    def request(self, method, path, body=None):
        data = json.dumps(body).encode() if body is not None else None
        request = Request(self.base + path, data=data, method=method, headers={
            "Authorization": f"Bearer {self.token}",
            "Content-Type": "application/json",
        })
        try:
            with urlopen(request, timeout=30) as response:
                result = json.load(response) if response.status != 204 else {}
        except HTTPError as error:
            try:
                payload = json.load(error)
                code = (payload["errors"][0]["code"] if self.cloudflare
                        else payload["error"]["code"])
            except (IndexError, KeyError, TypeError, ValueError):
                code = "unknown"
            raise APIError(method, path, error.code, code) from None
        return result.get("result") if self.cloudflare else result

    def resources(self, resource, **filters):
        page = 1
        while page:
            query = urlencode(dict(filters, page=page, per_page=50))
            response = self.request("GET", f"/{resource}?{query}")
            yield from response[resource]
            page = response["meta"]["pagination"]["next_page"]


def only(items, name):
    items = list(items)
    if len(items) > 1:
        raise RuntimeError(f"Ambiguous resource: {name}")
    return items[0] if items else None


def owned(resource, labels, name):
    if resource["name"] != name or any(
        resource.get("labels", {}).get(key) != value for key, value in labels.items()
    ):
        raise RuntimeError(f"Ownership check failed for {name}")
    return resource


def by_name(api, kind, name, labels):
    resource = only(api.resources(kind, name=name), name)
    return owned(resource, labels, name) if resource else None


def wait_action(api, action):
    if not action:
        return
    deadline = time.monotonic() + 180
    while action["status"] == "running" and time.monotonic() < deadline:
        time.sleep(2)
        action = api.request("GET", f"/actions/{action['id']}")["action"]
    if action["status"] != "success":
        raise RuntimeError(f"Cloud action {action['id']} ended in {action['status']}")


def dns_record(api, zone, hostname):
    query = urlencode({"name": hostname})
    records = api.request("GET", f"/zones/{zone}/dns_records?{query}")
    if records and (len(records) != 1 or records[0]["type"] != "A"
                    or records[0]["name"] != hostname):
        raise RuntimeError(f"Conflicting Cloudflare records for {hostname}")
    return only(records, hostname)


def manage_dns(api, zone, hostname, name, ip, remove=False):
    path = f"/zones/{zone}/dns_records"
    marker = f"{LABEL}: {name}"
    record = dns_record(api, zone, hostname)
    if record and (record.get("comment") != marker or record.get("content") != ip):
        raise RuntimeError(f"Cloudflare record for {hostname} is outside this event")
    if remove:
        if record:
            api.request("DELETE", f"{path}/{record['id']}")
        return bool(record)
    if record and record.get("ttl") == DNS_TTL and not record["proxied"]:
        return False
    body = {"type": "A", "name": hostname, "content": ip, "ttl": DNS_TTL,
            "proxied": False, "comment": marker}
    api.request("PATCH" if record else "POST", f"{path}/{record['id']}" if record else path, body)
    return True


@contextmanager
def lock():
    STATE.mkdir(mode=0o700, exist_ok=True)
    with (STATE / "lock").open("a") as descriptor:
        try:
            fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise RuntimeError("A meetup lifecycle command is already running") from None
        yield


def read_manifest():
    path = STATE / "event.json"
    return json.loads(path.read_text()) if path.exists() else None


def save_manifest(manifest):
    path = STATE / "event.tmp"
    path.write_text(json.dumps(manifest, indent=2) + "\n")
    path.replace(STATE / "event.json")


def select_profile(config, requested, manifest):
    if manifest:
        if requested and requested != manifest.get("profile_name"):
            raise RuntimeError("An existing event cannot change its provider or profile")
        if "profile" in manifest:
            return manifest["profile"]
        # Manifests from before profiles belong to the original Hetzner path.
        return {"provider": "hetzner", "plans": config.get("plans", []),
                "ssh_key_id": config.get("ssh_key_id")}
    name = requested or config.get("default_profile")
    if not name:
        return {"provider": "hetzner", "plans": config["plans"], "ssh_key_id": config["ssh_key_id"]}
    profile = dict(config["profiles"][name])
    provider = profile.get("provider")
    if provider == "hetzner":
        profile.setdefault("ssh_key_id", config.get("ssh_key_id"))
        if not profile["ssh_key_id"] or not profile.get("plans"):
            raise ValueError("A Hetzner profile needs plans and an SSH key ID")
    elif provider == "ovh":
        profile = {**config.get("ovh", {}), **profile}
        required = ("cloud", "project_id", "region", "flavor", "image", "key_name",
                    "network", "security_group_id", "ssh_user")
        if any(not profile.get(key) or str(profile[key]).startswith("replace-") for key in required):
            raise ValueError("Complete the OVH profile fields described in OVH.md")
        if not re.fullmatch(r"[a-z_][a-z0-9_-]*", profile["ssh_user"]):
            raise ValueError("Invalid OVH SSH username")
        if profile.get("firewall_mode", "security_group") not in {"security_group", "host"}:
            raise ValueError("OVH firewall_mode must be security_group or host")
        profile = {key: profile[key] for key in (*required, "provider", "status_cloud", "firewall_mode")
                   if key in profile}
    else:
        raise ValueError("Profile provider must be hetzner or ovh")
    return profile


def ovh_backend():
    # Loaded only for OVH. Hetzner keeps its standard-library-only controller path.
    import ovh_provider
    return ovh_provider


def manifest_for(args, config):
    manifest = read_manifest()
    identity = {"event": args.event, "zone": config["cloudflare_zone_id"],
                "hostnames": [config["meetup_hostname"], config["turn_hostname"]],
                "project": config["project_slug"]}
    if manifest and any(manifest.get(key) != value for key, value in identity.items()):
        raise RuntimeError("An event with another identity owns the local manifest")
    if manifest or args.command == "down":
        if manifest:
            select_profile(config, args.profile, manifest)
        return manifest
    profile = select_profile(config, args.profile, None)
    expires = datetime.fromisoformat(args.expires)
    if expires.utcoffset() is None or expires <= datetime.now(timezone.utc):
        raise ValueError("Expiry must be a future timestamp with an explicit timezone")
    manifest = {**identity, "expiry": str(int(expires.timestamp())),
                "tailnet_name": f"meetup-{secrets.token_hex(8)}",
                "profile_name": args.profile or config.get("default_profile"), "profile": profile}
    save_manifest(manifest)
    return manifest


def remember_id(manifest, key, resource):
    if key in manifest and resource["id"] != manifest[key]:
        raise RuntimeError(f"Existing {key} does not match the event manifest")
    manifest[key] = resource["id"]
    save_manifest(manifest)


def tailscale_bootstrap(hostname, auth_key, *, host_firewall=False):
    if not re.fullmatch(r"tskey-auth-[A-Za-z0-9-]+", auth_key):
        raise ValueError("Set TAILSCALE_AUTH_KEY to a fresh ephemeral Tailscale auth key")
    # Cloud-init launches this as root. Keep the one-time key out of its command log.
    script = """set -eu
key=/run/meetup-tailscale.key
trap 'rm -f "$key"' EXIT
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y ca-certificates curl
curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.noarmor.gpg -o /usr/share/keyrings/tailscale-archive-keyring.gpg
curl -fsSL https://pkgs.tailscale.com/stable/debian/trixie.tailscale-keyring.list -o /etc/apt/sources.list.d/tailscale.list
apt-get update
apt-get install -y tailscale
systemctl enable --now tailscaled
tailscale up --auth-key=file:"$key" --hostname="$1" --timeout=60s
"""
    config = {
        "write_files": [{
            "path": "/run/meetup-tailscale.key", "permissions": "0600", "content": auth_key,
        }],
        "runcmd": [["/bin/sh", "-c", script, "meetup-bootstrap", hostname]],
    }
    if host_firewall:
        harden = "/usr/local/sbin/meetup-setup-firewall"
        config["ssh_pwauth"] = False
        config["bootcmd"] = [[
            "cloud-init-per", "once", "meetup-hold-ssh",
            "systemctl", "mask", "--runtime", "--now", "ssh.service", "ssh.socket",
        ]]
        config["write_files"].append({
            "path": harden, "permissions": "0700",
            "content": (ROOT / "scripts" / "ovh-host-firewall.sh").read_text(),
        })
        config["runcmd"][0][2] = script.replace(
            "apt-get update\n", f"apt-get update\n{harden}\n", 1
        )
    return "#cloud-config\n" + json.dumps(config)


def tailnet_status():
    lines = subprocess.check_output(["tailscale", "status", "--json"], text=True)
    status = json.loads(lines)
    if status.get("BackendState") != "Running":
        raise RuntimeError("Connect the controller to the meetup tailnet first")
    return status


def tailnet_address(status, manifest, required_tag):
    peer = only((peer for peer in (status.get("Peer") or {}).values()
                 if peer.get("HostName") == manifest["tailnet_name"]), manifest["tailnet_name"])
    if not peer or not peer.get("Online"):
        return None
    if required_tag not in (peer.get("Tags") or []):
        raise RuntimeError(f"Meetup tailnet device is missing {required_tag}")
    if not peer.get("ID") or peer["ID"] != manifest.get("tailnet_id", peer["ID"]):
        raise RuntimeError("Meetup tailnet device identity changed")
    addresses = (ipaddress.ip_address(ip) for ip in peer.get("TailscaleIPs", []))
    ssh_ip = next((str(ip) for ip in addresses if ip in ipaddress.ip_network("100.64.0.0/10")), None)
    return (ssh_ip, peer["ID"]) if ssh_ip else None


def wait_for_tailnet(manifest, tag):
    print(f"Waiting for tailnet device {manifest['tailnet_name']}", flush=True)
    deadline = time.monotonic() + 480
    while time.monotonic() < deadline:
        target = tailnet_address(tailnet_status(), manifest, tag)
        if target:
            ssh_ip, node_id = target
            try:
                with socket.create_connection((ssh_ip, 22), timeout=3):
                    pass
            except OSError:
                pass
            else:
                manifest["tailnet_id"] = node_id
                save_manifest(manifest)
                return ssh_ip
        time.sleep(5)
    raise RuntimeError("Tailnet SSH did not become reachable. Check cloud-init and tailnet grants.")


def create_server(api, config, name, labels, firewall, user_data):
    for plan in config["plans"]:
        print(f"Trying {plan['location']} {plan['type']}", flush=True)
        try:
            response = api.request("POST", "/servers", {
                "name": name, "labels": labels, "image": "debian-13", "user_data": user_data,
                "location": plan["location"], "server_type": plan["type"],
                "ssh_keys": [config["ssh_key_id"]],
                "firewalls": [{"firewall": firewall["id"]}],
                "public_net": {"enable_ipv4": True, "enable_ipv6": False},
            })
        except APIError as error:
            if error.code not in {"resource_unavailable", "resource_limit_exceeded"}:
                raise
            if by_name(api, "servers", name, labels):
                raise RuntimeError("Server appeared after a capacity response. Retry to reconcile.") from None
            continue
        return response["server"], response.get("action")
    raise RuntimeError("No approved plan has capacity")


def reconcile_firewall(api, name, labels, manifest, server):
    rules = [
        {"direction": "in", "protocol": "tcp", "port": "443", "source_ips": ["0.0.0.0/0"]},
        {"direction": "in", "protocol": "udp", "port": "10000", "source_ips": ["0.0.0.0/0"]},
    ]
    firewall = by_name(api, "firewalls", name, labels)
    if not firewall:
        if "firewall_id" in manifest:
            raise RuntimeError("Recorded firewall is missing")
        response = api.request("POST", "/firewalls", {"name": name, "labels": labels, "rules": rules})
        firewall = response["firewall"]
        for action in response.get("actions", []):
            wait_action(api, action)
    remember_id(manifest, "firewall_id", firewall)
    verify_firewall_scope(firewall, server["id"] if server else None)
    actual = [{key: rule[key] for key in rules[0]} for rule in firewall["rules"]]
    if actual != rules:
        response = api.request("POST", f"/firewalls/{firewall['id']}/actions/set_rules", {"rules": rules})
        for action in response["actions"]:
            wait_action(api, action)
    return firewall


def verify_firewall_scope(firewall, server_id):
    for assignment in firewall["applied_to"]:
        if assignment["type"] != "server" or assignment["server"]["id"] != server_id:
            raise RuntimeError("Firewall is attached outside this event")


def certificate(config, hostnames):
    directory = Path(config["acme_directory"]).expanduser().resolve()
    credentials = Path(config["acme_credentials"]).expanduser().resolve()
    lineage = directory / "config" / "live" / hostnames[0]
    subprocess.run([
        "certbot", "certonly", "--non-interactive", "--agree-tos",
        "--email", config["acme_email"], "--dns-cloudflare",
        "--dns-cloudflare-credentials", str(credentials), "--dns-cloudflare-propagation-seconds", "30",
        "--config-dir", str(directory / "config"), "--work-dir", str(directory / "work"),
        "--logs-dir", str(directory / "logs"), "--keep-until-expiring",
        "--cert-name", hostnames[0], "-d", ",".join(hostnames),
    ], check=True)
    subprocess.run([
        "openssl", "x509", "-in", str(lineage / "fullchain.pem"),
        "-noout", "-checkend", "604800",
    ], check=True)
    for hostname in hostnames:
        result = subprocess.run([
            "openssl", "x509", "-in", str(lineage / "fullchain.pem"),
            "-noout", "-checkhost", hostname,
        ], check=True, capture_output=True, text=True)
        if "does match certificate" not in result.stdout:
            raise RuntimeError(f"Certificate does not match {hostname}")
    return lineage


def track_primary_ip(api, server, labels, manifest, *, label=True):
    address = server["public_net"]["ipv4"]
    address_id = address["id"]
    if not address_id or address_id != manifest.get("primary_ip_id", address_id):
        raise RuntimeError("Server public IP differs from the event manifest")
    public_ip = api.request("GET", f"/primary_ips/{address_id}")["primary_ip"]
    if public_ip["assignee_id"] != server["id"] or not public_ip["auto_delete"]:
        raise RuntimeError("Expected a server-owned, auto-delete public IPv4")
    existing = public_ip.get("labels", {})
    if any(key in existing and existing[key] != value for key, value in labels.items()):
        raise RuntimeError("Primary IP has conflicting ownership labels")
    if label and any(existing.get(key) != value for key, value in labels.items()):
        api.request("PUT", f"/primary_ips/{address_id}", {"labels": {**existing, **labels}})
    manifest["primary_ip_id"] = address_id
    save_manifest(manifest)


def known_hosts_path(manifest):
    return STATE / f"{manifest['event']}-{manifest['server_id']}.known_hosts"


def deploy(config, manifest, ip, ssh_ip, lineage, ssh_user="root"):
    ssh_key = Path(config["ssh_private_key"]).expanduser().resolve()
    known_hosts = known_hosts_path(manifest)
    ssh_options = [
        "-o", f"UserKnownHostsFile={known_hosts}",
        "-o", "StrictHostKeyChecking=accept-new",
        "-o", "IdentitiesOnly=yes",
        "-o", "BatchMode=yes",
        "-o", "ConnectTimeout=10",
    ]
    probe = subprocess.run(
        ["ssh", *ssh_options, "-i", str(ssh_key), f"{ssh_user}@{ssh_ip}", "true"],
        capture_output=True, text=True,
    )
    if probe.returncode:
        detail = probe.stderr.strip()
        if "Permission denied" in detail:
            raise RuntimeError(
                f"The meetup SSH key could not authenticate. If passphrase-protected, run "
                f"`ssh-add {shlex.quote(str(ssh_key))}` in the terminal running just, "
                "then retry. Verify the matching public key was imported in Hetzner if this persists."
            )
        raise RuntimeError(f"Tailnet SSH preflight failed: {detail}")
    inventory = STATE / "inventory.json"
    inventory.write_text(json.dumps({"meetup": {"hosts": {"event": {
        "ansible_host": ssh_ip, "ansible_user": ssh_user, "ansible_ssh_common_args": shlex.join(ssh_options),
        "ansible_ssh_private_key_file": str(ssh_key), "meetup_ip": ip,
        "meetup_hostname": manifest["hostnames"][0], "turn_hostname": manifest["hostnames"][1],
        "certificate_directory": str(lineage),
        "meetup_host_firewall": manifest.get("profile", {}).get("firewall_mode") == "host",
    }}}}))
    subprocess.run([
        "ansible-playbook", "-i", str(inventory), str(ROOT / "ansible/deploy.yml"),
        "--extra-vars", f"@{ROOT / 'vault.yml'}", "--ask-vault-pass",
    ], check=True, env=dict(os.environ, ANSIBLE_LOCAL_TEMP=str(STATE / "ansible-tmp")))


def check_public_dns(hostnames, ip):
    for name in hostnames:
        request = Request(
            "https://cloudflare-dns.com/dns-query?" + urlencode({"name": name, "type": "A"}),
            headers={"Accept": "application/dns-json"},
        )
        with urlopen(request, timeout=10) as response:
            data = json.load(response)
        addresses = {answer["data"] for answer in data.get("Answer", []) if answer["type"] == 1}
        if data["Status"] != 0 or addresses != {ip}:
            found = ", ".join(sorted(addresses)) or "no A record"
            raise RuntimeError(f"{name}: public DNS returned {found}, expected {ip}")


def warn_local_dns(hostnames, ip):
    for name in hostnames:
        try:
            addresses = {entry[4][0] for entry in socket.getaddrinfo(
                name, 443, socket.AF_INET, socket.SOCK_STREAM
            )}
        except socket.gaierror:
            addresses = set()
        if addresses != {ip}:
            print(f"Local DNS has not caught up for {name}. Your browser may need another "
                  "resolver or time for the cached answer to expire.", file=sys.stderr)


def check_public_services(hostnames, ip):
    hostname, turn_hostname = hostnames
    for path in ("/config.js", "/realms/meetup/protocol/openid-connect/certs"):
        result = subprocess.run([
            "curl", "--fail", "--silent", "--show-error", "--max-time", "15",
            "--resolve", f"{hostname}:443:{ip}", f"https://{hostname}{path}",
        ], check=True, capture_output=True)
        if path.endswith("/certs") and not json.loads(result.stdout).get("keys"):
            raise RuntimeError("The organizer identity provider returned no signing keys")
        if path == "/config.js" and b"config.tokenAuthInline = true;" not in result.stdout:
            raise RuntimeError("The Jitsi browser configuration is missing its OIDC overlay")
    result = subprocess.run([
        "openssl", "s_client", "-connect", f"{ip}:443", "-servername", turn_hostname,
        "-verify_hostname", turn_hostname, "-verify_return_error", "-brief",
    ], input=b"", capture_output=True, timeout=15)
    if result.returncode:
        raise RuntimeError("TURN TLS handshake failed")


def up(api, cf, config, name, labels, manifest, allocate_only, profile):
    auth_key = os.environ.pop("TAILSCALE_AUTH_KEY", "")
    if not manifest.get("tailnet_name"):
        raise RuntimeError("This event predates tailnet SSH. Tear it down before provisioning again.")
    tag = config["tailscale_tag"]
    if not re.fullmatch(r"tag:[a-zA-Z0-9-]+", tag):
        raise ValueError("Set tailscale_tag to the VM's tag, such as tag:meetup")
    tailnet_status()
    for hostname in manifest["hostnames"]:
        record = dns_record(cf, manifest["zone"], hostname)
        if record and (record.get("comment") != f"{LABEL}: {name}"
                       or record.get("content") != manifest.get("ip")):
            raise RuntimeError(f"Cloudflare record for {hostname} is outside this event")
    if not allocate_only:
        for executable in ("ansible-playbook", "certbot", "curl", "openssl"):
            if not shutil.which(executable):
                raise RuntimeError(f"Missing required controller executable: {executable}")
        for path in (ROOT / "vault.yml", Path(config["ssh_private_key"]).expanduser()):
            if not path.is_file():
                raise RuntimeError(f"Missing required controller file: {path}")
        lineage = certificate(config, manifest["hostnames"])
    if profile["provider"] == "ovh":
        backend = ovh_backend()
        server = backend.find_event(api, name, labels, manifest)
        if not server:
            if "server_id" in manifest:
                raise RuntimeError("Recorded OVH server is missing. Reconcile teardown before recreating.")
            server = backend.create_event(
                api, profile, name, labels, tailscale_bootstrap(
                    manifest["tailnet_name"], auth_key, host_firewall=profile.get("firewall_mode") == "host"
                )
            )
        remember_id(manifest, "server_id", {"id": server.id})
        ip, port_id = backend.wait_for_address(api, profile, server)
        if ip != manifest.get("ip", ip) or port_id != manifest.get("public_port_id", port_id):
            raise RuntimeError("OVH public endpoint changed outside the event manifest")
        manifest.update(ip=ip, public_port_id=port_id)
        save_manifest(manifest)
    else:
        server = by_name(api, "servers", name, labels)
        if server:
            remember_id(manifest, "server_id", server)
        user_data = None
        if not server and "server_id" not in manifest:
            user_data = tailscale_bootstrap(manifest["tailnet_name"], auth_key)
        firewall = reconcile_firewall(api, name, labels, manifest, server)
        if not server:
            if "server_id" in manifest:
                raise RuntimeError("Recorded server is missing. Reconcile teardown before recreating.")
            server, action = create_server(api, profile, name, labels, firewall, user_data)
            remember_id(manifest, "server_id", server)
            wait_action(api, action)
        remember_id(manifest, "server_id", server)
        server = api.request("GET", f"/servers/{server['id']}")["server"]
        net = server["public_net"]
        if firewall["id"] not in {item["id"] for item in net["firewalls"]}:
            raise RuntimeError("Event firewall is absent from the server")
        ip = str(ipaddress.IPv4Address(net["ipv4"]["ip"]))
        manifest["ip"] = ip
        save_manifest(manifest)
        track_primary_ip(api, server, labels, manifest)
    ssh_ip = wait_for_tailnet(manifest, tag)
    if allocate_only:
        print(f"Allocated server {server['id']} at tailnet address {ssh_ip}. Expected known-hosts file: "
              f"{known_hosts_path(manifest)}")
        return
    deploy(config, manifest, ip, ssh_ip, lineage, profile.get("ssh_user", "root"))
    wait_for_check("Checking public HTTPS and TURN TLS by IP", check_public_services, manifest["hostnames"], ip)
    if profile.get("firewall_mode") == "host":
        verify_public_ssh_blocked(ip)
    print("Publishing event DNS records", flush=True)
    for hostname in manifest["hostnames"]:
        manage_dns(cf, manifest["zone"], hostname, name, ip)
    wait_for_check("Waiting for public DNS", check_public_dns, manifest["hostnames"], ip)
    warn_local_dns(manifest["hostnames"], ip)
    print("Deployed. Complete the browser, media and TURN rehearsal before opening the meeting.")


def verify_public_ssh_blocked(ip):
    print("Checking that public SSH is blocked", flush=True)
    try:
        with socket.create_connection((ip, 22), timeout=4):
            pass
    except (TimeoutError, ConnectionRefusedError, ConnectionResetError):
        return
    raise RuntimeError("Public TCP 22 is reachable. DNS publication stopped.")


def wait_for_check(message, check, hostnames, ip):
    print(message, flush=True)
    for attempt in range(12):
        try:
            check(hostnames, ip)
        except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
            if attempt == 11:
                raise RuntimeError(f"{message} failed: {error}") from error
            if attempt == 0:
                print(f"{error}. Retrying every 10 seconds.", flush=True)
            time.sleep(10)
        else:
            return


def withdraw_dns(cf, name, manifest, server_exists):
    for hostname in manifest["hostnames"]:
        record = dns_record(cf, manifest["zone"], hostname)
        if record and (record.get("comment") != f"{LABEL}: {name}"
                       or record.get("content") != manifest.get("ip")):
            raise RuntimeError(f"Cloudflare record for {hostname} is outside this event")
    withdrawn = False
    for hostname in manifest["hostnames"]:
        withdrawn |= manage_dns(cf, manifest["zone"], hostname, name, manifest.get("ip"), remove=True)
    if server_exists and withdrawn:
        time.sleep(DNS_TTL)


def down_ovh(api, cf, name, labels, manifest, apply):
    backend = ovh_backend()
    server = backend.find_event(api, name, labels, manifest)
    if server:
        remember_id(manifest, "server_id", {"id": server.id})
        ports = backend.public_ports(api, manifest["profile"], server)
        if len(ports) > 1:
            raise RuntimeError("Ambiguous OVH public ports. Inspect the event in the console.")
        if ports:
            remember_id(manifest, "public_port_id", {"id": ports[0].id})
    print(f"OVH event {name}, server {manifest.get('server_id')}, public port "
          f"{manifest.get('public_port_id')}, IPv4 {manifest.get('ip')}")
    if not apply:
        print("Preview. Verify your local recording, then repeat with --apply.")
        return
    withdraw_dns(cf, name, manifest, server is not None)
    if server:
        backend.delete_event(api, server)
    if port_id := manifest.get("public_port_id"):
        backend.verify_port_released(api, port_id)
    (STATE / "event.json").unlink()
    print("OVH teardown completed.")


def down(api, cf, name, labels, manifest, apply):
    server = by_name(api, "servers", name, labels)
    firewall = by_name(api, "firewalls", name, labels)
    if server:
        remember_id(manifest, "server_id", server)
        addr = server["public_net"]["ipv4"]
        manifest.setdefault("ip", addr["ip"])
        if manifest["ip"] != addr["ip"]:
            raise RuntimeError("Server public IP differs from the event manifest")
        track_primary_ip(api, server, labels, manifest, label=apply)
    if firewall:
        remember_id(manifest, "firewall_id", firewall)
        verify_firewall_scope(firewall, manifest.get("server_id"))
    print(f"Event {name}, server {manifest.get('server_id')}, firewall {manifest.get('firewall_id')}, "
          f"IPv4 {manifest.get('ip')}")
    if not apply:
        print("Preview. Verify your local recording, then repeat with --apply.")
        return
    withdraw_dns(cf, name, manifest, server is not None)
    if server:
        response = api.request("DELETE", f"/servers/{server['id']}")
        wait_action(api, response.get("action"))
    ip_id = manifest.get("primary_ip_id")
    if ip_id:
        try:
            remaining = api.request("GET", f"/primary_ips/{ip_id}")["primary_ip"]
        except APIError as error:
            if error.code != "not_found":
                raise
        else:
            if (remaining["assignee_id"] is not None or remaining["ip"] != manifest.get("ip")
                    or any(remaining.get("labels", {}).get(k) != v for k, v in labels.items())):
                raise RuntimeError(f"Primary IP {ip_id} remains without confirmed ownership. Inspect it in Console.")
            api.request("DELETE", f"/primary_ips/{ip_id}")
    if firewall:
        api.request("DELETE", f"/firewalls/{firewall['id']}")
    (STATE / "event.json").unlink()
    print("Teardown completed.")


def watch_logs(service):
    manifest = read_manifest()
    inventory = STATE / "inventory.json"
    if not manifest or not manifest.get("server_id") or not inventory.is_file():
        raise RuntimeError("No deployed event found. Run just up first.")
    host = json.loads(inventory.read_text())["meetup"]["hosts"]["event"]
    options = shlex.split(host["ansible_ssh_common_args"])
    if (host["meetup_ip"] != manifest.get("ip")
            or f"UserKnownHostsFile={known_hosts_path(manifest)}" not in options):
        raise RuntimeError("The SSH inventory does not belong to the current event")
    user = host.get("ansible_user", "root")
    if service in {"nginx", "coturn"}:
        remote = shlex.join(["journalctl", "-u", service, "-n", "50", "-f", "--no-pager"])
    else:
        command = [
            "/usr/bin/docker", "compose", "-p", "meetup", "-f", "docker-compose.yml",
            "-f", "compose.meetup.yml", "logs", "--tail", "50", "--follow",
        ]
        if service != "stack":
            command.append(service)
        remote = (
            "directory=$(/usr/bin/docker inspect --format "
            "'{{ index .Config.Labels \"com.docker.compose.project.working_dir\" }}' meetup-web-1) "
            '&& cd "$directory" && exec ' + shlex.join(command)
        )
    if user != "root":
        remote = shlex.join(["sudo", "-n", "sh", "-c", remote])
    return subprocess.call([
        "ssh", "-t", "-o", "StrictHostKeyChecking=yes", *options,
        "-i", host["ansible_ssh_private_key_file"],
        f"{user}@{ipaddress.IPv4Address(host['ansible_host'])}", remote,
    ])


def report_status(profile_name):
    now = int(datetime.now(timezone.utc).timestamp())
    if profile_name:
        config = json.loads((ROOT / "meetup.json").read_text())
        profile = select_profile(config, profile_name, None)
        if profile["provider"] != "ovh":
            raise ValueError("Use just status for Hetzner or just status-ovh PROFILE for OVH")
        backend = ovh_backend()
        client = backend.connect(profile, monitoring=True)
        resources = (("OVH servers", backend.event_resources(client)),)
    else:
        client = API("https://api.hetzner.cloud/v1", os.environ["HCLOUD_TOKEN"])
        resources = ((kind, client.resources(kind, label_selector=f"managed-by={LABEL}"))
                     for kind in ("servers", "firewalls", "primary_ips"))
    expired = False
    for kind, items in resources:
        for resource in items:
            expiry = resource["labels"].get("expires", "")
            stale = not expiry.isdigit() or int(expiry) <= now
            expired |= stale
            print(f"{kind} {resource['id']} {resource['name']} {'EXPIRED' if stale else 'active'}")
    return int(expired)


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["up", "down", "status", "logs"])
    parser.add_argument("event", nargs="?")
    parser.add_argument("--expires")
    parser.add_argument("--profile")
    parser.add_argument("--service", choices=["stack", "web", "prosody", "jicofo", "jvb", "keycloak", "nginx", "coturn"], default="stack")
    parser.add_argument("--apply", action="store_true")
    parser.add_argument("--allocate-only", action="store_true")
    args = parser.parse_args()
    if args.allocate_only and args.command != "up":
        parser.error("--allocate-only is available with up")
    if args.apply and args.command != "down":
        parser.error("--apply is available with down")
    if args.command == "logs":
        return watch_logs(args.service)
    if args.command == "status":
        return report_status(args.profile)
    if not args.event or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,31}", args.event):
        parser.error("Use an event ID of at most 32 lowercase ASCII letters, digits or hyphens")
    if args.command == "up" and not args.expires and not (STATE / "event.json").exists():
        parser.error("First up requires --expires with an ISO timestamp and timezone")
    config = json.loads((ROOT / "meetup.json").read_text())
    for hostname in (config["meetup_hostname"], config["turn_hostname"]):
        if not re.fullmatch(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+", hostname):
            raise ValueError("Invalid configured hostname")
    if config["meetup_hostname"] == config["turn_hostname"]:
        raise ValueError("TURN requires its own SNI hostname")
    if not re.fullmatch(r"[a-z0-9-]{1,16}", config["project_slug"]):
        raise ValueError("Invalid project_slug")
    cf = API("https://api.cloudflare.com/client/v4", os.environ["CLOUDFLARE_DNS_TOKEN"], cloudflare=True)
    with lock():
        manifest = manifest_for(args, config)
        if manifest is None:
            print("No event manifest. If state was lost, reconcile manually in Console.")
            return 0
        name = f"{config['project_slug']}-{args.event}"
        labels = {"managed-by": LABEL, "event": args.event, "project": config["project_slug"],
                  "expires": manifest["expiry"]}
        profile = select_profile(config, args.profile, manifest)
        provider = profile["provider"]
        print(f"Event profile: {manifest.get('profile_name') or 'default'} ({provider})", flush=True)
        if provider == "ovh":
            api = ovh_backend().connect(profile)
        else:
            api = API("https://api.hetzner.cloud/v1", os.environ["HCLOUD_TOKEN"])
        if args.command == "up":
            up(api, cf, config, name, labels, manifest, args.allocate_only, profile)
        elif provider == "ovh":
            down_ovh(api, cf, name, labels, manifest, args.apply)
        else:
            down(api, cf, name, labels, manifest, args.apply)
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except KeyboardInterrupt:
        sys.exit(130)
    except (OSError, RuntimeError, ValueError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"meetup: {error}")
    except Exception as error:
        if not type(error).__module__.startswith(("openstack.", "keystoneauth1.")):
            raise
        # SDK errors may echo request details, including cloud-init contents.
        status = getattr(error, "status_code", None)
        detail = f", HTTP {status}" if status else ""
        sys.exit(f"meetup: OVH OpenStack request failed ({type(error).__name__}{detail}). "
                 "Check the project, region, quota and resource IDs in OVHcloud Console, then retry.")
