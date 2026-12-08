"""OVH Public Cloud operations through the OpenStack SDK."""
import base64
import ipaddress
import os
import time

LABEL = "meetup-server"
PUBLIC_RULES = {("IPv4", "tcp", 443, "0.0.0.0/0"), ("IPv4", "udp", 10000, "0.0.0.0/0")}


def connect(profile, *, monitoring=False):
    try:
        import openstack
    except ImportError:
        raise RuntimeError("Install openstacksdk in the controller's Python environment. See OVH.md.") from None
    try:
        cloud = profile.get("status_cloud", profile["cloud"]) if monitoring else profile["cloud"]
        password = os.environ.get("OVH_STATUS_PASSWORD" if monitoring else "OVH_OPENSTACK_PASSWORD")
        overrides = {"password": password} if password else {}
        connection = openstack.connect(cloud=cloud, region_name=profile["region"], **overrides)
        if connection.current_project_id != profile["project_id"]:
            raise RuntimeError("OpenStack credentials do not match the configured OVH project ID")
        return connection
    except RuntimeError:
        raise
    except Exception:
        raise RuntimeError("Could not authenticate to the configured OVH OpenStack cloud and region") from None


def find_event(connection, name, labels, manifest):
    matches = [server for server in connection.compute.servers(name=name) if server.name == name]
    if len(matches) > 1:
        raise RuntimeError(f"Ambiguous OVH server name: {name}")
    if not matches:
        return None
    server = matches[0]
    if (any((server.metadata or {}).get(key) != value for key, value in labels.items())
            or server.id != manifest.get("server_id", server.id)):
        raise RuntimeError(f"Ownership check failed for OVH server {name}")
    return server


def validate_network(connection, profile):
    network = connection.network.find_network(profile["network"], ignore_missing=False)
    group = connection.network.get_security_group(profile["security_group_id"])
    if group.project_id != profile["project_id"]:
        raise RuntimeError("OVH security group belongs to a different project")
    same_name = list(connection.network.security_groups(name=group.name))
    if len(same_name) != 1 or same_name[0].id != group.id:
        raise RuntimeError("Give the OVH meetup security group a unique name")
    if profile.get("firewall_mode") == "host":
        if group.name != "default":
            raise RuntimeError("OVH host firewall mode expects the dedicated project's default security group")
    else:
        ingress = set()
        for rule in connection.network.security_group_rules(security_group_id=group.id, direction="ingress"):
            if rule.port_range_min != rule.port_range_max or rule.remote_group_id or getattr(rule, "remote_address_group_id", None):
                raise RuntimeError("OVH meetup security group has unexpected inbound rules")
            ingress.add((rule.ether_type, rule.protocol, rule.port_range_min, rule.remote_ip_prefix))
        if ingress != PUBLIC_RULES:
            raise RuntimeError("OVH meetup security group must allow only IPv4 TCP 443 and UDP 10000 inbound")
    if not network.is_router_external:
        raise RuntimeError("OVH meetup profile must select the external public network")
    return network, group


def create_event(connection, profile, name, labels, user_data):
    network, group = validate_network(connection, profile)
    flavor = connection.compute.find_flavor(profile["flavor"], ignore_missing=False)
    image = connection.image.find_image(profile["image"], ignore_missing=False)
    keypair = connection.compute.find_keypair(profile["key_name"])
    if keypair is None:
        raise RuntimeError(
            f"OVH SSH key pair {profile['key_name']!r} is missing for cloud "
            f"{profile['cloud']!r} in {profile['region']}. "
            "Import the controller's public key as the OpenStack user for that cloud. See OVH.md."
        )
    print(f"Trying OVH {profile['region']} {flavor.name} (hourly)", flush=True)
    # Nova expects base64 user data. Keep the enrollment key out of subprocess arguments.
    return connection.compute.create_server(
        name=name, flavor_id=flavor.id, image_id=image.id, key_name=keypair.name,
        networks=[{"uuid": network.id}], security_groups=[{"name": group.name}],
        metadata=labels, user_data=base64.b64encode(user_data.encode()).decode(),
    )


def public_ports(connection, profile, server):
    network = connection.network.find_network(profile["network"], ignore_missing=False)
    return list(connection.network.ports(device_id=server.id, network_id=network.id))


def wait_for_address(connection, profile, server):
    server = connection.compute.wait_for_server(server, wait=240)
    _, group = validate_network(connection, profile)
    ports = public_ports(connection, profile, server)
    if len(ports) != 1:
        raise RuntimeError("Expected one OVH public port on the event VM")
    port = ports[0]
    if port.is_port_security_enabled is not True or set(port.security_group_ids or []) != {group.id}:
        raise RuntimeError("OVH public port does not enforce the expected security group")
    public = [ip for entry in port.fixed_ips
              if (ip := ipaddress.ip_address(entry["ip_address"])).version == 4 and ip.is_global]
    if len(public) != 1:
        raise RuntimeError("Expected one globally routable Basic IPv4 on the OVH public port")
    return str(public[0]), port.id


def delete_event(connection, server):
    connection.compute.delete_server(server, ignore_missing=True)
    connection.compute.wait_for_delete(server, wait=240, interval=5)


def verify_port_released(connection, port_id):
    for _ in range(12):
        if connection.network.find_port(port_id, ignore_missing=True) is None:
            return
        time.sleep(5)
    raise RuntimeError(f"OVH public port {port_id} remains after deletion. Inspect its Basic IP in the console.")


def event_resources(connection):
    for server in connection.compute.servers():
        if (server.metadata or {}).get("managed-by") == LABEL:
            yield {"id": server.id, "name": server.name, "labels": server.metadata}
