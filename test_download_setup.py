"""Rehearse the optional Unraid helper with simulated Docker and prompts."""

import subprocess
import tempfile
import unittest
from pathlib import Path


class DownloadSetup(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.web = self.root / "web"
        self.web.mkdir()
        (self.web / "hub_access.py").touch()
        mocks = """
chown() { [[ "$1" == 99:100 ]]; }
mv() { [[ "$1" == -fT ]] && command mv -f "$2" "$3"; }
docker() {
    printf '%s\\n' "$@" >> "$app/args"
    case "$1" in
      container)
        if [[ $3 == localface ]]; then echo "$app/web"
        else [[ -e "$app/$3" ]]; fi;;
      network)
        if [[ $2 == inspect ]]; then
          [[ -e "$app/network" ]] || return 1
          if [[ ${5:-} == *Labels* ]]; then echo yes; fi
          if [[ ${5:-} == *Containers* && -e "$app/connected" ]]; then echo localface; fi
        elif [[ $2 == create ]]; then touch "$app/network"
        elif [[ $2 == connect ]]; then touch "$app/connected"
        else return 1; fi;;
      run) touch "$app/$4";;
      inspect) echo healthy;;
      *) return 1;;
    esac
}
"""
        self.script = mocks + (
            Path("setup-downloads.sh")
            .read_text()
            .replace("/mnt/user/appdata/localface", work.name)
            .replace("[[ -c /dev/net/tun ]]", "true")
            .replace("</dev/tty", "")
        )

    def invoke(self, provider, *values, success=True):
        result = subprocess.run(
            ["bash", "-c", self.script, "helper", provider],
            input="\n".join(values) + "\n",
            text=True,
            capture_output=True,
            timeout=10,
        )
        args = (self.root / "args").read_text()
        if values:
            self.assertNotIn(values[-1], result.stdout + result.stderr + args)
        self.assertEqual(result.returncode == 0, success, result.stderr)
        return args.splitlines()

    def test_account(self):
        key = self.web / ".huggingface.key"
        self.invoke("hf", "hf_fixture1234")
        self.invoke("hf", "invalidFixture", success=False)
        self.assertEqual(key.read_text(), "hf_fixture1234")
        self.assertEqual(key.stat().st_mode & 0o777, 0o400)
        self.invoke("hf-remove")
        self.assertFalse(key.exists())

    def test_provider_setup(self):
        for provider, user, secret, name in [
            ("pia", "fixture", "fake password", "openvpn_password"),
            ("mullvad", "10.1.2.3/32", "a" * 43 + "=", "wireguard_private_key"),
        ]:
            args = self.invoke(provider, user, secret)
            self.assertEqual(args.count("connect"), 1)
            self.assertIn("localface-" + provider, args)
            self.assertIn("HTTPPROXY=on", args)
            self.assertIn("FIREWALL=on", args)
            self.assertFalse({"-p", "--publish", "--privileged"}.intersection(args))
            (directory,) = self.root.glob("." + provider + ".*")
            self.assertIn(str(directory) + ":/run/secrets:ro", args)
            self.assertEqual((directory / name).read_text(), secret)
            self.assertEqual((directory / name).stat().st_mode & 0o777, 0o600)
            self.invoke(provider, success=False)

    def test_invalid_key(self):
        self.invoke("mullvad", "10.1.2.3/32", "badFixture", success=False)
        self.assertFalse(list(self.root.glob(".mullvad.*")))
