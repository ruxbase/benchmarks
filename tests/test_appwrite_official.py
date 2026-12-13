import copy
from pathlib import Path
import unittest
from unittest.mock import patch
import live_appwrite_official as a


class OfficialTests(unittest.TestCase):
    def model(self):
        return {"services":{"appwrite":{"image":a.IMAGE,"environment":{"_APP_ENV":"production","_APP_DB_ADAPTER":"postgresql"}},
                "traefik":{"image":"traefik:test","ports":[{"host_ip":"127.0.0.1","published":"18080","target":80},
                {"host_ip":"127.0.0.1","published":"18443","target":443}]},
                "worker":{"image":a.IMAGE}}}

    def test_installer_flags(self):
        args=a.installer_args(Path("/tmp/disposable"))
        for expected in ("--no-start=true","--interactive=N","--database=postgresql",
                         "--topology=combined","DO_NOT_TRACK=1",a.IMAGE):
            self.assertIn(expected,args)

    def test_preserve_all_services(self):
        self.assertEqual(set(a.validate_compose(self.model())),{"appwrite","traefik","worker"})

    def test_fail_closed(self):
        for mutation in ("development","external","wrong_image","host"):
            m=self.model()
            if mutation=="development": m["services"]["appwrite"]["environment"]["_APP_ENV"]="development"
            if mutation=="external": m["services"]["traefik"]["ports"][0]["host_ip"]="0.0.0.0"
            if mutation=="wrong_image": m["services"]["appwrite"]["image"]="appwrite/appwrite:latest"
            if mutation=="host": m["services"]["worker"]["network_mode"]="host"
            with self.subTest(mutation=mutation),self.assertRaises(ValueError):
                a.validate_compose(m)

    def test_refuse_non_ci_before_docker(self):
        with patch.dict("os.environ",{},clear=True),patch.object(a,"cmd") as cmd:
            with self.assertRaises(ValueError): a.run("/tmp/not-created")
            cmd.assert_not_called()


if __name__=="__main__":
    unittest.main()
