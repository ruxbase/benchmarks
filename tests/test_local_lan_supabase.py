"""TDD for the LOCAL_BARE_METAL_LAN Supabase profile: pinned override, envelope and Auth users.

The override is generated from the locked image digests. Verification reads the rendered
compose model, so containment and limits are checked on the model compose will actually run.
"""

import unittest
from unittest import mock

import local_lan_supabase as sb

GATEWAY_PORT = 18080


def model_for(services):
    return {"services": services}


def service(image, cpus=0.25, mem_mib=128, *, ports=None, memswap=None):
    mem = mem_mib * 1024 * 1024
    entry = {"image": image, "cpus": cpus, "mem_limit": mem,
             "memswap_limit": mem if memswap is None else memswap}
    if ports is not None:
        entry["ports"] = ports
    return entry


class OverrideTests(unittest.TestCase):
    def test_every_service_is_pinned_to_its_locked_digest(self):
        text = sb.render_override(gateway_port=GATEWAY_PORT)
        for name, ref in sb.SERVICE_IMAGES.items():
            with self.subTest(service=name):
                self.assertIn(f"image: \"{sb.pinned_ref(ref)}\"", text)

    def test_service_images_are_exactly_the_locked_supabase_images(self):
        locked = {entry["ref"] for entry in sb.locked_images()}
        self.assertEqual(set(sb.SERVICE_IMAGES.values()), locked)
        self.assertEqual(len(locked), 11)

    def test_only_the_gateway_is_published_and_only_on_loopback(self):
        text = sb.render_override(gateway_port=GATEWAY_PORT)
        self.assertIn(f"\"127.0.0.1:{GATEWAY_PORT}:8000\"", text)
        self.assertIn("ports: !reset []", text)
        self.assertNotIn("0.0.0.0", text)

    def test_zero_swap_and_limits_fit_the_shared_envelope(self):
        cpus = sum(limit[0] for limit in sb.LIMITS.values())
        mem_mib = sum(limit[1] for limit in sb.LIMITS.values())
        self.assertLessEqual(cpus, 5)
        self.assertLessEqual(mem_mib, 6 * 1024)
        self.assertEqual(set(sb.LIMITS), set(sb.SERVICE_IMAGES))


class ModelCheckTests(unittest.TestCase):
    def _valid_model(self):
        services = {name: service(sb.pinned_ref(ref), *sb.LIMITS[name]) for name, ref in sb.SERVICE_IMAGES.items()}
        services["api-gw"]["ports"] = [{"host_ip": "127.0.0.1", "published": str(GATEWAY_PORT), "target": 8000}]
        services["db"]["ports"] = []
        return model_for(services)

    def test_valid_model_passes_and_reports_the_totals(self):
        summary = sb.check_model(self._valid_model(), gateway_port=GATEWAY_PORT)
        self.assertLessEqual(summary["cpus"], 5)
        self.assertEqual(summary["services"], 11)

    def test_string_numbers_from_compose_config_are_accepted(self):
        model = self._valid_model()
        for svc in model["services"].values():
            svc["mem_limit"] = str(svc["mem_limit"])
            svc["memswap_limit"] = str(svc["memswap_limit"])
        summary = sb.check_model(model, gateway_port=GATEWAY_PORT)
        self.assertEqual(summary["services"], 11)

    def test_a_wildcard_published_port_is_refused(self):
        model = self._valid_model()
        model["services"]["api-gw"]["ports"] = [{"host_ip": "0.0.0.0", "published": str(GATEWAY_PORT), "target": 8000}]
        with self.assertRaises(ValueError):
            sb.check_model(model, gateway_port=GATEWAY_PORT)

    def test_swap_allowed_by_the_model_is_refused(self):
        model = self._valid_model()
        model["services"]["rest"]["memswap_limit"] = model["services"]["rest"]["mem_limit"] * 2
        with self.assertRaises(ValueError):
            sb.check_model(model, gateway_port=GATEWAY_PORT)

    def test_a_service_running_an_unpinned_image_is_refused(self):
        model = self._valid_model()
        model["services"]["auth"]["image"] = "supabase/gotrue:latest"
        with self.assertRaises(ValueError):
            sb.check_model(model, gateway_port=GATEWAY_PORT)


class AuthUserTests(unittest.TestCase):
    USERS = {f"u{i:016d}": {"email": f"bench{i:03d}@example.invalid"} for i in range(3)}

    def _post(self, status_by_email=None, ids=None):
        calls = []

        def post(path, body, headers):
            calls.append((path, body, headers))
            index = len(calls) - 1
            if status_by_email and body["email"] in status_by_email:
                return status_by_email[body["email"]], {"msg": "rejected"}
            identifier = (ids or {}).get(body["email"], f"00000000-0000-4000-8000-{index:012d}")
            return 200, {"id": identifier, "email": body["email"]}

        return post, calls

    def test_creates_confirmed_users_and_maps_each_canonical_id_once(self):
        post, calls = self._post()
        mapping, credentials = sb.create_auth_users(self.USERS, post, service_key="svc")
        self.assertEqual(set(mapping), set(self.USERS))
        self.assertEqual(len(set(mapping.values())), len(self.USERS))
        for _, body, headers in calls:
            self.assertTrue(body["email_confirm"])
            self.assertEqual(headers["Authorization"], "Bearer svc")
        self.assertEqual(len({c["password"] for c in credentials.values()}), len(self.USERS))

    def test_a_rejected_creation_fails_closed_without_reusing_an_account(self):
        post, _ = self._post(status_by_email={"bench001@example.invalid": 422})
        with self.assertRaises(ValueError):
            sb.create_auth_users(self.USERS, post, service_key="svc")

    def test_duplicate_auth_identifiers_are_refused(self):
        post, _ = self._post(ids={"bench000@example.invalid": "00000000-0000-4000-8000-000000000001",
                                  "bench001@example.invalid": "00000000-0000-4000-8000-000000000001"})
        with self.assertRaises(ValueError):
            sb.create_auth_users(self.USERS, post, service_key="svc")


class PrivateFileTests(unittest.TestCase):
    def test_private_json_is_created_exclusively_with_owner_only_mode(self):
        import os
        import stat
        import tempfile

        with tempfile.TemporaryDirectory() as root:
            path = os.path.join(root, "users.local.json")
            sb.write_private_json(path, {"a": 1})
            self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with self.assertRaises(FileExistsError):
                sb.write_private_json(path, {"a": 2})

    def test_env_value_is_read_without_exposing_other_keys(self):
        text = "POSTGRES_PASSWORD=p1\nSERVICE_ROLE_KEY=svc.key.value\n# COMMENT=x\n"
        self.assertEqual(sb.env_value(text, "SERVICE_ROLE_KEY"), "svc.key.value")
        with self.assertRaises(ValueError):
            sb.env_value(text, "MISSING")


if __name__ == "__main__":
    unittest.main()
