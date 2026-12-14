import json
import subprocess
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlencode, urlsplit

from cnapi.oauth2_consent import restrict_consent_url
from cnapi.xurl_util import run_xurl


class OAuth2ConsentTest(unittest.TestCase):
    def setUp(self):
        self.params = {
            "client_id": "example-client",
            "redirect_uri": "http://localhost:8080",
            "response_type": "code",
            "scope": "tweet.read tweet.write bookmark.read dm.read dm.write users.email offline.access",
            "state": "original-state",
            "code_challenge": "original-challenge",
            "code_challenge_method": "S256",
        }

    def test_narrows_permissions_and_keeps_the_original_xurl_attempt(self):
        url = restrict_consent_url(f"https://x.com/i/oauth2/authorize?{urlencode(self.params)}")
        self.assertEqual(urlsplit(url).netloc, "x.com")
        self.params["scope"] = "tweet.read tweet.write users.read offline.access"
        self.assertEqual(parse_qs(urlsplit(url).query), {key: [value] for key, value in self.params.items()})

    def test_rejects_external_hosts_and_ambiguous_parameters(self):
        query = urlencode(self.params)
        for url in (
            f"https://x.com.example.org/i/oauth2/authorize?{query}",
            f"https://x.com/i/oauth2/authorize?{query}&state=second",
            f"https://x.com/i/oauth2/authorize?{urlencode(self.params | {'redirect_uri': 'https://example.org'})}",
        ):
            with self.subTest(url=url), self.assertRaises(ValueError):
                restrict_consent_url(url)

    def test_pin_read_to_the_named_oauth2_app(self):
        command = ["xurl", "--app", "track1", "--auth", "oauth2", "/2/notes/quota"]
        result = {"data": {"can_write_notes": True, "remaining_quota": 10}}
        completed = subprocess.CompletedProcess(command, 0, stdout=json.dumps(result))
        with (
            patch.dict("os.environ", {"WSDM_X_APP": "track1", "WSDM_X_AUTH": "oauth2"}),
            patch("cnapi.xurl_util.subprocess.run", return_value=completed) as run,
        ):
            self.assertEqual(run_xurl(["xurl", "/2/notes/quota"]), result)
        run.assert_called_once_with(command, check=True, encoding="utf-8", capture_output=True, timeout=45)
