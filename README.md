# Ephemeral Meetup Server

Ansible deploys a pinned Jitsi Meet stack on a Hetzner or OVHcloud Public Cloud event VM. A local runner reconciles the VM, firewall, certificates and Cloudflare records. Organizer accounts are seeded into an event-local Keycloak realm. Guests use the event URL from Guild and wait for an organizer to open the conference. The Fedora workstation records with OBS.

See [REQUIREMENTS.md](REQUIREMENTS.md) for scope, pricing, and the full rehearsal criteria.

## Installation

Follow [INSTALL.md](INSTALL.md) on the Manjaro controller before your first rehearsal. The guide covers controller tools, private configuration, Tailscale, the Certbot staging test and Ansible Vault. Follow [OVH.md](OVH.md) to add OVH credentials and profiles.

## Publish the Guild meeting link

Choose a fresh, hard-to-guess room name before provisioning. Combine it with the meeting hostname, for example `https://exmtl.cheapstack.org/elixir-december-83f1c2a9`. Paste the full URL into the Guild event's **Online** meeting link field. Guild can display it after RSVP while the server is offline.

Once `just up` completes, open that same URL and sign in as an organizer to start the room. Guests who reach Jitsi before the organizer opens the room wait for the host. The room name in the URL is independent of the event ID used by `just up`.

## Open the meeting

1. If the rehearsal VM is still running, close and tear down that event before starting a different one. Check that `TAILSCALE_AUTH_KEY` can enroll the new VM. Replace a used single-use key. A valid reusable key with **Ephemeral** enabled and the meetup tag can enroll another VM.
2. Bring up a new event early enough to troubleshoot. Choose an expiry after the planned meeting and cleanup window. Expiry drives monitoring and does not delete the VM.
3. Open the **full Guild room link** in your desktop browser. Set your display name in the preview, join, and use the host sign-in option when prompted. Use the organizer login from `vault.yml` that was seeded into Keycloak.
4. Open the same link in a second browser or on a phone on cellular data as a guest. Confirm the guest waits before the organizer opens the meeting and can enter afterward. Verify you have moderator controls. Test a spoken question, a screen share with readable code, and chat. Run the multi-client and TURN checks from [REQUIREMENTS.md](REQUIREMENTS.md#acceptance-and-rehearsal) before relying on the service for an event.
5. Join from Fedora with its microphone and camera off. Record a short test in OBS and play it back to check video and call audio. If organizer sign-in or guest admission still fails, use your agreed meeting fallback.

## Watch logs during a join attempt

On the Manjaro controller, run `just logs` in another terminal and retry the same room link. The command uses the event's saved SSH connection and needs no provider API token. Stop following with Ctrl-C.

| Command | What to look at |
| --- | --- |
| `just logs prosody` | Guest lobby, XMPP, and token verification. |
| `just logs keycloak` | Organizer sign-in and identity provider startup. |
| `just logs jicofo` or `just logs jvb` | Conference setup and media bridge. |
| `just logs nginx` or `just logs coturn` | Public listener or TURN service journal. |

Note the time, the exact browser message, and whether you were the organizer or guest. Redact tokens and personal data before sharing logs.

## Bring up and tear down

Use a fresh event ID and future expiry timestamp with an explicit UTC offset. Add a profile name as the third argument on the first run to choose a provider and size. Retries and teardown use the saved provider. For example:

```sh
just up rehearsal YYYY-MM-DDTHH:MM:SS-05:00 ovh-standard
just status-ovh ovh-standard
just down rehearsal
just down rehearsal --apply
```

For an independently verified first SSH connection, use `just allocate EVENT EXPIRY [PROFILE]` instead of the initial `just up`. It creates the billable VM and prints the tailnet IP and known-hosts file path. Get the VM's SSH public host key through Hetzner Console, add a known-hosts line for that tailnet IP, then run `just up EVENT`. A direct `just up` accepts the first host key it sees for a new event and rejects later changes.

If public DNS passes and the local DNS warning appears, your resolver may still have a cached answer from before the A records were published. Try the meeting link from a phone on cellular data or use a browser configured for Cloudflare Secure DNS. The 60-second A-record TTL applies after a resolver has seen the record. An earlier negative answer can have a longer TTL.

Re-run `just up rehearsal` after a recoverable interruption, ideally before hosting begins. Keep one controller per hostname. After deployment, explicitly prove organizer login, moderator actions, anonymous guest wait and admission, UDP bridge media, and TURN/TLS media on a UDP-blocked client. Use at least three browsers across independent networks and check actual WebRTC ICE candidates. Join from Fedora and verify a short recording before the meetup. Before `just down rehearsal --apply`, close the meeting and verify the recording and its backup.

For forgotten resources, run `just status` for Hetzner or `just status-ovh PROFILE` for OVH. The following read-only token instructions apply to Hetzner. See [OVH monitoring setup](OVH.md#5-rehearse-bring-up-and-teardown) for OVH. On an unattended runner, supply a dedicated read-only `HCLOUD_TOKEN` through its secret store and run `python3 scripts/meetup.py status`. In either case, alert on nonzero exit. It checks project servers, firewalls and event-tagged Primary IPs for overdue expiry labels. If teardown reports a remaining Primary IP or OVH public port, inspect it in the provider console. No optional volumes, snapshots, backups or recorder are allocated by this version.

If the event manifest is lost, reconcile IDs in the provider console and verify ownership in Cloudflare before resuming automation. Preserve the production ACME directory independently of event state. Review Ansible, the live API responses and the meeting client checks in the first authorized rehearsal before relying on this for an event.
