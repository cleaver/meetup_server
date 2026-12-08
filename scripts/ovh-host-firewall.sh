#!/bin/sh
# Runs as root from cloud-init, before tailnet enrollment and Docker installation.
set -eu

export DEBIAN_FRONTEND=noninteractive
apt-get install -y ufw nftables
interface="$(ip -4 route show default | awk 'NR == 1 {for (i=1; i<NF; i++) if ($i == "dev") print $(i+1)}')"
case "$interface" in
    ''|*[!a-zA-Z0-9_.:-]*) echo "Could not identify the public interface" >&2; exit 1 ;;
esac

# Filter at ingress before Docker translates the destination. Keep the guard in
# its own table so neither Docker nor UFW owns it.
cat > /etc/meetup-public.nft <<RULES
destroy table inet meetup_public
table inet meetup_public {
    chain ingress {
        type filter hook prerouting priority -110; policy accept;
        iifname "$interface" ct state established,related accept
        iifname "$interface" ip protocol icmp accept
        iifname "$interface" meta l4proto ipv6-icmp accept
        iifname "$interface" ip protocol udp udp sport 67 udp dport 68 accept
        iifname "$interface" meta nfproto ipv6 udp sport 547 udp dport 546 accept
        iifname "$interface" ip protocol tcp tcp dport 443 accept
        iifname "$interface" ip protocol udp udp dport 10000 accept
        iifname "$interface" counter drop
    }
}
RULES

cat > /etc/systemd/system/meetup-public-firewall.service <<'UNIT'
[Unit]
Description=Meetup public ingress firewall
DefaultDependencies=no
After=local-fs.target nftables.service ufw.service
Before=network-pre.target ssh.service ssh.socket docker.service shutdown.target
Wants=network-pre.target
Conflicts=shutdown.target

[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/sbin/nft -f /etc/meetup-public.nft

[Install]
WantedBy=multi-user.target
UNIT

/usr/sbin/nft -c -f /etc/meetup-public.nft
for service in ssh.service ssh.socket docker.service; do
    directory="/etc/systemd/system/$service.d"
    mkdir -p "$directory"
    cat > "$directory/meetup-firewall.conf" <<'UNIT'
[Unit]
Requires=meetup-public-firewall.service
After=meetup-public-firewall.service
UNIT
done
systemctl daemon-reload
systemctl enable --now meetup-public-firewall.service

# For services listening on the host. The nftables guard above also covers
# Docker's forwarded traffic and both public address families.
ufw default deny incoming
ufw default allow outgoing
ufw allow in on tailscale0 to any port 22 proto tcp
ufw allow in on "$interface" from 0.0.0.0/0 to any port 443 proto tcp
ufw allow in on "$interface" from 0.0.0.0/0 to any port 10000 proto udp
ufw --force enable
systemctl enable ufw.service
systemctl unmask --runtime ssh.service ssh.socket
systemctl start ssh.service
