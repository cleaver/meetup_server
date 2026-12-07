import importlib.util
from io import BytesIO, StringIO
import json
import socket
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

spec = importlib.util.spec_from_file_location(
    "meetup", Path(__file__).resolve().parents[1] / "scripts" / "meetup.py"
)
meetup = importlib.util.module_from_spec(spec)
spec.loader.exec_module(meetup)


class LifecycleTest(unittest.TestCase):
    hostname = "meet.example.com"
    ip = "192.0.2.44"
    name = "meetup-rehearsal"
    labels = {"managed-by": "meetup-server", "event": "rehearsal"}

    def test_dns_refuses_to_delete_other_event_record(self):
        client = Mock()
        client.request.return_value = [{
            "id": "other", "name": self.hostname, "type": "A",
            "content": self.ip, "comment": "meetup-server: other",
        }]
        with self.assertRaisesRegex(RuntimeError, "outside this event"):
            meetup.manage_dns(client, "zone", self.hostname, self.name, self.ip, remove=True)
        self.assertEqual(client.request.call_count, 1)

    def test_dns_preserves_existing_exact_record(self):
        client = Mock()
        client.request.return_value = [{
            "id": "event-dns", "name": self.hostname, "type": "A",
            "content": self.ip, "comment": f"meetup-server: {self.name}",
            "proxied": False, "ttl": 60,
        }]
        changed = meetup.manage_dns(client, "zone", self.hostname, self.name, self.ip)
        self.assertFalse(changed)
        self.assertEqual(client.request.call_count, 1)

    def test_discovers_owned_resources_and_rejects_name_collision(self):
        client = Mock()
        client.resources.return_value = [{"name": self.name, "labels": {}, "id": 1}]
        with self.assertRaisesRegex(RuntimeError, "Ownership check failed"):
            meetup.by_name(client, "servers", self.name, self.labels)

    def test_manifest_keeps_original_id_after_conflict(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(meetup, "STATE", Path(tmp)):
            manifest = {"server_id": 1}
            meetup.save_manifest(manifest)
            with self.assertRaisesRegex(RuntimeError, "does not match"):
                meetup.remember_id(manifest, "server_id", {"id": 2})
            self.assertEqual(meetup.read_manifest(), {"server_id": 1})

    def test_firewall_cannot_be_changed_if_attached_to_another_host(self):
        firewall = {"applied_to": [{"type": "server", "server": {"id": 5}}]}
        with self.assertRaisesRegex(RuntimeError, "outside this event"):
            meetup.verify_firewall_scope(firewall, 1)

    def test_capacity_fallback_uses_next_approved_plan(self):
        client = Mock()
        client.resources.return_value = []
        client.request.side_effect = [
            meetup.APIError("POST", "/servers", 503, "resource_unavailable"),
            {"server": {"id": 10}},
        ]
        config = {"ssh_key_id": 15, "plans": [
            {"location": "ash", "type": "cpx31"},
            {"location": "hil", "type": "cpx31"},
        ]}
        server, action = meetup.create_server(client, config, self.name, self.labels, {"id": 20}, "#cloud-config")
        self.assertEqual(server["id"], 10)
        self.assertIsNone(action)
        requests = [call.args[2] for call in client.request.call_args_list]
        self.assertEqual([request["location"] for request in requests], ["ash", "hil"])
        self.assertEqual(requests[-1]["firewalls"], [{"firewall": 20}])

    def test_no_capacity_fallback_after_ambiguous_request(self):
        client = Mock()
        client.request.side_effect = TimeoutError()
        config = {"ssh_key_id": 15, "plans": [
            {"location": "ash", "type": "cpx31"},
            {"location": "hil", "type": "cpx31"},
        ]}
        with self.assertRaises(TimeoutError):
            meetup.create_server(client, config, self.name, self.labels, {"id": 20}, "#cloud-config")
        self.assertEqual(client.request.call_count, 1)

    def test_tailnet_bootstrap_keeps_auth_key_out_of_command(self):
        key = "tskey-auth-placeholder"
        raw = meetup.tailscale_bootstrap(self.name, key)
        header, payload = raw.split("\n", 1)
        self.assertEqual(header, "#cloud-config")
        config = json.loads(payload)
        self.assertEqual(config["write_files"][0]["content"], key)
        self.assertNotIn(key, str(config["runcmd"]))

    def test_tailnet_address_requires_tag_and_preserves_identity(self):
        peer = {"HostName": self.name, "ID": "node-id", "Online": True,
                "Tags": ["tag:meetup"], "TailscaleIPs": ["fd7a:115c:a1e0::1", "100.64.1.2"]}
        status = {"Peer": {"public-key": peer}}
        manifest = {"tailnet_name": self.name}
        self.assertEqual(meetup.tailnet_address(status, manifest, "tag:meetup"),
                         ("100.64.1.2", "node-id"))
        with self.assertRaisesRegex(RuntimeError, "missing"):
            meetup.tailnet_address(status, manifest, "tag:other")
        manifest["tailnet_id"] = "different-node-id"
        with self.assertRaisesRegex(RuntimeError, "identity changed"):
            meetup.tailnet_address(status, manifest, "tag:meetup")

    def test_cloud_firewall_excludes_public_ssh(self):
        client = Mock()
        client.resources.return_value = []
        client.request.return_value = {"firewall": {"id": 1, "rules": [], "applied_to": []},
                                       "actions": []}
        with patch.object(meetup, "save_manifest"):
            meetup.reconcile_firewall(client, self.name, self.labels, {}, None)
        rules = client.request.call_args_list[0].args[2]["rules"]
        self.assertEqual({(rule["protocol"], rule["port"]) for rule in rules},
                         {("tcp", "443"), ("udp", "10000")})


    def test_public_dns_verification_ignores_stale_local_dns(self):
        data = {"Status": 0, "Answer": [{"type": 1, "data": self.ip}]}
        with (patch.object(meetup, "urlopen", return_value=BytesIO(json.dumps(data).encode())),
              patch.object(socket, "getaddrinfo", side_effect=socket.gaierror(-5, "No address")),
              patch("sys.stderr", new_callable=StringIO) as warnings):
            meetup.check_public_dns([self.hostname], self.ip)
            meetup.warn_local_dns([self.hostname], self.ip)
        self.assertIn("Local DNS has not caught up", warnings.getvalue())

    def test_public_dns_rejects_missing_address(self):
        with patch.object(meetup, "urlopen", return_value=BytesIO(b'{"Status": 0}')):
            with self.assertRaisesRegex(RuntimeError, "public DNS returned no A record"):
                meetup.check_public_dns([self.hostname], self.ip)
