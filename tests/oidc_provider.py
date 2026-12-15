"""Un fournisseur d'identité OIDC jetable : découverte, clés, formulaire de connexion, échange du code avec PKCE."""

import argparse
import base64
import hashlib
import secrets
import time
from urllib.parse import urlencode

import uvicorn
from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, RedirectResponse
from joserfc import jwt
from joserfc.jwk import RSAKey

FORM = """<!DOCTYPE html>
<html lang="fr"><head><meta charset="utf-8"><title>Fournisseur d'identité de test</title>
<style>body {{ font-family: system-ui, sans-serif; max-width: 420px; margin: 64px auto; }}
label {{ display: block; margin: 12px 0 4px; }} input {{ width: 100%; padding: 6px; }}
button {{ margin-top: 16px; padding: 8px 16px; }} .error {{ color: #b00020; }}</style></head>
<body><h1>Fournisseur d'identité de test</h1>
<p>Ce n'est pas Authentik : un double local, pour essayer la connexion d'Autometa.</p>
{error}
<form method="post">
<label for="email">Adresse</label><input id="email" name="email" type="email" required autofocus>
<label for="password">Mot de passe</label><input id="password" name="password" type="password" required>
<button type="submit">Se connecter</button>
</form></body></html>"""


def provider_app(issuer: str, client_id: str, client_secret: str, redirect_uri: str, accounts: dict) -> FastAPI:
    """`accounts` : adresse → (mot de passe, nom). `app.state.faults` fausse les jetons émis, pour les tests."""
    app = FastAPI()
    key = RSAKey.generate_key(2048, parameters={"kid": "test-key"}, private=True)
    stranger = RSAKey.generate_key(2048, parameters={"kid": "test-key"}, private=True)
    codes: dict[str, dict] = {}
    profiles: dict[str, dict] = {}
    app.state.faults = {}

    @app.get("/.well-known/openid-configuration")
    def discovery():
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "userinfo_endpoint": f"{issuer}/userinfo",
            "jwks_uri": f"{issuer}/jwks",
            "response_types_supported": ["code"],
            "subject_types_supported": ["public"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
        }

    @app.get("/jwks")
    def jwks():
        return {"keys": [key.as_dict(private=False)]}

    def checked(params) -> dict:
        if params.get("client_id") != client_id or params.get("redirect_uri") != redirect_uri:
            raise HTTPException(status_code=400, detail="client ou adresse de retour inconnus")
        if params.get("response_type") != "code" or params.get("code_challenge_method") != "S256":
            raise HTTPException(status_code=400, detail="seul le code avec PKCE S256 est servi")
        return {name: params.get(name, "") for name in ("state", "nonce", "code_challenge")}

    def form(error: str = "") -> HTMLResponse:
        return HTMLResponse(FORM.format(error=f'<p class="error">{error}</p>' if error else ""))

    @app.get("/authorize")
    def authorize(request: Request):
        checked(request.query_params)
        return form()

    @app.post("/authorize")
    def sign_in(request: Request, email: str = Form(), password: str = Form()):
        params = checked(request.query_params)
        if accounts.get(email, (None, None))[0] != password:
            return form("Adresse ou mot de passe inconnus.")
        code = secrets.token_urlsafe(24)
        codes[code] = {"email": email, "nonce": params["nonce"], "challenge": params["code_challenge"]}
        return RedirectResponse(
            f"{redirect_uri}?{urlencode({'code': code, 'state': params['state']})}", status_code=302
        )

    @app.post("/token")
    def token(
        request: Request,
        code: str = Form(),
        code_verifier: str = Form(""),
        grant_type: str = Form(),
        redirect_uri_sent: str = Form("", alias="redirect_uri"),
        client_id_sent: str = Form("", alias="client_id"),
        client_secret_sent: str = Form("", alias="client_secret"),
    ):
        basic = request.headers.get("authorization", "")
        if basic.lower().startswith("basic "):
            client_id_sent, _, client_secret_sent = base64.b64decode(basic[6:]).decode().partition(":")
        if (client_id_sent, client_secret_sent) != (client_id, client_secret):
            raise HTTPException(status_code=401, detail={"error": "invalid_client"})
        granted = codes.pop(code, None)
        challenge = base64.urlsafe_b64encode(hashlib.sha256(code_verifier.encode()).digest()).rstrip(b"=").decode()
        if (
            grant_type != "authorization_code"
            or not granted
            or granted["challenge"] != challenge
            or redirect_uri_sent != redirect_uri
        ):
            raise HTTPException(status_code=400, detail={"error": "invalid_grant"})
        faults = app.state.faults
        now = int(time.time())
        claims = {
            "iss": issuer,
            "sub": hashlib.sha256(granted["email"].encode()).hexdigest()[:16],
            "aud": client_id,
            "iat": now,
            "exp": now + 300,
            "nonce": granted["nonce"],
            "email": granted["email"],
            "email_verified": True,
            "name": accounts[granted["email"]][1],
        } | faults.get("claims", {})
        claims = {name: value for name, value in claims.items() if value is not None}
        signing = stranger if faults.get("stranger_key") else key
        id_token = jwt.encode({"alg": "RS256", "kid": "test-key"}, claims, signing)
        reply = {"access_token": secrets.token_urlsafe(24), "token_type": "Bearer", "expires_in": 300}
        profiles[reply["access_token"]] = claims
        return reply if faults.get("no_id_token") else reply | {"id_token": id_token}

    @app.get("/userinfo")
    def userinfo(request: Request):
        profile = profiles.get(request.headers.get("authorization", "").removeprefix("Bearer "))
        if not profile:
            raise HTTPException(status_code=401)
        return {name: profile[name] for name in ("sub", "email", "email_verified", "name") if name in profile}

    return app


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m tests.oidc_provider")
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--issuer", required=True)
    parser.add_argument("--client-id", required=True)
    parser.add_argument("--client-secret", required=True)
    parser.add_argument("--redirect-uri", required=True)
    parser.add_argument("--account", action="append", default=[], help="adresse:mot de passe:nom")
    args = parser.parse_args()
    accounts = {email: (password, name) for email, password, name in (entry.split(":", 2) for entry in args.account)}
    app = provider_app(args.issuer.rstrip("/"), args.client_id, args.client_secret, args.redirect_uri, accounts)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
