# Add OVHcloud Public Cloud

Use this guide to add OVHcloud alongside Hetzner. Keep the shared Cloudflare, Tailscale, SSH private key, Certbot and Ansible Vault setup from [INSTALL.md](INSTALL.md). Review the Canadian Control Panel quote before allocating a VM. Choose hourly Public Cloud and a Basic IP on `Ext-Net`. There is no need for a monthly VPS, Floating IP, Additional IP, gateway, or separate boot volume. [OVHcloud billing](https://docs.ovhcloud.com/en/guides/public-cloud/cross-functional/analyze-billing) · [Public IP types](https://docs.ovhcloud.com/en/guides/public-cloud/network-services/additional-ip-vs-floating-ip)

## 1. Create the project credentials

1. Open or create a dedicated **OVHcloud Public Cloud** project in your Canadian account. Under **Project Management → Users**, create a project-scoped OpenStack user with permission to manage compute and read networks, security groups, ports and images. Use an authorized setup identity to create the security group and key pair if your automation user cannot.
2. Download the user's OpenStack RC file for the intended Beauharnois region. It contains the endpoint and OpenStack settings for your account. Use the region shown there, for example `BHS5` if your project offers the intended flavors there. The **OpenStack project ID** comes from `OS_PROJECT_ID` or, in older-format RC files, `OS_TENANT_ID`. It may differ from the Public Cloud service identifier shown elsewhere in the console. [OVH OpenStack environment setup](https://docs.ovhcloud.com/en/guides/public-cloud/cross-functional/compute-set-openstack-environment-variables)
3. Make sure `uv` is on your PATH. The OVH recipes use it to install and cache the pinned OpenStack SDK automatically. The first run needs internet access. Keep `ansible-playbook` and the other controller programs from [INSTALL.md](INSTALL.md) available on PATH.

   For occasional manual OpenStack CLI commands, use `uvx --from python-openstackclient openstack`. The meetup recipes use the SDK and do not require the CLI.

## 2. Configure the named OpenStack cloud and key

Put the cloud settings in `~/.config/openstack/clouds.yaml`, outside Git. Use the values from the downloaded RC file, including the domain settings if your account provides them. The following example uses a project ID and the usual OVH user domain, `Default`. If your RC file specifies a different `OS_USER_DOMAIN_NAME`, use that value. A shell expression such as `${OS_USER_DOMAIN_NAME:-"Default"}` means to use `Default` when the variable is unset. Enter the literal domain name in YAML:

```yaml
clouds:
  meetup-ovh:
    auth_type: v3password
    auth:
      auth_url: "COPY_OS_AUTH_URL"
      project_id: "COPY_OPENSTACK_PROJECT_ID"
      username: "COPY_OS_USERNAME"
      user_domain_name: "Default"
    region_name: "COPY_OS_REGION_NAME"
    identity_api_version: 3
```

In **1Password → Developer → Environments → MeetupServer**, add `OVH_OPENSTACK_PASSWORD` with the OpenStack user's password. The OVH runner supplies it to the configured OpenStack cloud. Keep `CLOUDFLARE_DNS_TOKEN` and `TAILSCALE_AUTH_KEY` in that same Environment. OVH commands do not use `HCLOUD_TOKEN`. If you use the vault-reference workflow, add an `OVH_OPENSTACK_PASSWORD="op://Meetup/OVH OpenStack/password"` line to your ignored `.env.1password`, substituting your actual reference. [OpenStack SDK configuration](https://docs.openstack.org/openstacksdk/latest/user/config/configuration.html)

You can instead put the password in a private, mode-`0600` `~/.config/openstack/secure.yaml` under `clouds.meetup-ovh.auth.password`. This is useful for CLI or unattended access with its own project-scoped credentials. The runner uses this SDK configuration when it receives no password override.

Import the same **public** key `~/.ssh/meetup.pub` as `meetup-controller` using the OpenStack user the runner will use. OpenStack key pairs are associated with the user, so check that this user can list the key in the chosen region. The OVH profile uses its OpenStack key-pair name. The Hetzner numeric SSH key ID applies only to Hetzner.

The link from the OVHcloud Console signs you into Horizon with an SSO identity. To import the key through the web interface, open the direct Horizon login page in a private window and sign in with the OpenStack username and password configured for the runner. Then select your region and open **Project → Compute → Key Pairs**. [OVHcloud Horizon sign-in](https://docs.ovhcloud.com/en/guides/public-cloud/cross-functional/introducing-horizon)

If the runner reports a missing key pair, list the keys visible to the automation user. Replace the Environment ID, cloud name, or region if yours differs:

```sh
op run --environment 'PASTE_ENVIRONMENT_ID' -- sh -c '
  export OS_PASSWORD="$OVH_OPENSTACK_PASSWORD"
  exec uvx --from python-openstackclient openstack \
    --os-cloud meetup-ovh --os-region-name BHS5 keypair list
'
```

If the expected key name is absent, import it with the same credentials:

```sh
op run --environment 'PASTE_ENVIRONMENT_ID' -- sh -c '
  export OS_PASSWORD="$OVH_OPENSTACK_PASSWORD"
  exec uvx --from python-openstackclient openstack \
    --os-cloud meetup-ovh --os-region-name BHS5 keypair create \
    --public-key "$HOME/.ssh/meetup.pub" meetup-controller
'
```

Retry the same event after importing the exact saved key-pair name. Changing `meetup.json` alone does not change a profile already saved in the event manifest.

## 3. Choose the image and firewall

1. In that region, find the available x86-64 **Debian 13** cloud image and copy its ID. Check its default SSH username, usually `debian`, and confirm the image supports passwordless sudo for that user. Select a region where your intended flavor and image are both offered.
2. In **Horizon → Project → Network → Security Groups**, choose one of these modes and copy the selected group's ID into `ovh.security_group_id`:
   - **Provider firewall (default).** Use a dedicated group. Keep outbound access. Its only inbound rules must be IPv4 TCP `443` and IPv4 UDP `10000`, each from `0.0.0.0/0`.
   - **VM firewall.** If your dedicated project cannot create rules and its `default` group already allows ingress, use that group's ID and set `"firewall_mode": "host"` in the `ovh` section of `meetup.json`. The runner verifies that the selected port has that project's `default` group. It leaves the group rules as configured.

   In VM-firewall mode, cloud-init pauses SSH early, installs UFW and an nftables guard, then resumes SSH and enrolls the VM in Tailscale. The guard filters public ingress before Docker can redirect it. It accepts IPv4 TCP `443` and UDP `10000`, plus replies and network control traffic. SSH is allowed over Tailscale. There can still be a first-boot window before cloud-init runs. The runner verifies UFW and the guard and probes public IPv4 TCP `22` before publishing DNS. [OVH security groups](https://docs.ovhcloud.com/en/guides/public-cloud/compute/setup-security-group) · [Docker and UFW](https://docs.docker.com/engine/network/packet-filtering-firewalls/#docker-and-ufw)

3. Check current flavor prices, including separately billed public IPv4 and any local storage. Because this uses OpenStack create for hourly instances, confirm the first allocation appears as hourly in your OVH project and check the charges after deletion. [Canadian pricing](https://www.ovhcloud.com/en-ca/public-cloud/prices/)

## 4. Add your profiles to meetup.json

Copy the top-level `ovh` and `profiles` sections from [meetup.example.json](meetup.example.json) into your existing private `meetup.json`. Keep your existing common settings. Fill these fields in `ovh`:

| Setting | Value |
| --- | --- |
| `cloud` | Named OpenStack cloud in `clouds.yaml`, for example `meetup-ovh`. |
| `project_id`, `region` | OpenStack project ID and region from the RC file. |
| `image` | Debian 13 image ID. |
| `key_name` | Imported OpenStack SSH key-pair name. |
| `network` | `Ext-Net` or its network ID in that region. |
| `security_group_id` | ID of the strict group, or the project’s `default` group in VM-firewall mode. |
| `firewall_mode` | `security_group` (default) or `host` (UFW and an nftables guard on the VM). |
| `ssh_user` | Cloud image login with passwordless sudo, usually `debian`. |

The sample defines `ovh-light` (d2-4), `ovh-standard` (d2-8), `ovh-peak` (b3-32), and `hetzner-standard`. A profile can override an OVH setting, such as region, only when the associated image, key and security group work in that region. Start with `ovh-standard` for the first rehearsal. Try `ovh-light` after the 12-person profile is validated. Validate the 49-person peak separately before depending on a particular flavor.

Use the profile name as the third argument when creating an event. Set the optional `default_profile` in `meetup.json` if you want a particular profile selected automatically. With no default or explicit choice, the legacy Hetzner `plans` configuration still works.

## 5. Rehearse bring-up and teardown

Use a future expiry after the rehearsal and cleanup window:

```sh
just up ovh-rehearsal YYYY-MM-DDTHH:MM:SS-05:00 ovh-standard
just logs prosody
just down ovh-rehearsal
just down ovh-rehearsal --apply
```

For an independently verified SSH host key, start with `just allocate EVENT EXPIRY ovh-standard`, follow the known-hosts procedure in the README, then run `just up EVENT`. Retries and teardown use the original profile recorded in `.state/event.json`. Tear down the current event before choosing another profile. A capacity error requires an explicit decision before switching providers or sizes. Public DNS, certificates, organizer credentials, and Guild and OBS workflows are shared with Hetzner.

Verify organizer and guest joins, direct UDP, TURN with outbound UDP blocked, and cleanup in the OVH console. In VM-firewall mode, also check public SSH over both address families if the VM has public IPv6. Reboot the rehearsal VM once to confirm the firewall persists. Check that both the instance and Basic IP are released. The setup security group and imported public key remain available for the next event. If the public port remains after server deletion, the runner reports its ID and retains the manifest. Check the port and billing in the console before retrying teardown.

For an expiry check, run `just status-ovh ovh-standard` with your named cloud configured. To use a separate monitoring credential, set `status_cloud` in the OVH settings to its named OpenStack cloud, and use private SDK configuration or supply `OVH_STATUS_PASSWORD` from its secret store. The command lists managed OVH servers in the selected region. Check public IP and storage consumption in the OVH console, especially after the first teardown.
