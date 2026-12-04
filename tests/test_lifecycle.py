import importlib.util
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
        server, action = meetup.create_server(client, config, self.name, self.labels, {"id": 20})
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
            meetup.create_server(client, config, self.name, self.labels, {"id": 20})
        self.assertEqual(client.request.call_count, 1)
