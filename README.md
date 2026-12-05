# Ephemeral Elixir Montréal meetup

Ansible deploys a pinned Jitsi Meet stack on an event VM. A local runner reconciles the VM, firewall, certificates and Cloudflare records. Organizer accounts are seeded into an event-local Keycloak realm. Guests use the event URL from Guild and wait for an organizer to open the conference. The Fedora workstation records with OBS.

See [REQUIREMENTS.md](REQUIREMENTS.md) for scope, pricing, and the full rehearsal criteria.

## Local verification

With just, uv, Python, Ansible, and Docker Compose 2.24.4 or later installed, run:

```sh
just check
```

The stack check declares PyYAML and Jinja2 inline. uv installs them in an isolated environment. If your Python environment already has both packages, you can also run it with `python3 tests/check_stack.py`. It downloads the pinned public release, verifies its checksum, renders the configuration, and checks published ports, auth settings and image pins. The lifecycle tests use mocked API calls to check ownership and fallback behavior. Run `just smoke` to boot the pinned images on loopback and verify Keycloak signing keys, the Prosody configuration, the Jitsi browser configuration and bridge registration.

## Secrets on the controller

Enable [1Password CLI desktop integration](https://developer.1password.com/docs/cli/app-integration/) on the laptop and create a vault for the meetup. Copy `.env.1password.example` to `.env.1password` and `.env.1password-status.example` to `.env.1password-status`. Adjust the `op://` references to match your vault, item and field names. The local copies are Git-ignored. The recipes use [`op run`](https://developer.1password.com/docs/cli/secrets-environment-variables/) to supply tokens to each command.

| Secret | Storage |
| --- | --- |
| Hetzner project write token and Cloudflare zone DNS edit token | Separate 1Password items referenced by `.env.1password`. |
| Hetzner project read-only token | Separate 1Password item referenced by `.env.1password-status`. |
| Organizer login and Ansible Vault unlock password | 1Password. Keep the deployment copy of the organizer credentials and generated Jitsi service passwords in encrypted `vault.yml`. The runner prompts for the unlock password. |
| Certbot Cloudflare DNS edit token | Separate 1Password item. Certbot needs a private credentials file. Set `dns_cloudflare_api_token` to the token in the file named by `acme_credentials` in `meetup.json`, outside the repo with mode `0600`. |
| Dedicated SSH private key | Keep it in your local SSH directory and set `ssh_private_key` in `meetup.json`. |

## Set up Tailscale for SSH

Connect the Manjaro controller to your tailnet. In the tailnet policy, define `tag:meetup` and grant your organizer identity or controller device access to that tag on TCP 22. Review existing grants as well, since grants are additive. The runner uses ordinary SSH with your Hetzner-imported key. [Tailscale grants](https://tailscale.com/docs/features/access-control/grants)

Before each new VM, generate a short-lived, single-use, ephemeral auth key tagged `tag:meetup`. Pre-approve it if device approval is enabled. Store the key in 1Password and copy `.env.1password-tailscale.example` to `.env.1password-tailscale`, adjusting the item reference. The runner sends the one-time key to Hetzner in cloud-init user data. Keep reusable keys and permanent credentials out of user data. A retry against an existing VM uses its current enrollment. If bootstrap failed, inspect cloud-init through Hetzner Console and use a fresh key if rebuilding. [Auth keys](https://tailscale.com/docs/features/access-control/auth-keys) · [Ephemeral nodes](https://tailscale.com/docs/features/ephemeral-nodes)

The runner discovers the tagged VM on your tailnet and uses its Tailscale IPv4 for Ansible. The public IPv4 is used for Cloudflare, web and media. The Hetzner firewall exposes TCP 443 and UDP 10000. Ephemeral device removal is handled by Tailscale after the VM goes offline.

## Before the authorized cloud rehearsal

1. Create a dedicated Hetzner Cloud project and import a dedicated SSH public key. Put its numeric Hetzner key ID and the VM’s `tailscale_tag` (default `tag:meetup`) in a private copy of `meetup.example.json` named `meetup.json`. Review the ordered plan list and current prices. Create the project-scoped write and read-only tokens and store them as described above.
2. Confirm the Cloudflare zone ID and the available DNS-only names in `meetup.json`. Create the zone-scoped DNS edit tokens for DNS updates and ACME. If either name already exists, resolve ownership explicitly before running the deployment.
3. Install Certbot, its `dns-cloudflare` plugin, curl and OpenSSL on the controller. Create the private Certbot credentials file described above. Test DNS-01 using Certbot's staging endpoint with separate config/work/log directories before the first production run. The runner uses the production endpoint and keeps the account and certificate lineage in the configured ACME directory. Back that directory up encrypted.
4. Copy `vault.example.yml` to `vault.yml`, generate distinct service secrets, choose the organizer credentials, and run `ansible-vault encrypt vault.yml`. The runner prompts for the vault password. Organizer users are imported when the VM's realm is created. Change credentials in Vault before provisioning the next VM.
5. Keep `.state/` private and back it up with the event records. It tracks resource IDs and the dedicated SSH host key file. By default the runner accepts the first SSH key it sees for a newly assigned tailnet IP and rejects later changes. For an independently verified first connection, obtain the host key through the Hetzner console after running `just allocate EVENT EXPIRY`. Add a known-hosts line for the displayed tailnet IP to the file printed by that command, then run `just up EVENT`. The allocation step creates the billable VM and firewall. Stop and investigate if the key ever changes.

## Bring up and tear down

Use a fresh event ID and future expiry timestamp with an explicit UTC offset:

```sh
just up rehearsal YYYY-MM-DDTHH:MM:SS-05:00
just status
just down rehearsal
just down rehearsal --apply
```

Re-run `just up rehearsal` after a recoverable interruption, ideally before hosting begins. Keep one controller per hostname. After deployment, explicitly prove organizer login, moderator actions, anonymous guest wait and admission, UDP bridge media, and TURN/TLS media on a UDP-blocked client. Use at least three browsers across independent networks and check actual WebRTC ICE candidates. Join from Fedora and verify a short recording before the meetup. Before `just down rehearsal --apply`, close the meeting and verify the recording and its backup.

For forgotten resources, run `just status` periodically from the controller. On an unattended runner, supply a dedicated read-only `HCLOUD_TOKEN` through its secret store and run `python3 scripts/meetup.py status`. In either case, alert on nonzero exit. It checks project servers, firewalls and event-tagged Primary IPs for overdue expiry labels. If teardown reports a remaining Primary IP, inspect it in Console. No optional volumes, snapshots, backups or recorder are allocated by this version.

If the event manifest is lost, reconcile IDs in Hetzner Console and verify ownership in Cloudflare before resuming automation. Preserve the production ACME directory independently of event state. Review Ansible, the live API responses and the meeting client checks in the first authorized rehearsal before relying on this for an event.
