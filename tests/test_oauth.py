import asyncio
import hashlib
import hmac
import json
import time
from typing import Any

import jwt
import pytest
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat
from fastapi.testclient import TestClient
from mcp.server.auth.provider import AccessToken
from mcp.server.auth.settings import AuthSettings
from tests.oauth_support import (
    AUDIENCE,
    ISSUER,
    KEY,
    KID,
    USER_ID,
    FakeUsers,
    claims,
    jwks,
    new_key,
    token,
)

from lifecoach.api import create_app
from lifecoach.api.app import AuthNotConfiguredError
from lifecoach.auth import AuthMethod
from lifecoach.auth.jwks import JwksCache
from lifecoach.auth.oauth import (
    InvalidTokenError,
    JwtValidator,
    OAuthTokenVerifier,
    PrincipalAccessToken,
    principal_from_access_token,
    request_principal,
    verifier_from_settings,
)
from lifecoach.errors import UnauthenticatedError
from lifecoach.mcp.server import HttpAuth, build_server
from lifecoach.settings import Settings

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


def validator(leeway: int = 60, algorithms: tuple[str, ...] = ("RS256",)) -> JwtValidator:
    keys = JwksCache(lambda: jwks((KID, KEY)))
    return JwtValidator(
        keys, issuer=ISSUER, audience=AUDIENCE, algorithms=algorithms, leeway_seconds=leeway
    )


def test_a_valid_token_yields_its_claims() -> None:
    verified = validator().validate(token(claims(azp="client-9")))
    assert verified.subject == "idp|alice"
    assert verified.client_id == "client-9"
    assert verified.scopes == ("goals:read", "goals:write")


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"scope": None, "scp": ["a", "b", "a", 3, ""]}, ("a", "b")),
        ({"scope": None, "scp": "a  b"}, ("a", "b")),
        ({"scope": None}, ()),
        ({"scope": 7}, ()),
    ],
)
def test_scopes_come_from_scope_or_scp(
    overrides: dict[str, Any], expected: tuple[str, ...]
) -> None:
    assert validator().validate(token(claims(**overrides))).scopes == expected


@pytest.mark.parametrize(
    ("overrides", "client"),
    [({"client_id": "cid"}, "cid"), ({}, "idp|alice")],
)
def test_client_id_falls_back_to_client_id_then_subject(
    overrides: dict[str, Any], client: str
) -> None:
    assert validator().validate(token(claims(**overrides))).client_id == client


@pytest.mark.parametrize(
    "overrides",
    [
        {"exp": int(time.time()) - 3600},
        {"nbf": int(time.time()) + 3600},
        {"aud": "https://other-service.example.test"},
        {"aud": ["https://other-service.example.test"]},
        {"iss": "https://evil.example.test/"},
        {"exp": None},
        {"iss": None},
        {"aud": None},
        {"sub": None},
        {"sub": ""},
        {"sub": "  "},
    ],
)
def test_invalid_claims_are_rejected(overrides: dict[str, Any]) -> None:
    with pytest.raises(InvalidTokenError):
        validator().validate(token(claims(**overrides)))


def test_audience_may_be_one_of_several() -> None:
    assert validator().validate(token(claims(aud=["x", AUDIENCE]))).subject == "idp|alice"


def test_clock_skew_is_tolerated_only_within_the_leeway() -> None:
    just_expired = token(claims(exp=int(time.time()) - 30))
    assert validator(leeway=60).validate(just_expired)
    with pytest.raises(InvalidTokenError):
        validator(leeway=0).validate(just_expired)


def test_alg_none_is_rejected() -> None:
    unsigned = jwt.encode(claims(), None, algorithm="none", headers={"kid": KID})
    with pytest.raises(InvalidTokenError):
        validator().validate(unsigned)


def test_hmac_signed_with_the_public_key_is_rejected() -> None:
    """The classic key-confusion forgery: HS256 using the RSA public key as the secret."""
    public_pem = KEY.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    header = jwt.utils.base64url_encode(
        json.dumps({"alg": "HS256", "typ": "JWT", "kid": KID}).encode()
    )
    payload = jwt.utils.base64url_encode(json.dumps(claims()).encode())
    signing_input = header + b"." + payload
    mac = hmac.new(public_pem, signing_input, hashlib.sha256).digest()
    forged = (signing_input + b"." + jwt.utils.base64url_encode(mac)).decode()
    for allowed in (("RS256",), ("RS256", "HS256")):
        with pytest.raises(InvalidTokenError):
            validator(algorithms=allowed).validate(forged)


def test_a_tampered_payload_is_rejected() -> None:
    header, _, signature = token().split(".")
    forged_payload = jwt.utils.base64url_encode(
        b'{"iss":"%s","aud":"%s","sub":"admin","exp":%d}'
        % (ISSUER.encode(), AUDIENCE.encode(), int(time.time()) + 300)
    ).decode()
    with pytest.raises(InvalidTokenError):
        validator().validate(f"{header}.{forged_payload}.{signature}")


def test_a_token_signed_by_another_key_is_rejected() -> None:
    with pytest.raises(InvalidTokenError):
        validator().validate(token(key=new_key()))


@pytest.mark.parametrize("kid", ["unknown", None])
def test_unknown_or_missing_kid_is_rejected(kid: str | None) -> None:
    with pytest.raises(InvalidTokenError):
        validator().validate(token(kid=kid))


def test_a_wrong_algorithm_for_the_key_is_rejected() -> None:
    with pytest.raises(InvalidTokenError):
        validator().validate(token(alg="RS512"))


@pytest.mark.parametrize("bad", ["", "garbage", "a.b.c", "x" * 9000])
def test_malformed_tokens_are_rejected(bad: str) -> None:
    with pytest.raises(InvalidTokenError):
        validator().validate(bad)


def test_unavailable_keys_reject_the_token() -> None:
    def down() -> Any:
        raise OSError("down")

    broken = JwtValidator(JwksCache(down), issuer=ISSUER, audience=AUDIENCE, algorithms=["RS256"])
    with pytest.raises(InvalidTokenError):
        broken.validate(token())


def verifier(users: FakeUsers) -> OAuthTokenVerifier:
    return OAuthTokenVerifier(validator(), users, audience=AUDIENCE)


def test_verifier_resolves_the_user_for_a_valid_token() -> None:
    users = FakeUsers()
    access = asyncio.run(verifier(users).verify_token(token()))
    assert isinstance(access, PrincipalAccessToken)
    assert (access.user_id, access.subject, access.resource) == (USER_ID, "idp|alice", AUDIENCE)
    assert access.scopes == ["goals:read", "goals:write"]
    assert users.calls == ["idp|alice"]


def test_verifier_returns_none_and_creates_no_user_for_a_bad_token() -> None:
    users = FakeUsers()
    assert asyncio.run(verifier(users).verify_token(token(claims(aud="other")))) is None
    assert users.calls == []


def test_principal_from_a_verified_token() -> None:
    access = asyncio.run(verifier(FakeUsers()).verify_token(token()))
    principal = principal_from_access_token(access)
    assert principal.user_id == USER_ID
    assert principal.auth_method is AuthMethod.TOKEN
    assert principal.scopes == {"goals:read", "goals:write"}


@pytest.mark.parametrize(
    "access", [None, AccessToken(token="t", client_id="c", scopes=["goals:write"])]
)
def test_no_principal_without_a_verified_token(access: AccessToken | None) -> None:
    with pytest.raises(UnauthenticatedError):
        principal_from_access_token(access)


# --- HTTP behaviour -------------------------------------------------------------------------


def oauth_settings(**overrides: Any) -> Settings:
    return Settings(  # type: ignore[call-arg]
        _env_file=None,
        mcp_allowed_hosts=["testserver"],
        oauth_issuer=ISSUER,
        oauth_jwks_url="https://idp.example.test/jwks.json",
        oauth_audience=AUDIENCE,
        oauth_resource_url=AUDIENCE,
        **overrides,
    )


@pytest.fixture
def users() -> FakeUsers:
    return FakeUsers()


@pytest.fixture
def client(users: FakeUsers) -> Any:
    settings = oauth_settings()
    verifier = verifier_from_settings(settings, users, fetch=lambda: jwks((KID, KEY)))
    with TestClient(create_app(settings, token_verifier=verifier)) as test_client:
        yield test_client


def post(client: TestClient, bearer: str | None) -> Any:
    headers = {**HEADERS, **({"Authorization": f"Bearer {bearer}"} if bearer else {})}
    return client.post("/mcp", json=INITIALIZE, headers=headers)


@pytest.mark.parametrize(
    "bearer",
    [
        None,
        "garbage",
        token(claims(exp=int(time.time()) - 3600)),
        token(claims(aud="https://other-service.example.test")),
        token(key=new_key()),
    ],
    ids=["missing", "garbage", "expired", "wrong-audience", "wrong-signature"],
)
def test_bad_credentials_get_401_pointing_at_the_metadata(
    client: TestClient, bearer: str | None
) -> None:
    response = post(client, bearer)
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert (
        'resource_metadata="https://coach.example.test/.well-known/oauth-protected-resource/mcp"'
        in challenge
    )


def test_a_valid_token_is_accepted_and_the_user_is_created_once(
    client: TestClient, users: FakeUsers
) -> None:
    assert post(client, token()).status_code == 200
    assert post(client, token()).status_code == 200
    assert users.calls == ["idp|alice", "idp|alice"]  # idempotence is the directory's job


@pytest.mark.parametrize(
    "path", ["/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"]
)
def test_protected_resource_metadata_is_public(client: TestClient, path: str) -> None:
    body = client.get(path).json()
    assert body["resource"].rstrip("/") == AUDIENCE
    assert [s.rstrip("/") for s in body["authorization_servers"]] == [ISSUER.rstrip("/")]


def test_health_stays_public(client: TestClient) -> None:
    assert client.get("/health").status_code == 200


def test_tools_see_the_callers_principal_over_http(users: FakeUsers) -> None:
    verifier_ = verifier(users)
    metadata = AuthSettings(
        issuer_url=ISSUER, resource_server_url=AUDIENCE, validate_token_resource=False
    )
    server = build_server(allowed_hosts=["testserver"], auth=HttpAuth(metadata, verifier_))
    server.add_tool(
        lambda: f"{request_principal().user_id}|{sorted(request_principal().scopes)}", name="whoami"
    )
    headers = {**HEADERS, "Authorization": f"Bearer {token()}"}
    with TestClient(server.streamable_http_app()) as http:
        init = http.post("/mcp", json=INITIALIZE, headers=headers)
        headers["mcp-session-id"] = init.headers["mcp-session-id"]
        http.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers
        )
        call = http.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "whoami", "arguments": {}},
            },
            headers=headers,
        )
    assert USER_ID in call.text
    assert "goals:read" in call.text


def test_the_endpoint_fails_closed_without_oauth_settings() -> None:
    settings = Settings(_env_file=None)  # type: ignore[call-arg]
    with pytest.raises(AuthNotConfiguredError):
        create_app(settings)


def test_local_development_can_opt_out_explicitly() -> None:
    settings = Settings(_env_file=None, mcp_allowed_hosts=["testserver"], mcp_auth_disabled=True)  # type: ignore[call-arg]
    with TestClient(create_app(settings)) as http:
        assert post(http, None).status_code == 200
        assert http.get("/.well-known/oauth-protected-resource").status_code == 404


def test_app_builds_the_default_verifier_and_user_directory_from_settings() -> None:
    settings = oauth_settings(database_url="sqlite://")
    with TestClient(create_app(settings)) as http:
        assert post(http, None).status_code == 401


def test_verifier_requires_oauth_settings() -> None:
    with pytest.raises(ValueError, match="not configured"):
        verifier_from_settings(Settings(_env_file=None), FakeUsers())  # type: ignore[call-arg]


def test_a_user_directory_failure_is_not_reported_as_an_invalid_token() -> None:
    class Broken:
        def ensure_user(self, subject: str) -> str:
            raise RuntimeError("db down")

    with pytest.raises(RuntimeError):
        asyncio.run(
            OAuthTokenVerifier(validator(), Broken(), audience=AUDIENCE).verify_token(token())
        )
