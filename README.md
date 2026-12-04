# Ephemeral Elixir Montréal meetup

Ansible deploys a pinned Jitsi Meet stack on an event VM. A local runner reconciles the VM, firewall, certificates and Cloudflare records. Organizer accounts are seeded into an event-local Keycloak realm. Guests use the event URL from Guild and wait for an organizer to open the conference. The Fedora workstation records with OBS.

See [REQUIREMENTS.md](REQUIREMENTS.md) for scope, pricing, and the full rehearsal criteria.

## Local verification

With Python, Ansible, and Docker Compose 2.24.4 or later installed, run:

```sh
python3 -m unittest discover -s tests -v
uv run --script tests/check_stack.py
ansible-playbook -i meetup, --syntax-check ansible/deploy.yml
```

The stack check declares PyYAML and Jinja2 inline. uv installs them in an isolated environment. If your Python environment already has both packages, you can also run it with `python3 tests/check_stack.py`. It downloads the pinned public release, verifies its checksum, renders the configuration, and checks published ports, auth settings and image pins. The lifecycle tests use mocked API calls to check ownership and fallback behavior. Add `--smoke` to the stack check to boot the pinned images on loopback and verify Keycloak signing keys, the Prosody configuration, the Jitsi browser configuration and bridge registration.

## Before the authorized cloud rehearsal

1. Create a dedicated Hetzner Cloud project and import a dedicated SSH public key. Put its numeric Hetzner key ID and your controller's public IPv4 with `/32` in a private copy of `meetup.example.json` named `meetup.json`. Review the ordered plan list and current prices. Provide the project-scoped write token through `HCLOUD_TOKEN`.
2. Confirm the Cloudflare zone ID and the available DNS-only names in `meetup.json`. Provide the zone-scoped DNS write token through `CLOUDFLARE_DNS_TOKEN`. If either name already exists, resolve ownership explicitly before running the deployment.
3. Install Certbot, its `dns-cloudflare` plugin, curl and OpenSSL on the controller. Put a separate zone-scoped token in the private ACME credentials file using the setting `dns_cloudflare_api_token`, with file mode `0600`. Test DNS-01 using Certbot's staging endpoint with separate config/work/log directories before the first production run. The runner uses the production endpoint and keeps the account and certificate lineage in the configured ACME directory. Back that directory up encrypted.
4. Copy `vault.example.yml` to `vault.yml`, generate distinct service secrets, choose the organizer credentials, and run `ansible-vault encrypt vault.yml`. The runner prompts for the vault password. Organizer users are imported when the VM's realm is created. Change credentials in Vault before provisioning the next VM.
5. Keep `.state/` private and back it up with the event records. It tracks resource IDs and the dedicated SSH host key file. By default the runner accepts the first SSH key it sees for a newly assigned IP and rejects later changes. For an independently verified first connection, obtain the host key through the Hetzner console after running `up --allocate-only`. Put it into the event-specific known-hosts file printed by that command, then rerun `up` without the flag. The allocation step creates the billable VM and firewall. Stop and investigate if the key ever changes.

## Bring up and tear down

Use a fresh event ID and future expiry timestamp with an explicit UTC offset:

```sh
python3 scripts/meetup.py up rehearsal --expires YYYY-MM-DDTHH:MM:SS-05:00
python3 scripts/meetup.py status
python3 scripts/meetup.py down rehearsal
python3 scripts/meetup.py down rehearsal --apply
```

Re-run the same `up` after a recoverable interruption, ideally before hosting begins. Keep one controller per hostname. After deployment, explicitly prove organizer login, moderator actions, anonymous guest wait and admission, UDP bridge media, and TURN/TLS media on a UDP-blocked client. Use at least three browsers across independent networks and check actual WebRTC ICE candidates. Join from Fedora and verify a short recording before the meetup. Before `down --apply`, close the meeting and verify the recording and its backup.

For forgotten resources, run `status` periodically from a controller or scheduled runner using the read-only Hetzner token and alert on nonzero exit. It checks project servers, firewalls and event-tagged Primary IPs for overdue expiry labels. If teardown reports a remaining Primary IP, inspect it in Console. No optional volumes, snapshots, backups or recorder are allocated by this version.

If the event manifest is lost, reconcile IDs in Hetzner Console and verify ownership in Cloudflare before resuming automation. Preserve the production ACME directory independently of event state. Review Ansible, the live API responses and the meeting client checks in the first authorized rehearsal before relying on this for an event.
