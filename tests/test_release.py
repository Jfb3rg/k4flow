import hashlib
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from xml.etree import ElementTree

from app import web


class Release(TestCase):
    def test_template(self):
        version = Path("VERSION").read_text().strip()
        root = ElementTree.parse("unraid/my-K4Flow.xml").getroot()
        self.assertEqual(root.findtext("Repository"), "ghcr.io/jfb3rg/k4flow:latest")
        self.assertIn("version=" + version, Path("unraid/install.sh").read_text())
        self.assertEqual(root.findtext("Privileged"), "false")
        dockerfile = Path("Dockerfile").read_text()
        self.assertIn(root.findtext("Icon"), dockerfile)
        self.assertIn(root.findtext("WebUI"), dockerfile)
        config = {item.attrib["Target"]: item for item in root.findall("Config")}
        self.assertEqual(config["8080"].text, "8787")
        self.assertEqual(config["/data"].text, "/mnt/user/appdata/k4flow")
        for key in ("K4FLOW_PASSWORD", "NTFY_URL", "HA_WEBHOOK", "BITPANDA_API_KEY", "FIRI_API_KEY",
                    "NBX_ACCOUNT_ID", "NBX_KEY_ID", "NBX_SECRET", "NBX_PASSPHRASE"):
            self.assertEqual(config[key].get("Mask"), "true")
            self.assertFalse(config[key].text or config[key].get("Default"))
        self.assertEqual(hashlib.sha256(Path("app/static/ikon.png").read_bytes()).hexdigest(),
                         "27adebedcb42f4263bb2efedbffae22dbc4e9e9afe55f89a438c342b12149f2f")

    def test_health(self):
        client = web.app.test_client()
        with patch.object(web, "PASSWORD", ""):
            self.assertEqual(client.get("/health").status_code, 503)
        with patch.object(web, "PASSWORD", "test"), patch.object(web, "connect", side_effect=PermissionError()):
            self.assertEqual(client.get("/health").status_code, 503)
            self.assertEqual(client.get("/").status_code, 401)
