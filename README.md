# Ephemeral Meetup Server

Ansible deploys a pinned Jitsi Meet stack on an event VM. A local runner reconciles the VM, firewall, certificates and Cloudflare records. Organizer accounts are seeded into an event-local Keycloak realm. Guests use the event URL from Guild and wait for an organizer to open the conference. The Fedora workstation records with OBS.

See [REQUIREMENTS.md](REQUIREMENTS.md) for scope, pricing, and the full rehearsal criteria.

## Installation

Follow [INSTALL.md](INSTALL.md) on the Manjaro controller before your first rehearsal. The guide covers controller tools, private configuration, provider credentials, Tailscale, the Certbot staging test and Ansible Vault.

## Publish the Guild meeting link

Choose a fresh, hard-to-guess room name before provisioning. Combine it with the meeting hostname, for example `https://exmtl.cheapstack.org/elixir-december-83f1c2a9`. Paste the full URL into the Guild event's **Online** meeting link field. Guild can display it after RSVP while the server is offline.

Once `just up` completes, open that same URL and sign in as an organizer to start the room. Guests who reach Jitsi before the organizer opens the room wait for the host. The room name in the URL is independent of the event ID used by `just up`.

## Bring up and tear down

Use a fresh event ID and future expiry timestamp with an explicit UTC offset:

```sh
just up rehearsal YYYY-MM-DDTHH:MM:SS-05:00
just status
just down rehearsal
just down rehearsal --apply
```

For an independently verified first SSH connection, use `just allocate EVENT EXPIRY` instead of the initial `just up`. It creates the billable VM and prints the tailnet IP and known-hosts file path. Get the VM's SSH public host key through Hetzner Console, add a known-hosts line for that tailnet IP, then run `just up EVENT`. A direct `just up` accepts the first host key it sees for a new event and rejects later changes.

Re-run `just up rehearsal` after a recoverable interruption, ideally before hosting begins. Keep one controller per hostname. After deployment, explicitly prove organizer login, moderator actions, anonymous guest wait and admission, UDP bridge media, and TURN/TLS media on a UDP-blocked client. Use at least three browsers across independent networks and check actual WebRTC ICE candidates. Join from Fedora and verify a short recording before the meetup. Before `just down rehearsal --apply`, close the meeting and verify the recording and its backup.

For forgotten resources, run `just status` periodically from the controller. On an unattended runner, supply a dedicated read-only `HCLOUD_TOKEN` through its secret store and run `python3 scripts/meetup.py status`. In either case, alert on nonzero exit. It checks project servers, firewalls and event-tagged Primary IPs for overdue expiry labels. If teardown reports a remaining Primary IP, inspect it in Console. No optional volumes, snapshots, backups or recorder are allocated by this version.

If the event manifest is lost, reconcile IDs in Hetzner Console and verify ownership in Cloudflare before resuming automation. Preserve the production ACME directory independently of event state. Review Ansible, the live API responses and the meeting client checks in the first authorized rehearsal before relying on this for an event.
