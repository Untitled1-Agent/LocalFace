import io
import json
import unittest
from unittest.mock import Mock, patch

import hub_access as hub


class Hub(unittest.TestCase):
    def test_card(self):
        p = hub.Card()
        p.feed(
            '<a href="https://huggingface.co/example/base">Base model ↗</a><a href="https://huggingface.co/example/Model">main</a><a href="https://huggingface.co/example/GGUF">GGUF</a><a href="https://example.net/example/Other">Other</a>'
        )
        self.assertEqual(p.choices(), ["example/GGUF", "example/Model"])

    def test_auth_redirect(self):
        for signed in (True, False):
            route = hub.Route(account=signed)
            first = Mock()
            second = Mock()
            first.getresponse.return_value.status = 302
            first.getresponse.return_value.getheader.return_value = (
                "https://cdn-lfs.hf.co/file"
            )
            second.getresponse.return_value.status = 200
            with (
                patch.object(route, "connection", side_effect=[first, second]),
                patch.object(route, "token", return_value="fixture"),
            ):
                route.get("https://huggingface.co/a/b/resolve/main/model")
            self.assertEqual(
                "Authorization" in first.request.call_args.kwargs["headers"], signed
            )
            self.assertNotIn(
                "Authorization", second.request.call_args.kwargs["headers"]
            )

    def test_no_fallback(self):
        with (
            patch.object(hub, "mac_interface", side_effect=ValueError("not connected")),
            self.assertRaises(ValueError),
        ):
            hub.Route("pia")
        for vpn in ("pia", "mullvad"):
            with patch("http.client.HTTPSConnection") as ctor:
                ctor.return_value.request.side_effect = OSError()
                with self.assertRaises(ValueError):
                    hub.Route(vpn, nas=True).get("https://huggingface.co/a/b")
                ctor.assert_called_once_with("localface-" + vpn, 8888, timeout=60)
                ctor.return_value.set_tunnel.assert_called_once_with(
                    "huggingface.co", 443
                )

    def test_approval(self):
        with patch.object(
            hub.Route,
            "get",
            return_value=io.BytesIO(
                json.dumps(dict(gated="manual", sha="a" * 40, siblings=[])).encode()
            ),
        ):
            self.assertTrue(hub.Route().lookup("a/b")["gated"])
