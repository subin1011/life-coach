# Identity provider setup (OAuth scopes)

Life Coach never issues tokens (see [ADR-0001](adr/0001-two-mcp-servers.md)). The remote `/mcp`
endpoint is an OAuth 2.1 *resource server*: it accepts bearer JWTs from an identity provider (IdP)
you operate or subscribe to, such as Auth0, Okta, Keycloak, Entra ID or Cognito.

## 1. Register the API (resource)

Create an API/resource in the IdP whose identifier is the URL clients connect to, for example
`https://coach.example.com/mcp`. Use asymmetric signing (RS256 or ES256) and enable JWKS.

| Life Coach setting | Value |
| --- | --- |
| `LIFECOACH_OAUTH_ISSUER` | the IdP issuer URL, exactly as in the token's `iss` |
| `LIFECOACH_OAUTH_JWKS_URL` | the IdP's JWKS URL |
| `LIFECOACH_OAUTH_AUDIENCE` | the API identifier; must equal the token's `aud` |
| `LIFECOACH_OAUTH_RESOURCE_URL` | the public URL of `/mcp` (advertised in the 401 challenge) |
| `LIFECOACH_OAUTH_ALGORITHMS` | optional; default `["RS256","ES256"]` |

Without these the endpoint refuses to start (`LIFECOACH_MCP_AUTH_DISABLED=true` is for local
development only and cannot be combined with them).

## 2. Define the scopes

Add these permissions to the API (the goal, progress and reminder tools arrive in later tasks;
define the scopes now so tokens are ready). A client only gets the ones the user consents to and the IdP
policy allows.

| Scope | Allows |
| --- | --- |
| `goals:read` | View goals, milestones and domains |
| `goals:write` | Create, change and archive goals and milestones |
| `progress:read` | View progress and weekly reviews (these include each goal's title and why, so it also reveals goal contents) |
| `progress:write` | Record check-ins |
| `reminders:manage` | View and change reminders |
| `data:export` | Download a copy of all your data (`export_my_data`) |
| `data:delete` | Permanently erase all your data (`delete_my_data`); grant it only to clients you trust with that, and never by default |

Life Coach reads scopes from the `scope` claim (space separated, RFC 9068) or `scp` (string or
list). Grant read scopes by default for a read-only assistant; add the write scopes only for
clients that should change data. Scopes limit the *kind* of action; whose data is touched always
comes from the token's `sub`, never from a scope or a tool argument.

## 3. Register the client

MCP clients should use the authorization-code flow with PKCE. Enable Dynamic Client Registration
or pre-register the client, and allow its redirect URI. Tokens must carry the API as `aud`; a
token minted for another service is rejected.

## 4. Behaviour to expect

- No token, or an invalid/expired/wrong-audience token: HTTP `401` with a `WWW-Authenticate` header
  pointing at `/.well-known/oauth-protected-resource/mcp`.
- A valid token missing the tool's scope: the tool call returns an error whose text names the
  missing scope (`Missing required scope: goals:read.`; it maps to the `FORBIDDEN` code).
  Scopes are read from the token sent with each call, so a refreshed or down-scoped token takes
  effect immediately, even inside an existing MCP session. The connection stays open and other tools keep working.
- `ping` needs no scope. Every other tool declares one; adding a tool without declaring its scope
  fails at registration, and the app refuses to start if any registered tool declares no scope.
- The local stdio server has no login; its single local user holds every scope.

## 5. Checklist

1. `iss` and `aud` match the settings exactly (watch trailing slashes).
2. Tokens are signed RS256/ES256 and have a `kid` that appears in the JWKS.
3. `sub` is stable per person; it becomes the user's identity.
4. Access tokens are short-lived (5-60 minutes); refresh tokens stay at the client.
5. Test with a token that has no scopes: `ping` works, goal tools answer `Missing required scope`.
