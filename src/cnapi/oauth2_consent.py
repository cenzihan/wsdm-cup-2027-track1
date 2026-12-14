"""Narrow an xurl OAuth 2.0 request to the Track 1 writer's permissions."""

from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

TRACK1_SCOPES = "tweet.read tweet.write users.read offline.access"


def restrict_consent_url(url: str) -> str:
    authorize = urlsplit(url.strip())
    if (authorize.scheme != "https" or authorize.netloc not in {"x.com", "twitter.com"}
            or authorize.path != "/i/oauth2/authorize" or authorize.fragment):
        raise ValueError("Use the HTTPS X authorization URL printed by xurl.")

    pairs = parse_qsl(authorize.query, keep_blank_values=True, strict_parsing=True)
    params = dict(pairs)
    required = ("client_id", "redirect_uri", "scope", "state", "code_challenge")
    if (len(params) != len(pairs) or any(not params.get(field) for field in required)
            or params.get("response_type") != "code" or params.get("code_challenge_method") != "S256"):
        raise ValueError("Expected an unambiguous X authorization code request with S256 PKCE.")

    redirect = urlsplit(params["redirect_uri"])
    if (redirect.scheme != "http" or redirect.hostname not in {"localhost", "127.0.0.1", "::1"}
            or redirect.username is not None or redirect.password is not None
            or redirect.query or redirect.fragment):
        raise ValueError("The writer authorization callback must use an HTTP loopback address.")

    params["scope"] = TRACK1_SCOPES
    return urlunsplit(authorize._replace(query=urlencode(params)))


if __name__ == "__main__":
    try:
        print(restrict_consent_url(input("Paste the authorization URL from xurl: ")))
    except (EOFError, ValueError) as error:
        raise SystemExit(str(error)) from None
