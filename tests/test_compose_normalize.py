import copy
import unittest
from unittest.mock import patch

import compose_normalize as cn
import platform_envelope as p

PROJECT = "rbbench-000000000003"
SECRET = "test-secret-value-not-real"


def original_model():
    return {"name": PROJECT, "services": {
        "postgres": {"image": "pg:v1", "cpus": 3, "mem_limit": 4096,
                     "environment": {"POSTGRES_USER": "bench_owner",
                                     "POSTGRES_PASSWORD": "${BENCH_DB_PASSWORD:?required}"},
                     "volumes": ["pgdata:/var/lib/postgresql"],
                     "command": ["postgres", "-c", "wal_level=logical"]},
        "app": {"image": "app:v1", "cpus": 2, "mem_limit": 2048,
                "environment": {"DATABASE_URL": "postgres://u:${BENCH_DB_PASSWORD:?required}@postgres:5432/ruxbase"},
                "depends_on": {"postgres": {"condition": "service_healthy"}},
                "ports": [{"target": 8090, "published": "18090", "host_ip": "127.0.0.1", "protocol": "tcp"}],
                "volumes": ["appdata:/app/ruxbase_data"]}},
        "volumes": {"pgdata": {}, "appdata": {}}}


def resolved(original, secret=SECRET):
    """What Compose 5.x resolves for the same model: secrets filled, defaults and long forms added."""
    model = copy.deepcopy(original)
    svcs = {}
    for name, svc in model["services"].items():
        r = copy.deepcopy(svc)
        r.pop("cpus", None)
        r.pop("mem_limit", None)
        r["cgroup_parent"] = p.PARENT
        r["networks"] = {"default": None}
        r["environment"] = {k: v.replace("${BENCH_DB_PASSWORD:?required}", secret) for k, v in svc.get("environment", {}).items()}
        r["volumes"] = [{"type": "volume", "source": s.split(":")[0], "target": s.split(":")[1], "volume": {}}
                        for s in svc.get("volumes", [])]
        if "depends_on" in svc:
            r["depends_on"] = {k: dict(v, required=True) for k, v in svc["depends_on"].items()}
        if "ports" in svc:
            r["ports"] = [dict(pt, mode="ingress") for pt in svc["ports"]]
        svcs[name] = r
    return {"name": PROJECT, "services": svcs,
            "networks": {"default": {"name": PROJECT + "_default", "ipam": {}}},
            "volumes": {"pgdata": {"name": PROJECT + "_pgdata"}, "appdata": {"name": PROJECT + "_appdata"}}}


class ComposeNormalizeTests(unittest.TestCase):
    def setUp(self):
        self.expected = patch.object(p, "expected_services", return_value={"app", "postgres"})
        self.expected.start()

    def tearDown(self):
        self.expected.stop()

    def test_real_shaped_resolved_model_passes_with_exact_resource_check(self):
        p.verify_model_normalized(original_model(), resolved(original_model()), "ruxbase")

    def test_error_messages_never_contain_the_secret(self):
        bad = resolved(original_model())
        bad["services"]["app"]["cgroup_parent"] = "elsewhere.slice"
        with self.assertRaises(ValueError) as ctx:
            p.verify_model_normalized(original_model(), bad, "ruxbase")
        self.assertNotIn(SECRET, str(ctx.exception))

    def test_refuses_resource_and_security_changes(self):
        cases = {
            "memory limit reintroduced": lambda m: m["services"]["app"].update(mem_limit=2048),
            "cgroup parent removed": lambda m: m["services"]["postgres"].pop("cgroup_parent"),
            "public bind address": lambda m: m["services"]["app"]["ports"][0].update(host_ip="0.0.0.0"),
            "command changed": lambda m: m["services"]["postgres"].update(command=["postgres"]),
            "image changed": lambda m: m["services"]["app"].update(image="other:v2"),
            "healthy-gate removed": lambda m: m["services"]["app"]["depends_on"]["postgres"].update(condition="service_started"),
            "extra environment": lambda m: m["services"]["app"]["environment"].update(EXTRA="1"),
            "database host changed": lambda m: m["services"]["app"]["environment"].update(
                DATABASE_URL="postgres://u:" + SECRET + "@evil:5432/ruxbase"),
            "volume source changed": lambda m: m["services"]["app"]["volumes"][0].update(source="other"),
            "default network renamed": lambda m: m["networks"]["default"].update(name="someone_else_default"),
            "volume name not project-scoped": lambda m: m["volumes"]["pgdata"].update(name="pgdata"),
        }
        for label, mutate in cases.items():
            with self.subTest(change=label):
                bad = resolved(original_model())
                mutate(bad)
                with self.assertRaises(ValueError):
                    p.verify_model_normalized(original_model(), bad, "ruxbase")

    def test_secret_must_be_non_empty_and_only_in_placeholder_position(self):
        for secret in ("", ):
            with self.subTest(secret=repr(secret)):
                with self.assertRaises(ValueError):
                    p.verify_model_normalized(original_model(), resolved(original_model(), secret=secret), "ruxbase")

    def test_unexpected_default_network_shape_is_refused(self):
        bad = resolved(original_model())
        bad["networks"]["default"]["driver"] = "bridge"
        with self.assertRaises(ValueError):
            p.verify_model_normalized(original_model(), bad, "ruxbase")

    def test_copied_entrypoint_and_command_accepted_only_when_equal_to_image(self):
        effective = resolved(original_model())
        effective["services"]["app"]["entrypoint"] = ["/entry"]
        effective["services"]["app"]["command"] = ["/app/ruxbase", "serve"]
        image = {"app": {"Entrypoint": ["/entry"], "Cmd": ["/app/ruxbase", "serve"]},
                 "postgres": {"Entrypoint": None, "Cmd": None}}
        p.verify_model_normalized(original_model(), effective, "ruxbase", image_defaults=image)
        for bad_image in ({"app": {"Entrypoint": ["/other"], "Cmd": ["/app/ruxbase", "serve"]}, "postgres": {}},
                          {"app": {"Entrypoint": ["/entry"], "Cmd": ["/app/ruxbase", "serve", "--x"]}, "postgres": {}}):
            with self.subTest(image=bad_image):
                with self.assertRaises(ValueError):
                    p.verify_model_normalized(original_model(), effective, "ruxbase", image_defaults=bad_image)
        with self.assertRaises(ValueError):
            p.verify_model_normalized(original_model(), effective, "ruxbase")

    def test_explicit_null_entrypoint_and_command_are_unset_not_copied(self):
        effective = resolved(original_model())
        effective["services"]["app"]["entrypoint"] = None
        effective["services"]["app"]["command"] = None
        effective["services"]["postgres"]["entrypoint"] = None
        p.verify_model_normalized(original_model(), effective, "ruxbase")

    def test_long_form_expansion_of_short_volumes_only(self):
        expanded = cn.long_form_expected(original_model())
        self.assertEqual(expanded["services"]["postgres"]["volumes"],
                         [{"type": "volume", "source": "pgdata", "target": "/var/lib/postgresql", "volume": {}}])
        with self.assertRaises(ValueError):
            bad = original_model()
            bad["services"]["app"]["volumes"] = ["/host/path:/app"]
            cn.long_form_expected(bad)


if __name__ == "__main__":
    unittest.main()
