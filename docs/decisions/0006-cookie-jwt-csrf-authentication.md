# ADR-0006: Cookie-Based JWT + Rotating Refresh Token Authentication & CSRF Protection

- **Status**: Accepted
- **Date**: 2026-11-26

## Context

OpsPilot needs zero-cost, locally testable user authentication and session management between a Vite React SPA (`http://127.0.0.1:5173`) and a FastAPI backend (`http://127.0.0.1:8000`) while protecting against XSS token theft, CSRF, brute-force logins, and multi-tab refresh races.

## Decision

1. **Argon2id Password Hashing (`pwdlib[argon2]`)**:
   - Hash passwords using Argon2id instead of legacy `passlib`/`bcrypt`, and run constant-time dummy verification on unknown-email login attempts.
2. **Short-Lived JWT Access Tokens (`PyJWT`) + Opaque Rotating Refresh Tokens**:
   - Issue short-lived (`15m`) HS256 JWT access tokens (`opspilot_access_token` `HttpOnly` cookie) validating `sub`, `jti`, `type="access"`, `iss`, `aud`, and `exp`.
   - Persist only SHA-256 hashes of opaque `secrets.token_urlsafe(48)` refresh tokens in `refresh_tokens`, grouped by `token_family_id`, scoped to `Path=/api/v1/auth` in an `HttpOnly` cookie.
   - Zero tokens are returned in JSON response bodies or stored in `localStorage`/`sessionStorage`.
3. **Multi-Tab Concurrent Refresh Grace Window + Reuse Detection**:
   - Serialize token rotation via PostgreSQL `SELECT ... FOR UPDATE`.
   - Allow a short (`10s`) grace window when an already-rotated token is replayed concurrently *and* its replacement token remains active—issuing a fresh access token without overwriting the browser's rotated refresh cookie or falsely revoking the family.
   - Replaying any rotated token outside the grace window—or after explicit logout—immediately revokes the entire `token_family_id`.
4. **Logout Residual Validity Window**:
   - Logout revokes the refresh token family in PostgreSQL and clears browser cookies, preventing session renewal. Already-issued stateless JWT access tokens remain valid until their short `15m` expiration (`AUTH_ACCESS_TOKEN_EXPIRE_MINUTES`).
5. **HMAC-Signed Double-Submit CSRF + Local `127.0.0.1` Consistency + Redis Rate Limiting**:
   - Use distinct 32+ char secrets (`AUTH_JWT_SECRET_KEY` != `AUTH_CSRF_SECRET_KEY`).
   - Protect `/register`, `/login`, `/refresh`, and `/logout` with `X-CSRF-Token` verified against the HMAC-signed `opspilot_csrf` cookie.
   - Standardize local dev on `127.0.0.1:5173` <-> `127.0.0.1:8000` with explicit CORS origins (`allow_credentials=True`) so `SameSite=Lax` cookies behave consistently.
   - Rate-limit login and registration attempts using local Redis (`RedisRateLimiter`).

## Consequences

- **Positive**: Strong XSS/CSRF defense, multi-tab refresh resilience, atomic user+organization+owner registration, and zero paid auth dependencies.
- **Negative**: Requires matching `127.0.0.1` hostname in local dev and leaves at most a 15-minute residual access-JWT window after logout unless a Redis token denylist is added later.
