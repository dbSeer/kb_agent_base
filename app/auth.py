"""Sign-in with Amazon Cognito Managed Login (OAuth 2.0 code flow + PKCE).

Turned on by the industry's `auth:` block; AUTH=off in the environment turns it
off for a run. Users are created by an admin only (no self sign-up):

    aws cognito-idp admin-create-user --user-pool-id <pool> --username <email> \
        --user-attributes Name=email,Value=<email> Name=email_verified,Value=true

Flow: /auth/login sends the browser to Cognito; Cognito sends it back to
/auth/callback with a code; the server swaps the code for tokens over TLS
(client secret + PKCE verifier), checks the ID token claims and sets its own
signed, HttpOnly session cookie. Tokens never reach the page.

The client secret is read from Cognito at startup with the run's AWS
credentials, so it is never stored in the repo. The cookie signing key is
SESSION_SECRET, or a random key per run (a restart signs everyone out).
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import time
import urllib.parse
import urllib.request

import boto3

SESSION_COOKIE = "kba_session"
FLOW_COOKIE = "kba_oauth"
SESSION_HOURS = 8


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


class CognitoAuth:
    def __init__(self, cfg: dict, app_url: str):
        a = cfg["auth"]
        self.region = a.get("region") or cfg["aws"]["region"]
        self.pool_id = a["user_pool_id"]
        self.client_id = a["client_id"]
        self.domain = a["domain"].rstrip("/")
        self.app_url = app_url.rstrip("/")
        self.issuer = f"https://cognito-idp.{self.region}.amazonaws.com/{self.pool_id}"
        client = boto3.client("cognito-idp", region_name=self.region)
        self.client_secret = client.describe_user_pool_client(
            UserPoolId=self.pool_id, ClientId=self.client_id)["UserPoolClient"]["ClientSecret"]
        self.key = (os.getenv("SESSION_SECRET") or secrets.token_hex(32)).encode()

    # -- signed cookies ------------------------------------------------------
    def sign(self, payload: dict) -> str:
        body = _b64(json.dumps(payload, separators=(",", ":")).encode())
        mac = _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest())
        return f"{body}.{mac}"

    def unsign(self, value: str | None) -> dict | None:
        if not value or "." not in value:
            return None
        body, mac = value.rsplit(".", 1)
        good = _b64(hmac.new(self.key, body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(mac, good):
            return None
        data = json.loads(_unb64(body))
        return data if data.get("exp", 0) > time.time() else None

    @property
    def secure(self) -> bool:
        return self.app_url.startswith("https://")

    # -- OAuth ---------------------------------------------------------------
    @property
    def redirect_uri(self) -> str:
        return f"{self.app_url}/auth/callback"

    def start(self, next_path: str = "/") -> tuple[str, str]:
        """Return (Cognito URL to send the browser to, flow cookie value)."""
        state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
        challenge = _b64(hashlib.sha256(verifier.encode()).digest())
        url = f"{self.domain}/oauth2/authorize?" + urllib.parse.urlencode({
            "response_type": "code", "client_id": self.client_id,
            "redirect_uri": self.redirect_uri, "scope": "openid email profile",
            "state": state, "code_challenge": challenge, "code_challenge_method": "S256"})
        flow = self.sign({"state": state, "verifier": verifier, "next": next_path,
                          "exp": time.time() + 600})
        return url, flow

    def finish(self, code: str, state: str, flow_cookie: str | None) -> tuple[dict, str]:
        """Swap the code for tokens; return (session payload, path to go back to)."""
        flow = self.unsign(flow_cookie)
        if not flow or not hmac.compare_digest(flow["state"], state or ""):
            raise PermissionError("sign-in state did not match")
        basic = base64.b64encode(f"{self.client_id}:{self.client_secret}".encode()).decode()
        req = urllib.request.Request(
            f"{self.domain}/oauth2/token", method="POST",
            data=urllib.parse.urlencode({
                "grant_type": "authorization_code", "client_id": self.client_id, "code": code,
                "redirect_uri": self.redirect_uri, "code_verifier": flow["verifier"]}).encode(),
            headers={"Content-Type": "application/x-www-form-urlencoded",
                     "Authorization": f"Basic {basic}"})
        with urllib.request.urlopen(req, timeout=10) as r:
            tokens = json.load(r)
        # The ID token came straight from Cognito's token endpoint over TLS, so
        # checking its claims is enough (OpenID Connect Core 3.1.3.7).
        claims = json.loads(_unb64(tokens["id_token"].split(".")[1]))
        if (claims.get("iss") != self.issuer or claims.get("aud") != self.client_id
                or claims.get("token_use") != "id" or claims.get("exp", 0) < time.time()):
            raise PermissionError("ID token claims did not check out")
        session = {"sub": claims["sub"], "email": claims.get("email", ""),
                   "exp": time.time() + SESSION_HOURS * 3600}
        nxt = flow.get("next") or "/"
        return session, nxt if nxt.startswith("/") and not nxt.startswith("//") else "/"

    def logout_url(self) -> str:
        return f"{self.domain}/logout?" + urllib.parse.urlencode({
            "client_id": self.client_id, "logout_uri": f"{self.app_url}/auth/signed-out"})


def from_config(cfg: dict) -> CognitoAuth | None:
    a = cfg.get("auth")
    if not a or not a.get("enabled") or os.getenv("AUTH", "").lower() == "off":
        return None
    if not (a.get("user_pool_id") and a.get("client_id") and a.get("domain")):
        print("  Sign-in is off: set COGNITO_USER_POOL_ID, COGNITO_CLIENT_ID and COGNITO_DOMAIN in .env")
        return None
    port = os.getenv("PORT", "8100")
    return CognitoAuth(cfg, os.getenv("APP_URL") or f"http://localhost:{port}")
