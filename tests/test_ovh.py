import base64
import importlib.util
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch


def load_script(name):
    path = Path(__file__).resolve().parents[1] / "scripts" / f"{name}.py"
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


meetup = load_script("meetup")
ovh = load_script("ovh_provider")


class ProviderProfilesTest(TestCase):
    def setUp(self):
        path = Path(__file__).resolve().parents[1] / "meetup.example.json"
        self.config = json.loads(path.read_text())
        self.config["ovh"].update(project_id="project", region="BHS5", image="image",
                                  security_group_id="group")

    def test_legacy_event_stays_on_hetzner_with_ovh_default(self):
        self.config["default_profile"] = "ovh-standard"
        profile = meetup.select_profile(self.config, None, {"event": "legacy"})
        self.assertEqual(profile["provider"], "hetzner")

    def test_saved_profile_retains_region_after_config_change(self):
        selected = meetup.select_profile(self.config, "ovh-light", None)
        self.config["ovh"]["region"] = "another-region"
        manifest = {"profile": selected, "profile_name": "ovh-light"}
        self.assertEqual(meetup.select_profile(self.config, None, manifest)["region"], "BHS5")
        with self.assertRaisesRegex(RuntimeError, "cannot change"):
            meetup.select_profile(self.config, "ovh-standard", manifest)

    def test_host_firewall_profile_enables_early_bootstrap(self):
        self.config["ovh"]["firewall_mode"] = "host"
        profile = meetup.select_profile(self.config, "ovh-standard", None)
        self.assertEqual(profile["firewall_mode"], "host")
        data = meetup.tailscale_bootstrap("example", "tskey-auth-test", host_firewall=True)
        cloud_config = json.loads(data.split("\n", 1)[1])
        self.assertFalse(cloud_config["ssh_pwauth"])
        self.assertIn("ssh.service", cloud_config["bootcmd"][0])
        script = cloud_config["runcmd"][0][2]
        self.assertLess(script.index("meetup-setup-firewall"), script.index("tailscale up"))
        bootstrap = cloud_config["write_files"][-1]["content"]
        subprocess.run(["sh", "-n"], input=bootstrap, text=True, check=True)
        self.assertIn("hook prerouting priority -110", bootstrap)
        self.assertIn("Requires=meetup-public-firewall.service", bootstrap)

    def test_ovh_down_preserves_existing_event_resources_on_dns_failure(self):
        api, cf = Mock(), Mock()
        labels = {"managed-by": "meetup-server"}
        manifest = {"profile": {}, "server_id": "server", "public_port_id": "port"}
        backend = Mock()
        backend.find_event.return_value = SimpleNamespace(id="server")
        backend.public_ports.return_value = [SimpleNamespace(id="port")]
        with (patch.object(meetup, "ovh_backend", return_value=backend),
              patch.object(meetup, "save_manifest"),
              patch.object(meetup, "withdraw_dns", side_effect=RuntimeError("DNS conflict"))):
            with self.assertRaisesRegex(RuntimeError, "DNS conflict"):
                meetup.down_ovh(api, cf, "event", labels, manifest, True)
        backend.delete_event.assert_not_called()


class OVHProviderTest(TestCase):
    def setUp(self):
        self.api = Mock()
        self.profile = {
            "project_id": "project", "region": "BHS5", "network": "Ext-Net",
            "flavor": "d2-8", "image": "debian-image", "key_name": "key",
            "security_group_id": "group",
        }
        self.group = SimpleNamespace(id="group", name="meetup-public", project_id="project")
        self.api.network.get_security_group.return_value = self.group
        self.api.network.security_groups.return_value = [self.group]
        self.api.network.find_network.return_value = SimpleNamespace(id="network", is_router_external=True)
        self.api.network.security_group_rules.return_value = [
            SimpleNamespace(ether_type="IPv4", protocol=protocol, port_range_min=port,
                            port_range_max=port, remote_ip_prefix="0.0.0.0/0",
                            remote_group_id=None, remote_address_group_id=None)
            for protocol, port in (("tcp", 443), ("udp", 10000))
        ]

    def test_create_uses_cloud_init_and_selected_flavor(self):
        self.api.compute.find_flavor.return_value = SimpleNamespace(id="flavor-id", name="d2-8")
        self.api.image.find_image.return_value = SimpleNamespace(id="image-id")
        self.api.compute.find_keypair.return_value = SimpleNamespace(name="key")
        labels = {"managed-by": "meetup-server", "event": "rehearsal"}
        ovh.create_event(self.api, self.profile, "event", labels, "#cloud-config\n")
        request = self.api.compute.create_server.call_args.kwargs
        self.assertEqual(request["flavor_id"], "flavor-id")
        self.assertEqual(request["networks"], [{"uuid": "network"}])
        self.assertEqual(request["security_groups"], [{"name": "meetup-public"}])
        self.assertEqual(request["metadata"], labels)
        self.assertEqual(base64.b64decode(request["user_data"]), b"#cloud-config\n")
        self.assertNotIn("block_device_mapping_v2", request)

    def test_creation_rejects_public_ssh(self):
        self.api.network.security_group_rules.return_value[0].port_range_min = 22
        self.api.network.security_group_rules.return_value[0].port_range_max = 22
        with self.assertRaisesRegex(RuntimeError, "only IPv4 TCP 443"):
            ovh.create_event(self.api, self.profile, "event", {}, "")
        self.api.compute.create_server.assert_not_called()

    def test_host_firewall_mode_accepts_only_the_configured_default_group(self):
        self.profile["firewall_mode"] = "host"
        self.group.name = "default"
        ovh.validate_network(self.api, self.profile)
        self.api.network.security_group_rules.assert_not_called()
        self.group.name = "meetup-public"
        with self.assertRaisesRegex(RuntimeError, "default security group"):
            ovh.validate_network(self.api, self.profile)

    def test_public_address_requires_applied_security_group(self):
        server = SimpleNamespace(id="server")
        self.api.compute.wait_for_server.return_value = server
        port = SimpleNamespace(id="port", is_port_security_enabled=True, security_group_ids=["group"],
                               fixed_ips=[{"ip_address": "1.1.1.1"}, {"ip_address": "2001:db8::1"}])
        self.api.network.ports.return_value = [port]
        self.assertEqual(ovh.wait_for_address(self.api, self.profile, server), ("1.1.1.1", "port"))
        port.security_group_ids.append("default")
        with self.assertRaisesRegex(RuntimeError, "does not enforce"):
            ovh.wait_for_address(self.api, self.profile, server)

    def test_find_event_rejects_unowned_name_collision(self):
        self.api.compute.servers.return_value = [SimpleNamespace(name="event", id="other", metadata={})]
        with self.assertRaisesRegex(RuntimeError, "Ownership check failed"):
            ovh.find_event(self.api, "event", {"managed-by": "meetup-server"}, {})
