"""Rehearse the installer against an isolated share and flash directory."""

import os
import shlex
import subprocess
import tempfile
import unittest
from pathlib import Path
from xml.etree import ElementTree


class TemplateTest(unittest.TestCase):
    def test_civitai_console(self):
        import secrets

        with tempfile.TemporaryDirectory() as work:
            folder = Path(work) / "appdata/localface/web"
            folder.mkdir(parents=True)
            (folder / "server.py").touch()
            # Feed the masked prompt from stdin only for the isolated rehearsal.
            script = """
docker() { echo "$app/web"; }
chown() { [[ "$1" == 99:100 ]]; }
mv() { [[ "$1" == -fT ]] && command mv -f "$3" "$4"; }
""" + Path("install.sh").read_text().replace("/mnt/user", work).replace("</dev/tty", "")

            def invoke(domain, value, *args):
                result = subprocess.run(
                    ["bash", "-c", script, "installer", "--civitai", domain, *args],
                    input=value + "\n",
                    text=True,
                    capture_output=True,
                    timeout=10,
                )
                if value:
                    self.assertNotIn(value, result.stdout + result.stderr)
                return result.returncode

            com = folder / ".civitai.com.key"
            red = folder / ".civitai.red.key"
            key = secrets.token_urlsafe(24)
            self.assertEqual(invoke("both", key), 0)
            for path in (com, red):
                self.assertEqual(path.stat().st_mode & 0o777, 0o400)
                self.assertEqual(path.read_text(), key)
            self.assertNotEqual(invoke("red", "invalid key"), 0)
            self.assertEqual(red.read_text(), key)
            self.assertEqual(invoke("red", secrets.token_urlsafe(24)), 0)
            self.assertNotEqual(red.read_text(), key)
            self.assertEqual(invoke("red", "", "--remove"), 0)
            self.assertFalse(red.exists())
            self.assertEqual(com.read_text(), key)

    def test_installer(self):
        with tempfile.TemporaryDirectory() as work:
            root = Path(work)
            (root / "boot/config/plugins").mkdir(parents=True)
            data = root / "mnt/user/appdata/localface"
            data.mkdir(parents=True)
            (data / "admin.env").write_text("ADMIN_KEY=test-placeholder\n")
            library = root / "mnt/user/models"
            library.mkdir()
            (library / "example").touch()
            env = dict(os.environ, NAS_IP="10.0.0.1", PORT="9001")
            # No real network, Docker or system paths. Keep generated CLI arguments.
            mocks = """
docker() {
    if [[ $1 == container ]]; then return 1; fi
    if [[ $1 == run ]]; then printf '%s\\n' "$@" > arguments; fi
}
curl() { return 0; }
tar() { for f in dashboard.html dashboard.css dashboard.js; do echo stub > "$stage/$f"; done; echo stub > "$stage/origins.py"; echo stub > "$stage/hub_access.py"; echo stub > "$stage/releases.py"; echo stub > "$stage/index.html"; echo stub > "$stage/server.py"; echo stub > "$stage/packages.json"; echo icon > "$stage/icon.png"; }
"""
            text = Path("install.sh").read_text()
            script = mocks + text.replace("/mnt/user", work + "/mnt/user").replace(
                "/boot/config", work + "/boot/config"
            )
            subprocess.run(
                ["bash", "-c", script],
                cwd=root,
                env=env,
                check=True,
                stdout=subprocess.DEVNULL,
                timeout=10,
            )
            template = (
                root / "boot/config/plugins/dockerMan/templates-user/my-localface.xml"
            )
            xml = ElementTree.parse(template).getroot()
            self.assertEqual(xml.get("version"), "2")
            self.assertEqual(xml.findtext("Name"), "localface")
            args = (root / "arguments").read_text().splitlines()
            self.assertIn("net.unraid.docker.managed=dockerman", args)
            self.assertEqual(xml.findtext("WebUI"), "http://[IP]:[PORT:8090]/")
            for tag in ("Icon", "WebUI"):
                self.assertIn(
                    f"net.unraid.docker.{tag.lower()}={xml.findtext(tag)}", args
                )
            self.assertTrue(xml.findtext("Icon").endswith("/icon.png"))
            self.assertTrue(Path("icon.png").read_bytes().startswith(b"\x89PNG"))
            image = xml.findtext("Repository")
            self.assertNotIn("@", image)
            self.assertEqual(
                args[args.index(image) + 1 :], shlex.split(xml.findtext("PostArgs"))
            )
            extra = shlex.split(xml.findtext("ExtraParams"))
            self.assertIn("10.0.0.1:9001:8090/tcp", extra)
            self.assertEqual(
                extra[extra.index("--env-file") + 1], str(data / "admin.env")
            )
            self.assertNotIn("test-placeholder", template.read_text())
            self.assertEqual(extra, args[args.index("--user") : args.index("-v")])
            self.assertEqual(xml.findtext("Network"), "bridge")
            self.assertEqual(
                {c.get("Target") for c in xml.findall("Config")}, {"/models", "/app"}
            )
            for c in xml.findall("Config"):
                self.assertEqual(c.get("Default"), c.text)
                self.assertIn(f"{c.text}:{c.get('Target')}:{c.get('Mode')}", args)
            self.assertTrue((library / "example").exists())
            self.assertEqual(
                (data / "admin.env").read_text(), "ADMIN_KEY=test-placeholder\n"
            )
            template.write_text("custom settings")
            result = subprocess.run(
                ["bash", "-c", script],
                cwd=root,
                env=env,
                stdout=subprocess.DEVNULL,
                timeout=10,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(template.read_text(), "custom settings")

            # The upgrade path refreshes only application files, never settings.
            policy = data / "web/releases.py"
            self.assertTrue(policy.is_file())
            policy.unlink()
            icon = data / "web/icon.png"
            self.assertEqual(icon.read_text().strip(), "icon")
            icon.unlink()  # Upgrade from a release without a favicon.
            html = data / "web/index.html"
            html.write_text("before")
            update = """
docker() {
    case "$1" in
      container) echo "$PWD/mnt/user/appdata/localface/web";;
      exec) if [[ "${BUSY:-0}" == 1 && "$*" == *status* ]]; then echo "Traceback" >&2; return 1; fi; if [[ "${FAIL:-0}" == 1 && "$*" == *packages* ]]; then return 1; fi;;
      restart) echo restart >> restarts;;
      *) return 2;;
    esac
}
sleep() { :; }
"""
            upgrade = script.replace(
                "# Run from", update.replace("$PWD", work) + "\n# Run from"
            )
            busy = subprocess.run(
                ["bash", "-c", upgrade, "installer", "--update"],
                cwd=root,
                env=dict(env, BUSY="1"),
                capture_output=True,
                timeout=10,
            )
            self.assertNotEqual(busy.returncode, 0)
            self.assertIn(b"retry", busy.stdout)
            self.assertNotIn(b"Traceback", busy.stderr)
            self.assertEqual(html.read_text(), "before")
            for fail, previous in (("1", None), ("1", "old"), ("0", None)):
                if previous:
                    icon.write_text(previous)
                elif icon.exists():
                    icon.unlink()
                result = subprocess.run(
                    ["bash", "-c", upgrade, "installer", "--update"],
                    cwd=root,
                    env=dict(env, FAIL=fail),
                    stdout=subprocess.DEVNULL,
                    timeout=10,
                )
                self.assertEqual(result.returncode, int(fail))
                self.assertEqual(policy.is_file(), fail == "0")
                self.assertEqual(
                    icon.read_text().strip() if icon.exists() else None,
                    previous if fail == "1" else "icon",
                )
                self.assertEqual(
                    html.read_text().strip(), "before" if fail == "1" else "stub"
                )
                self.assertEqual(template.read_text(), "custom settings")
                self.assertEqual(
                    (data / "admin.env").read_text(), "ADMIN_KEY=test-placeholder\n"
                )
                self.assertTrue((library / "example").exists())
