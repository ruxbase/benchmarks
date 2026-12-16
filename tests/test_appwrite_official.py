import copy
import os
import stat
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import live_appwrite_official as a


class OfficialTests(unittest.TestCase):
    def model(self):
        return {"services":{"appwrite":{"image":a.IMAGE,"environment":{"_APP_ENV":"production","_APP_DB_ADAPTER":"postgresql"}},
                "traefik":{"image":"traefik:test","ports":[{"host_ip":"127.0.0.1","published":"18080","target":80},
                {"host_ip":"127.0.0.1","published":"18443","target":443},
                {"host_ip":"127.0.0.1","published":"18883","target":8883},
                {"host_ip":"127.0.0.1","published":"18084","target":8084}]},
                "worker":{"image":a.IMAGE}}}

    def test_installer_flags(self):
        args=a.installer_args(Path("/tmp/disposable"))
        for expected in ("--no-start=true","--interactive=N","--database=postgresql",
                         "--topology=combined","DO_NOT_TRACK=1","_APP_VERSION=2.8.0",a.IMAGE):
            self.assertIn(expected,args)

    def test_preserve_all_services(self):
        self.assertEqual(set(a.validate_compose(self.model())),{"appwrite","traefik","worker"})

    def test_safe_compose_checks_and_normalized_ports(self):
        m=self.model()
        m["services"]["traefik"]["ports"][0]["target"]="80"
        self.assertTrue(all(a.compose_checks(m).values()))
        m["services"]["appwrite"]["environment"]["_APP_DB_ADAPTER"]="wrong"
        m["services"]["appwrite"]["environment"]["SECRET"]="not-for-receipts"
        checks=a.compose_checks(m)
        self.assertFalse(checks["unexpected DB adapter"])
        self.assertNotIn("not-for-receipts",str(checks))
        with self.assertRaisesRegex(ValueError,"unexpected DB adapter"):
            a.validate_compose(m)

    def test_fail_closed(self):
        for mutation in ("development","external","wrong_image","host"):
            m=self.model()
            if mutation=="development": m["services"]["appwrite"]["environment"]["_APP_ENV"]="development"
            if mutation=="external": m["services"]["traefik"]["ports"][0]["host_ip"]="0.0.0.0"
            if mutation=="wrong_image": m["services"]["appwrite"]["image"]="appwrite/appwrite:latest"
            if mutation=="host": m["services"]["worker"]["network_mode"]="host"
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                a.validate_compose(m)

    def test_mqtt_binding_preserves_other_configuration(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            env=folder/".env"
            env.write_text("KEEP=synthetic\n_APP_MQTT_PORT=8883\n")
            env.chmod(0o600)
            a.bind_mqtt_loopback(folder)
            self.assertEqual(env.read_text(),"KEEP=synthetic\n_APP_MQTT_PORT=127.0.0.1:18883\n_APP_MQTT_WSS_PORT=127.0.0.1:18084\n")
            self.assertEqual(stat.S_IMODE(env.stat().st_mode),0o600)
            original=env.read_text()
            a.bind_mqtt_loopback(folder)
            self.assertEqual(env.read_text(),original)
            env.write_text(original+"_APP_MQTT_PORT=8883\n")
            with self.assertRaisesRegex(ValueError,"duplicate MQTT port setting"):
                a.bind_mqtt_loopback(folder)
            self.assertEqual(env.read_text(),original+"_APP_MQTT_PORT=8883\n")

    def test_all_four_gateway_ports_required_and_no_extras(self):
        for mutation in ("mqtt_public","missing","duplicate","extra","udp"):
            m=self.model()
            ports=m["services"]["traefik"]["ports"]
            if mutation=="mqtt_public": ports[2].pop("host_ip")
            if mutation=="missing": ports.pop()
            if mutation=="duplicate": ports.append(dict(ports[0]))
            if mutation=="extra": ports.append({"host_ip":"127.0.0.1","published":"12345","target":12345})
            if mutation=="udp": ports[2]["protocol"]="udp"
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                a.validate_compose(m)

    def test_prepare_private_files_preserves_executable(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)
            for name in a.GENERATED_FILES:
                (folder/name).write_text("synthetic")
            (folder/"clickhouse-init.sh").chmod(0o755)
            with patch.object(a,"cmd") as cmd:
                result=a.prepare_generated_files(folder)
                cmd.assert_not_called()
            self.assertEqual(result["files_verified"],4)
            self.assertEqual(stat.S_IMODE((folder/".env").stat().st_mode),0o600)
            self.assertEqual(stat.S_IMODE((folder/"clickhouse-init.sh").stat().st_mode),0o755)

    def test_refuse_symlink_hardlink_and_public_directory(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/"install"
            folder.mkdir(mode=0o700)
            for name in a.GENERATED_FILES:
                (folder/name).write_text("synthetic")
            target=Path(tmp)/"outside"
            target.write_text("preserve")
            env=folder/".env"
            env.unlink()
            env.symlink_to(target)
            with patch.object(a,"cmd") as cmd:
                with self.assertRaises(ValueError):
                    a.prepare_generated_files(folder)
                cmd.assert_not_called()
                env.unlink()
                os.link(target,env)
                with self.assertRaises(ValueError):
                    a.prepare_generated_files(folder)
                cmd.assert_not_called()
                env.unlink()
                env.write_text("synthetic")
                folder.chmod(0o755)
                with self.assertRaises(ValueError):
                    a.prepare_generated_files(folder)
                cmd.assert_not_called()
            self.assertEqual(target.read_text(),"preserve")

    def test_gateway_image_is_pinned_to_the_admitted_digest(self):
        model=self.model()
        model["services"]["traefik"]["image"]="traefik:3.8"
        original=copy.deepcopy(model)
        overlay,expected,pins=a.pin_gateway_image(model)
        chains=a.registry_provenance.load_chain_candidate()["services"]
        pinned="traefik:3.8@"+chains["appwrite/traefik"]["registry_chain"]["root_digest"]
        self.assertEqual(overlay,"services:\n  traefik:\n    image: "+pinned+"\n")
        self.assertEqual(expected["services"]["traefik"]["image"],pinned)
        expected["services"]["traefik"]["image"]="traefik:3.8"
        self.assertEqual(expected,original)
        self.assertEqual(model,original)
        self.assertEqual(pins,{"traefik":{"upstream":"traefik:3.8","pinned":pinned}})

    def test_changed_upstream_gateway_reference_is_not_replaced(self):
        for image in ("traefik:3.9","traefik:3.8@sha256:"+"d"*64,"mirror/traefik:3.8",None):
            model=self.model()
            model["services"]["traefik"]["image"]=image
            with self.subTest(image=image),self.assertRaisesRegex(ValueError,"upstream gateway image reference changed"):
                a.pin_gateway_image(model)

    def test_refuse_non_ci_before_docker(self):
        with patch.dict("os.environ",{},clear=True),patch.object(a,"cmd") as cmd:
            with self.assertRaises(ValueError): a.run("/tmp/not-created")
            cmd.assert_not_called()


if __name__=="__main__":
    unittest.main()
