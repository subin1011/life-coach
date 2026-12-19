# ADR-0002: Login is required everywhere; only goal data stays local

Status: Accepted (answers D2)

## Context
Identity is needed for skill packs, reminders and abuse limits, whichever store holds the goals.
Making login optional for local users would create a second, weaker product path.

## Decision
- Every user authenticates, including users who keep goals locally.
- Authentication gates identity and entitlements only. The token never authorises uploading local
  goals; the local server sends no local goal content to the cloud unless the user explicitly asks for a
  copy. A read-only combined view (D3) sends only the token and filters, never local goal text.
- We validate tokens issued by an external identity provider (OAuth 2.1 resource server) and do
  not build an authorization server (D5).

## Consequences
- No anonymous mode, so rate limits and audit logs always have a principal.
- Offline use is limited to what works without refreshing entitlements.
- Local goal content must not be written to logs, telemetry or reminder payloads.
