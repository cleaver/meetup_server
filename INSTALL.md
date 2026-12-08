# Install the meetup controller

Work through these steps on the Manjaro machine that runs `just up`. The provider-specific example uses Hetzner. For OVH, use [OVH.md](OVH.md) in place of step 3 and the Hetzner-specific monitoring instructions in step 8. The Fedora recording workstation joins through the public Jitsi link. It needs a browser and an OBS profile with meeting-window video and call audio capture.

## 1. Check the controller tools

Install Python 3, just, uv, Ansible, the 1Password CLI (`op`), Tailscale, OpenSSH, curl and OpenSSL. Enable desktop app integration in 1Password and unlock the app. Connect the controller to your tailnet. Docker Compose 2.24.4 or later is needed for the local stack checks. [1Password CLI desktop integration](https://developer.1password.com/docs/cli/app-integration/)

From the repository directory, run:

```sh
just check
```

This runs the lifecycle tests, renders and validates the pinned upstream Compose configuration, and checks Ansible syntax. It fetches the public Jitsi release archive and uses no deployment credentials. Use `just smoke` if you want to boot the pinned containers and test local startup.

## 2. Create your private config and connect 1Password

From the repository directory, create `meetup.json` if absent. If you already have one, keep editing that copy.

```sh
(umask 077; test -e meetup.json || cp meetup.example.json meetup.json)
```

Keep these example settings or edit them now:

| Key in `meetup.json` | Value |
| --- | --- |
| `project_slug` | `elixir-meetup`, the short prefix for event resources. |
| `meetup_hostname`, `turn_hostname` | `exmtl.cheapstack.org` and `turn.exmtl.cheapstack.org`. |
| `plans` | Existing Hetzner fallback list when no profile is selected. The example tries Ashburn CPX31, Ashburn CPX41, then Hillsboro CPX31. |
| `profiles`, `default_profile` | Named provider and size choices. Set a default if desired or pass the name to `just up`. The OVH profiles use the shared `ovh` settings documented in [OVH.md](OVH.md). |

In 1Password, open **Developer → Environments → MeetupServer**. Use the three-dot menu to copy the **Environment ID**. Add it to your JSON as `"onepassword_environment_id": "PASTE_COPIED_ID_HERE"`. Keep valid JSON, including commas between fields. Over the next steps you'll add three entries to this Environment using **Add secret**. Put the token itself in the Value field. [1Password Environment CLI reference](https://www.1password.dev/cli/reference/commands/run)

The Environment is used by `just up`, `just allocate` and `just down`. Leave the ID field out only if you want to use regular vault-item references instead. The alternative files and their contents are listed in step 8.

## 3. Set up Hetzner and the SSH key

1. In Hetzner Console, create or open the dedicated meetup Cloud project.
2. If you don't already have a dedicated key, generate it on the controller:

   ```sh
   ssh-keygen -t ed25519 -f "$HOME/.ssh/meetup" -C "meetup controller"
   ```

3. Import the **public** file `~/.ssh/meetup.pub` into the Hetzner project. Keep the private file on the controller. In `meetup.json`, set `ssh_private_key` to `"~/.ssh/meetup"` if you used that path. For a passphrase-protected key, run `ssh-add "$HOME/.ssh/meetup"` in the same terminal you'll use for `just up`. If no agent is available, start one in that terminal with `eval "$(ssh-agent -s)"` and try again. Enter the SSH key passphrase when prompted. Ansible asks separately for the Vault password after SSH succeeds.
4. Create a project-scoped **read/write API token** and paste it into the 1Password Environment as `HCLOUD_TOKEN`. A separate read-only token is only needed for `just status` and is covered in step 8.
5. Copy the imported key's numeric ID into `ssh_key_id` in `meetup.json`, replacing the example `0`. If you need to look it up, install the Hetzner CLI (`hcloud`), then list the project's keys using your Environment:

   ```sh
   op run --environment 'PASTE_COPIED_ID_HERE' -- hcloud ssh-key list
   ```

   Match the key by its name and copy the number in its ID column. If you use vault-item references, set up `.env.1password` from step 8 and substitute `--env-file=.env.1password` for the Environment flag. [Hetzner Cloud API](https://docs.hetzner.cloud/reference/cloud)

## 4. Set up Cloudflare DNS for the event hostnames

1. Open the **cheapstack.org** zone in Cloudflare and copy its **Zone ID** into `cloudflare_zone_id` in `meetup.json`.
2. Create an API token scoped to **DNS Edit** for that zone. Add it to the 1Password Environment as `CLOUDFLARE_DNS_TOKEN`. The runner uses the Zone ID and token. Leave the account ID out of the config.
3. Check the two hostnames from step 2 in Cloudflare. For a fresh deployment, leave their address records absent. The runner creates the DNS-only A records at bring-up. If either hostname already has a record, resolve its ownership before running the deployment. [Cloudflare API tokens](https://developers.cloudflare.com/fundamentals/api/get-started/create-token/)

## 5. Set up Tailscale access

1. In your tailnet policy, define `tag:meetup` and allow your controller or organizer identity to connect to devices with that tag on **TCP 22**. Check existing grants since they are additive. Set `tailscale_tag` to `"tag:meetup"` in `meetup.json`. The event VM uses ordinary SSH over Tailscale with the key from step 3. [Tailscale grants](https://tailscale.com/docs/features/access-control/grants)
2. Confirm the controller is connected with `tailscale status`. No home public IP belongs in `meetup.json`; the VM's public firewall is for HTTPS and Jitsi media.
3. Immediately before allocating a new VM, generate a short-lived **single-use, ephemeral auth key** with `tag:meetup`. Pre-approve the key if device approval is enabled. Paste it into the 1Password Environment as `TAILSCALE_AUTH_KEY`. Generate a fresh key for each new VM. A retry against an existing VM uses its current enrollment. The one-time key goes into Hetzner cloud-init user data. [Tailscale auth keys](https://tailscale.com/docs/features/access-control/auth-keys) · [Ephemeral nodes](https://tailscale.com/docs/features/ephemeral-nodes)

## 6. Set up Certbot and test DNS-01

Install Certbot and its Cloudflare DNS plugin on the controller. Run `certbot plugins` and confirm that `dns-cloudflare` appears before continuing. Keep curl and OpenSSL installed for the runner's endpoint and certificate checks.

Set these fields in `meetup.json`:

| Key | Value |
| --- | --- |
| `acme_email` | Your monitored email address for the ACME account. |
| `acme_credentials` | `~/.config/meetup/cloudflare-acme.ini` unless you choose a different private path. |
| `acme_directory` | `~/.local/state/meetup-acme` unless you choose a different private directory. The runner manages the production `config/`, `work/` and `logs/` subdirectories. |

Create the INI file at the path in `acme_credentials`. With the default path, run:

```sh
mkdir -p "$HOME/.config/meetup"
(umask 077; touch "$HOME/.config/meetup/cloudflare-acme.ini")
chmod 600 "$HOME/.config/meetup/cloudflare-acme.ini"
```

Open the file in an editor and enter exactly one setting, replacing the placeholder with the actual token value:

```ini
dns_cloudflare_api_token = PASTE_CLOUDFLARE_DNS_EDIT_TOKEN_HERE
```

Use a dedicated Cloudflare token with DNS Edit scoped to `cheapstack.org`. You can reuse the token from step 4 if you prefer one token for both jobs. Keep this file outside Git. [Certbot Cloudflare plugin](https://certbot-dns-cloudflare.readthedocs.io/en/stable/)

After authorizing temporary ACME TXT records in the Cloudflare zone, run this staging test on the controller. Replace the email with the one in `acme_email` and adjust the credentials path or hostnames if you changed them.

```sh
acme_staging="$(mktemp -d)"
certbot certonly --staging --non-interactive --agree-tos \
  --email 'your-email@example.com' \
  --dns-cloudflare \
  --dns-cloudflare-credentials "$HOME/.config/meetup/cloudflare-acme.ini" \
  --dns-cloudflare-propagation-seconds 30 \
  --config-dir "$acme_staging/config" \
  --work-dir "$acme_staging/work" \
  --logs-dir "$acme_staging/logs" \
  --cert-name exmtl.cheapstack.org \
  -d exmtl.cheapstack.org -d turn.exmtl.cheapstack.org
```

A successful run issues a staging certificate for both names. It requires no VM or address records. When you run `just up`, the runner keeps the production certificate, private key and renewal state under `acme_directory`. Back up that directory encrypted and keep staging state separate. [Let's Encrypt staging](https://letsencrypt.org/docs/staging-environment/)

## 7. Create the encrypted organizer and service credentials

1. From the repository directory, create `vault.yml` if absent:

   ```sh
   (umask 077; test -e vault.yml || cp vault.example.yml vault.yml)
   ```

2. Run `openssl rand -hex 32` three times and put the three distinct results into `jicofo_password`, `jvb_password` and `turn_secret`, respectively. Under `organizers`, set your username and a strong password. Save the organizer login in 1Password for use in the browser.
3. Create an Ansible Vault unlock password in 1Password. Encrypt the populated file:

   ```sh
   ansible-vault encrypt vault.yml
   ```

   If the file is already encrypted, use `ansible-vault edit vault.yml` to update it. The runner prompts for the unlock password. Keep the encrypted file backed up and the unlock password in 1Password.

## 8. Set up optional status monitoring and vault-item references

For `just status`, create a separate **read-only** API token in the same Hetzner project. Save it as a regular 1Password vault item, for example the `token` field of `Hetzner API Read` in the `Meetup` vault. Copy `.env.1password-status.example` to `.env.1password-status` and edit its single line to match your item. Use a secret reference:

```dotenv
HCLOUD_TOKEN="op://Meetup/Hetzner API Read/token"
```

You can now run `just status` to verify read-only access. An empty result is expected for a dedicated project with no meetup resources.

If you configured the 1Password Environment in step 2, you can skip the two vault-reference files below. If you omitted the Environment ID, use these two Git-ignored files in the repository root. Copy their corresponding `.example` files and adjust references to match your regular 1Password vault items:

| File | Contents |
| --- | --- |
| `.env.1password` | `HCLOUD_TOKEN="op://Meetup/Hetzner API Write/token"` and `CLOUDFLARE_DNS_TOKEN="op://Meetup/Cloudflare DNS/token"`, one per line. |
| `.env.1password-tailscale` | `TAILSCALE_AUTH_KEY="op://Meetup/Tailscale Enrollment/auth_key"`. Update the item's value before each new VM. |

## 9. Check that you're ready for the first rehearsal

Confirm `meetup.json` contains your Zone ID, numeric SSH key ID, monitored ACME email and the intended hostnames. Check that your SSH private key, Certbot INI and encrypted `vault.yml` exist at their configured paths. Confirm staging issuance succeeded and that the controller is connected to Tailscale. The enrollment key should be fresh when you run the first allocation.

For the Hetzner Environment setup, verify that the variable names are available without displaying their values. Run this after adding a fresh enrollment key:

```sh
op run --environment 'PASTE_COPIED_ID_HERE' -- sh -c '
  test -n "$HCLOUD_TOKEN" &&
  test -n "$CLOUDFLARE_DNS_TOKEN" &&
  test -n "$TAILSCALE_AUTH_KEY" &&
  echo "All three provisioning variables are available"
'
```

Continue with [the event runbook](README.md#bring-up-and-tear-down) once ready to create paid resources and publish DNS. The runner creates a private `.state/` directory during use. Keep a protected backup of it because it holds the event's resource IDs and SSH known-hosts file.
