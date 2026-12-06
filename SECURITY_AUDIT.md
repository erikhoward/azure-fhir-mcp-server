# Security audit — azure-fhir-mcp-server 1.2.0

Date: 2026-12-06
Tree: `main` at `17a2e00` (merge of PR #7, `f387f58`)
Scope: this repository and the dependencies pinned in `uv.lock`. Product code was not changed.
Public advisory API: `repos/erikhoward/azure-fhir-mcp-server/security-advisories` returned no published advisories. GHSA-84p2-6963-4wx5 was reviewed through the merged PR #7 fix and the current tree. Private vulnerability reporting is enabled (issue #6).

This document is for the maintainer. It names the vulnerable paths and the fixes. It is not a turnkey exploit.

## Verdict on PR #7

**The fail-closed fix holds for the packaged entry point. It does not hold for every way this process can be served, and the localhost opt-in is not a complete network boundary.**

What holds, and was re-checked in `tests/test_security_audit.py` and the existing `tests/test_server_main.py`:

- `azure-fhir-mcp-server` / `server.main()` with `HTTP_TRANSPORT=true` and `USE_FAST_MCP_OAUTH_PROXY` not `true` raises `ValueError` (`Refusing to start`) before `mcp.run`. `FASTMCP_HOST=0.0.0.0` does not open a socket on that path (`server.py` 744–804).
- `ALLOW_UNAUTHENTICATED_LOCALHOST=true` is the only opt-in. It passes `host="127.0.0.1"` explicitly, so `FASTMCP_HOST` cannot widen that bind (`server.py` 42–43, 759–800).
- Boolean flags are `true` only after `.lower() == "true"`. `1`, `yes`, `on`, and padded `true` stay off (`server.py` 24–40).
- Empty `clientId` / `clientSecret` / `tenantId` with the OAuth flag set abort import. Pinned `AzureProvider` raises `ValueError: client_id is required` (`server.py` 67–71).
- Stdio (`HTTP_TRANSPORT` unset or false) does not listen. That is the default.
- This file registers no health or debug route. `main()` starts one transport: streamable HTTP (`transport="http"`) or stdio. It does not start the legacy SSE transport.
- This file never compares a secret with `==`. Bearer checks, when OAuth is on, are FastMCP `RequireAuthMiddleware` plus Authlib JWT verification. Issuer and audience comparisons in the library are non-secret claim checks.

What does not hold:

- The gate lives only in `main()`. The module-level `mcp` object is still built with no auth whenever the OAuth flag is off (`server.py` 94–99). `fastmcp run <server.py> --transport http` and `--transport sse` call `FastMCP.run_async` and never call `_http_bind_host()`. `--host 0.0.0.0` is then honored by Uvicorn. That is the original missing-auth exposure, reached through FastMCP’s runner instead of `HTTP_TRANSPORT`.
- The localhost opt-in still has no `Host` / `Origin` check. Pinned `mcp` 1.16.0 is CVE-2025-66416: DNS rebinding against an unauthenticated localhost HTTP MCP server. Binding `127.0.0.1` does not close that issue. Chromium Private Network Access blocks many browser cases; the SDK bug is still present.
- OAuth mode authenticates the HTTP request, then the pinned SDK and the redirect configuration weaken that control. See findings H2 and H3.

## Method

- Read `server.py`, `catalog.yaml`, tests, README, env samples, VS Code config, and the devcontainer.
- Read FastMCP `2.12.5.dev63` at lock commit `82cf3888dd843534e21b41b000162db867866183` (`http.py`, `AzureProvider`, `OAuthProxy`, `redirect_validation.py`, `JWTVerifier`, `cli/run.py`, resource templates, settings).
- `pip-audit` 2.10.1 against the locked PyPI set (`uv export --no-dev --no-hashes`, git `fastmcp` line excluded because the tool cannot hash it).
- `bandit` 1.9.4 on `src/` (one low, false positive).
- Local proofs: URL normalization through `requests` 2.32.3, FastMCP `{id}` matching plus `unquote`, redirect allow-list behavior, and whether `Authorization` survives redirects. Those proofs are `tests/test_security_audit.py`.
- `uv run pytest tests/` with the FHIR env vars the suite expects: 104 passed.

No live Azure tenant was contacted. No product code was modified.

## Findings

| ID | Severity | Topic |
|----|----------|--------|
| H1 | High | Fail-closed gate is skipped by the FastMCP runner |
| H2 | High | OAuth client redirect URIs are unrestricted, and upstream tokens are returned to the client |
| H3 | High | Pinned MCP SDK: DNS rebinding and session-id confusion |
| H4 | High | Resource id is concatenated into the FHIR URL |
| H5 | High | `fastmcp` is a floating git dependency |
| M1 | Medium | FHIR error bodies and search parameters are logged and echoed |
| M2 | Medium | No application authorization beyond “has a token” / “can spawn the process” |
| M3 | Medium | `fhirUrl` is not checked; redirects are followed |
| M4 | Medium | No rate limiting; public OAuth routes sit on vulnerable HTTP parsers |
| M5 | Medium | HTTP OAuth defaults to cleartext localhost metadata |
| M6 | Medium | Client secret is documented as a plaintext MCP env value |
| M7 | Medium | Other vulnerable pinned dependencies |
| M8 | Medium | No CI, no dependency scan, no container or workflow hardening |
| L1 | Low | Whitespace-only Azure credentials pass startup |
| L2 | Low | `main()` is invoked twice |
| L3 | Low | Port is not range-checked |
| L4 | Low | `load_dotenv()` reads the working directory |
| L5 | Low | Sample `fhirUrl` omits `/fhir` |
| L6 | Low | Devcontainer publishes port 9002 |
| L7 | Low | Catalog `handler` paths are imported and called |
| L8 | Low | `LOG_LEVEL` is documented and ignored |
| I1 | Info | Stdio trusts the local client |
| I2 | Info | Controls that held |

### H1 — FastMCP’s runner bypasses the fail-closed gate

**Where:** `src/azure_fhir_mcp_server/server.py` 94–99 (unauthenticated `FastMCP(...)`) and 774–804 (`_http_bind_host` is called only from `main()`). Pinned FastMCP `src/fastmcp/cli/run.py` loads that object and calls `run_async`. `run_async` (`server.py` in FastMCP, around the `transport is None` default) treats `http`, `sse`, and `streamable-http` as listen modes. Default host in that revision is `127.0.0.1` (`settings.py` 227) unless `--host` or `FASTMCP_HOST` is set.

**Impact:** `fastmcp run src/azure_fhir_mcp_server/server.py --transport http --host 0.0.0.0` (and the same with `--transport sse`) serves every tool with the process Azure credential and no MCP authentication. `HTTP_TRANSPORT` is ignored. This is the GHSA condition through the framework’s normal launcher. The console script `azure-fhir-mcp-server` is not affected.

**Proof:** `test_framework_runner_skips_the_bind_gate` calls `mcp.run_async(transport="http"|"sse", host="0.0.0.0")` and shows `_http_bind_host` is not used. `mcp.auth` is `None` in client-credentials mode.

**Fix:** Put the check on the object that actually listens, not only in `main()`. For example, refuse to construct an unauthenticated `FastMCP` unless the localhost opt-in is set, and wrap `run` so any HTTP or SSE transport hits the same rule. Document that `fastmcp run` is unsupported until that exists. Do not leave a global `mcp` that the CLI can serve.

### H2 — Unrestricted OAuth redirect, and the client receives the Azure token

**Where:** `server.py` 71–89. `AzureProvider(...)` is called without `allowed_client_redirect_uris`. In the pinned library that argument defaults to `None`. `validate_redirect_uri` (`fastmcp/server/auth/redirect_validation.py` 48–51) returns true for every URI when the pattern list is `None`. The proxy stores `client_redirect_uri` and later sends `RedirectResponse` there (`oauth_proxy.py` 550 and 1065–1081). `exchange_authorization_code` returns `OAuthToken(**idp_tokens)` (`oauth_proxy.py` 725), so the MCP client receives the upstream Azure access token and a refresh token when Azure issues one.

The OAuth-proxy docstring says `None` means localhost-only. The code does the opposite. `AzureProvider`’s own docstring matches the code: `None` allows all URIs.

**Impact:** Any client that can reach the HTTP listener can register a redirect URI of its choosing. A user who completes Entra login for that client hands the client an Azure token for this app. This server then performs OBO with that token and reads FHIR as the user. Refresh tokens, when present, outlive the access token. There is no `allowed_client_redirect_uris` in `.env.oauth.example` or the README, so every deployment that follows the docs is in this state.

`token_endpoint_auth_method` for dynamically registered clients is `"none"` (`oauth_proxy.py` 491), which is normal for a public MCP client and means possession of the code and PKCE verifier is enough to redeem it.

**Proof:** `test_unset_patterns_allow_any_client_redirect`.

**Fix:** Pass an explicit allow-list. Default it to loopback (`http://127.0.0.1:*`, `http://localhost:*`) and require an operator list when `FASTMCP_SERVER_AUTH_AZURE_BASE_URL` is not loopback. Prefer a FastMCP release that issues its own tokens instead of returning the IdP token response. Upgrade Authlib with that bump (M7 / the JWT advisories below).

### H3 — Pinned `mcp` 1.16.0 is missing two server-side fixes

**Where:** `uv.lock` package `mcp` version `1.16.0`. This server does not set `TransportSecuritySettings`, `host_origin_protection`, or `stateless_http`. `main()` calls `mcp.run(transport="http")` (`server.py` 789–792), which is stateful streamable HTTP. The localhost opt-in uses the same transport (`server.py` 796–800).

| Advisory | Applies here? | Why |
|----------|----------------|-----|
| CVE-2025-66416 / GHSA-9h52-p55h-vw2f (fix `mcp` 1.23.0) | Yes, to the opt-in | Unauthenticated localhost streamable HTTP or SSE without DNS-rebinding protection. A malicious site that rebinds to `127.0.0.1` can call tools. The FHIR call then uses this process’s client-credentials token. |
| CVE-2026-52869 / GHSA-jpw9-pfvf-9f58 (fix 1.27.2) | Yes, to OAuth HTTP | Stateful SSE and streamable HTTP route by session id and do not check that the bearer is the principal that created the session. A learned session id is enough to send JSON-RPC on that session. |
| CVE-2026-59951 (fix 1.30.0 or 2.2.0) | Yes, as DoS | Stateful streamable HTTP does not reap sessions. A client that can reach the endpoint can grow memory. On the opt-in, that client is unauthenticated. |
| CVE-2026-116684 (audience not checked by the SDK helper) | Mitigated in this setup | `AzureProvider` sets `audience=client_id` and `JWTVerifier.load_access_token` rejects a mismatched `aud` (`jwt.py` 406–435 in the pinned FastMCP). Keep that check across upgrades. |
| CVE-2026-59950 (WebSocket transport) | No | This server does not mount `mcp.server.websocket`. |
| CVE-2026-116685, CVE-2026-116686, CVE-2026-115563 | No, server-side | Those are MCP *client* bugs (redirects, `outputSchema` `$ref`, OAuth metadata). This repository is the server. |

**Impact:** The opt-in is remotely reachable from a browser that does not enforce private-network preflight, using the app’s FHIR credential. OAuth mode can be session-hijacked if the session id leaks (logs, a shared client, a local process). Neither bug is fixed by PR #7.

**Fix:** Upgrade `mcp` to a release that contains 1.30.0’s server fixes (or the current 2.x line FastMCP actually supports) and enable host and origin protection on every HTTP bind, including `127.0.0.1`. Consider `stateless_http=True` so there is no session id to steal. Do not treat “bound to loopback” as the security control.

### H4 — Resource identifiers are written into the request URL

**Where:** `server.py` 387–395 (`_fetch_fhir_resource`) and the detail handler at 495–496. The id is interpolated:

```text
{FHIR_URL}/{resource_type}/{resource_id}
```

Nothing checks the FHIR id grammar (`[A-Za-z0-9\-\.]{1,64}`). `requests.get` is called with that string.

FastMCP’s `{id}` template is `[^/]+`, so a literal slash does not match. The matcher then `unquote`s the capture (`fastmcp/resources/template.py` 57 and 79). A resource URI whose id is percent-encoded therefore becomes a path or a query before this server sees it.

`requests` 2.32.3 then normalizes `.` and `..`. Measured:

| Id after unquote | URL `requests` actually sends |
|------------------|-------------------------------|
| `../Observation/1` | `{base}/Observation/1` |
| `../$export` | `{base}/$export` |
| `../../metadata` | `https://host/metadata` (leaves the `/fhir` prefix) |
| `x?_include=Patient:link` | path `.../Patient/x` plus that query |

The host stayed `workspace.fhir.azurehealthcareapis.com` for those payloads, for `https://evil.example/...` embedded in the path, and for an `@evil.example` userinfo trick. CR, LF, and NUL were percent-encoded by `requests`, so header injection did not survive this version. A double-encoded dot segment was not fully decoded.

`search_fhir` is safer: `resource_type` must be in the catalog (`server.py` 657–662) and parameters go through `params=`, which `requests` encodes. `test_search_tool_rejects_a_resource_type_outside_the_catalog` covers the allow-list. The 85 detail resources do not use that allow-list. Collection filters go through `parse_qs` and `params=` (`server.py` 501–529), which is the right shape; detail reads do not.

**Impact:** A MCP client, including a model following untrusted text, can turn a “read this Patient” into a read of another resource type, a Patient `$everything`, a system `$export`, or a path outside `/fhir` on the same host. The Azure bearer for the FHIR audience is attached. This is not off-host SSRF with `requests` 2.32.3. It is a broken allow-list on the FHIR host. `$export` is a bulk dump when the app registration is allowed to export. Prompt injection matters because the caller is usually an LLM.

**Proof:** `test_template_unquotes_percent_encoded_slashes`, `test_detail_id_traverses_to_another_resource`, `test_detail_id_can_inject_a_query_string`.

**Fix:** Reject ids that are not a single FHIR id token. Build the path with `urllib.parse.quote(resource_id, safe="")` anyway. Do not let the client choose `$` operations. Pass `allow_redirects=False` (see M3).

### H5 — `fastmcp` tracks git `main`

**Where:** `pyproject.toml` 27: `fastmcp @ git+https://github.com/jlowin/fastmcp.git@main`. `uv.lock` 375–377 pins commit `82cf388` (`2.12.5.dev63`). README install paths include `pip install -e ".[dev]"` and `uvx`, which do not have to honor this checkout’s lock. The published project metadata allows direct git references (`allow-direct-references`).

**Impact:** The HTTP authentication stack is whatever `main` is at install time. A bad or compromised commit becomes the token verifier for every FHIR call. The locked commit is also a dev snapshot, not a release, and it is the revision the findings above were confirmed against.

**Fix:** Depend on a released `fastmcp` version (and a matching `mcp`) from PyPI, pin it in `pyproject.toml`, and upgrade deliberately. Re-check H2 and H3 after the bump; later FastMCP added host/origin protection and changed redirect defaults, but those features do nothing until this server turns them on.

### M1 — PHI and tokens can land in logs and in the MCP error channel

**Where:**

- `server.py` 406–410, 453–457, 677–681: `response.text` is logged at error and sent with `ctx.error`.
- `server.py` 672: search parameters are sent with `ctx.info` (`name`, `identifier`, `birthdate`, and anything else the model passed).
- `server.py` 314–320 and 366–375: MSAL `error_description` is included in the exception text, which is then logged (`352–353`, `380–383`).
- `get_user_info` (`721–725`) returns `sub`, email, and name to the client. That is intended; do not also log the token object.

Successful resource bodies are not written with `logger`. The failure path is the leak. FHIR `OperationOutcome` diagnostics often echo the submitted identifier.

**Proof:** `test_error_body_is_logged_and_returned_to_the_client`.

**Fix:** Log the resource type, status code, and a correlation id. Return a short error to the client. Do not log `response.text`, search parameter values, or exception strings that may contain assertions. Uvicorn’s access log will also record `/auth/callback?code=...` unless it is configured to drop query strings.

`bandit` B105 on `server.py` 343 (`raw_user_token == 'None'`) is a false positive. That comparison is against the literal `None`, not a password.

### M2 — Authentication is not authorization

**Where:** `search_fhir` (`623–702`) and every catalog resource. There is no role, group, patient, or compartment check. `required_scopes` defaults to `user_impersonation` (`server.py` 83–85). Client-credentials mode (`357–378`) uses one service principal for every caller. OBO mode (`299–320`) sends the user token to Entra and uses whatever FHIR scope `FHIR_SCOPE` or `{fhirUrl}/.default` expands to (`255–269`).

**Impact:**

- Stdio: anyone who can talk to the process can read every catalog type the app registration can read. That is 85 resource types, collection and detail (`catalog.yaml`, all handlers `builtin_collection` or `builtin_detail`). Empty `search_fhir` parameters list a resource type. `_include` / `_revinclude` are passed through on purpose.
- HTTP OAuth: any Entra user who can obtain `user_impersonation` on this app gets the same tools. Data-plane limits exist only if Azure FHIR RBAC on the OBO token is tight. This server will not notice a missing role claim.

A model that reads untrusted text can call these tools. That is an accepted property of an MCP tool only if the credential is already limited to one patient or one user and the operator expects broad read.

**Fix:** For OAuth, require a role or group claim before any tool runs, and do not default the OBO scope to `/.default` unless that is a deliberate “all granted permissions” choice. For clinical tools, require a patient reference and cap `_count` (the catalog text says 1000; the code does not enforce it). Keep client-credentials mode on stdio only, which PR #7 already tries to do, and say so as a product limit rather than as user isolation.

One `ConfidentialClientApplication` and one `SerializableTokenCache` are process-wide (`249–252`, `273–296`). `acquire_token_on_behalf_of` in MSAL 1.34.0 returns the token endpoint response for that assertion. This review did not show a cross-user cache hit. Before a multi-user HTTP deployment, confirm MSAL’s assertion cache key with a two-user test.

### M3 — `fhirUrl` is trusted, and redirects keep the bearer on the same host

**Where:** `server.py` 23–33 and 255–260. The only check is that `fhirUrl` is set. Scheme, host, and trailing path are not checked. The bearer from MSAL is sent to that URL (`390–395`). `FHIR_SCOPE` can name a different audience than the URL, in which case a token for the real FHIR API is sent wherever `fhirUrl` points. `MSAL_AUTHORITY` (`286–287`) can point the client secret at a different token endpoint. Both are operator environment variables.

`requests.get` does not pass `allow_redirects=False`. On `requests` 2.32.3 a cross-host redirect drops `Authorization`. A same-host redirect keeps it. `test_cross_host_redirect_drops_authorization` and `test_same_host_redirect_keeps_authorization` record that. An open redirect on the FHIR host can still move the bearer to another path on that host. `requests` 2.32.3 is also CVE-2024-47081 (`.netrc` leak, fixed in 2.32.4). This server does not configure `.netrc`; a developer machine that has one is exposed if a crafted URL is ever requested.

**Fix:** Require `https`. Pin the host to the host of the token scope. Set `allow_redirects=False`. Do not honor `MSAL_AUTHORITY` outside `https://login.microsoftonline.com/{tenant}`. Upgrade `requests` (M7).

### M4 — No rate limit, and the HTTP stack has known parser bugs

**Where:** This server never calls FastMCP’s `RateLimitingMiddleware`. OAuth metadata, dynamic client registration, the callback, and the token endpoint are unauthenticated by design (`fastmcp/server/http.py` 282–301 adds those routes beside the protected MCP route).

Pinned parsers on that surface:

- `starlette` 0.46.2: CVE-2025-54121 (multipart blocks the event loop), CVE-2025-62727 (quadratic `Range` handling on `FileResponse`; this app does not obviously serve files), CVE-2026-48710 / GHSA-86qp-5c8j-p5mr (`Host` is copied into `request.url`). Fix line is Starlette 1.3.1 for the latest of these.
- `python-multipart` 0.0.20: several multipart and form DoS fixes through 0.0.31. The upload path-traversal advisory (CVE-2026-24486) needs a non-default upload directory this server does not set.

**Impact:** A client that can reach the port can burn CPU and memory. On the localhost opt-in that client is the browser case from H3. On OAuth mode the public auth routes are enough; the MCP route itself needs a token first.

**Fix:** Upgrade Starlette and `python-multipart` with the MCP SDK bump. Add a rate limit on the HTTP app. Keep the MCP route behind auth.

### M5 — OAuth base URL defaults to HTTP

**Where:** `server.py` 76–77, default `http://localhost:{FASTMCP_HTTP_PORT}`. `.env.oauth.example` 17 uses the same. The listener is plain Uvicorn HTTP. When OAuth is on, `main()` does not pass `host`, so FastMCP’s default `127.0.0.1` applies unless `FASTMCP_HOST` says otherwise (`server.py` 788–792).

**Impact:** On loopback this matches local MCP clients. If `FASTMCP_HOST` is `0.0.0.0` and the base URL is changed to an `http://` public name, authorization codes and tokens cross the network in the clear, and H2’s redirect policy applies to every client that can route to that host.

**Fix:** If the bind host is not loopback, require `https://` for `FASTMCP_SERVER_AUTH_AZURE_BASE_URL` and terminate TLS. Do not advertise `http://localhost` while listening on a public interface.

### M6 — The client secret is a plaintext config value

**Where:** README 35–40 and 191–208, `.env.example`, `.env.oauth.example`. The supported setup puts `clientSecret` in `mcp.json` or `claude_desktop_config.json`. `.gitignore` ignores `.env`. The examples use placeholders; no live secret is in the tree.

**Impact:** The secret sits in a user profile file and in the process environment. It is the key for the FHIR service principal in stdio mode. Theft of that file is theft of the data the app can read.

**Fix:** Prefer a certificate credential or a managed identity, and a secret store rather than a JSON config. Restrict the app registration to the minimum FHIR roles. Rotate any secret that has lived in a desktop config.

### M7 — Other pinned vulnerabilities

`pip-audit` 2.10.1 reported 131 rows in 15 packages. Many rows are the same CVE under a second id. Deduped items that matter here, beyond H3 and the Authlib notes in H2:

| Package | Pinned | Notes | Fix at or after |
|---------|--------|-------|-----------------|
| `authlib` | 1.6.5 | JWT verification for AzureProvider. Advisories include `alg: none` (CVE-2026-28802), JWK header injection when `key=None` (CVE-2026-27962), and JWS JSON deserialize without a signature check (CVE-2026-96760). `JWTVerifier` passes a JWKS key rather than `None`, so not every advisory is necessarily reachable. The library is still the auth boundary. | 1.9.1 |
| `cryptography` | 46.0.2 | Name-constraint and OpenSSL wheel issues used by MSAL and Authlib. | 48.0.1, later 50.0.0 for the newest PKCS#7 note |
| `certifi` | 2025.4.26 | PYSEC-2026-4320: a bundled root with compromised intermediates. TLS to Entra and to the FHIR host trusts that store. | 2026.10.18 |
| `pyjwt` | 2.10.1 | Used by MSAL, not by FastMCP’s verifier. Several signature-handling advisories through 2.15.0. | 2.15.0 |
| `requests` | 2.32.3 | CVE-2024-47081 `.netrc`; CVE-2026-25645 is a zip helper this server does not call. | 2.33.0 |
| `urllib3` | 2.4.0 | Decompression-chain and redirect-header advisories. The FHIR client uses `requests`, which uses this. | 2.8.0 |
| `idna` | 3.10 | CVE-2026-45409 CPU blow-up on crafted Unicode. Low practical exposure. | 3.15 |
| `python-dotenv` | 1.1.0 | CVE-2026-28684 is `set_key` / `unset_key` following symlinks. This server only calls `load_dotenv()`. Not reachable. | 1.2.2 if those helpers are ever used |
| `pygments`, `werkzeug`, `dnspython` | various | Transitive, not on the FHIR request path. Upgrade with the lockfile. | as reported |

`pip-audit` could not evaluate the git `fastmcp` distribution itself. Its Python dependencies are in the table.

**Fix:** Regenerate the lock against patched releases. Do not stay on `mcp` 1.16.0 to satisfy an old FastMCP git snapshot.

### M8 — Nothing runs this audit in CI

There is no `.github/workflows`, no `Dockerfile`, and no dependency-review config. `bandit` and `pip-audit` are not invoked anywhere. A regression of H1 would be invisible.

**Fix:** Add a workflow that runs `pytest` and `pip-audit` (or `uv` with a vulnerability gate) on pull requests. Fail on new high advisories in `mcp`, `authlib`, `cryptography`, and `requests`.

### L1 — Whitespace credentials are treated as configured

**Where:** `server.py` 67–69 uses `os.environ.get("clientId") or ""`. A single space is truthy, so it is passed through. Pinned `AzureProvider` only rejects empty strings (`if not settings.client_id`). `test_whitespace_oauth_credentials_are_accepted` shows import succeeds and `mcp.auth` is set.

**Impact:** The process listens with a JWT audience of `" "`. Real Entra tokens will not match. This is fail-closed at request time, not at startup. It is still a misconfiguration that looks authenticated.

**Fix:** Reject blank-after-strip values before constructing `AzureProvider`.

### L2 — `main()` runs twice

**Where:** `server.py` 808–810.

```python
if __name__ == "__main__":
    main()
    main()
```

`mcp.run` blocks, so the second call waits until the first returns. After a clean shutdown the server starts again, still under the same gate. Not a bypass. Remove the second call so a shutdown stays down.

### L3 — The port check accepts values Uvicorn will not bind usefully

**Where:** `server.py` 59–62. `isdigit()` accepts `0`, `0009002`, and integers above 65535. Port `0` asks the kernel for a random port, which is easy to miss in a firewall rule.

**Fix:** Require `1 <= port <= 65535`.

### L4 — `.env` is loaded from the current directory

**Where:** `server.py` 15, `load_dotenv()` with the default override behavior (existing variables win). A start in an untrusted working directory can supply `fhirUrl`, `clientSecret`, or `MSAL_AUTHORITY` when those variables are unset.

**Fix:** Load a single explicit path, or require the variables to be present in the environment and skip `load_dotenv()` in production.

### L5 — Sample FHIR URL does not match the README

**Where:** `.env.example` 2 is `https://your-fhir-server.azurehealthcareapis.com` with no `/fhir`. README 36 and `.env.oauth.example` 5 include `/fhir`. The scope default is `{fhirUrl}/.default` (`255–260`). A copy of the shorter sample asks Entra for a different audience and calls a different path.

**Fix:** Make the three samples the same URL, including `/fhir` if that is the real base.

### L6 — The devcontainer forwards 9002

**Where:** `.devcontainer/devcontainer.json` 48–55. `forwardPorts` publishes the MCP port from the container. Combined with H1 or the localhost opt-in, the host can reach a server the operator thought was container-local.

**Fix:** Do not forward 9002 unless OAuth is on. Do not use the unauthenticated opt-in inside a forwarded devcontainer.

### L7 — A catalog `handler` string is imported and called

**Where:** `server.py` 543–575 and 610–611. `importlib.import_module` plus `getattr` runs whatever `module:function` the YAML names. The shipped catalog is only `builtin_collection` and `builtin_detail` (85 of each). `yaml.safe_load` is used (`120`), so YAML deserialization itself is not code execution.

**Impact:** Editing `catalog.yaml` to a non-builtin handler is remote code execution at startup, by design of the extension point. Anyone who can change that file can already change the program.

**Fix:** If custom handlers stay, allow-list the module prefix. Do not document the file as safe to accept from an untrusted source.

### L8 — `LOG_LEVEL` does nothing

**Where:** README 112. `server.py` 18 sets `logging.INFO` and never reads `LOG_LEVEL`. The VS Code launch config sets `LOG_LEVEL=DEBUG` (`.vscode/launch.json` 14). Operators cannot raise or lower verbosity with the documented variable. That accidentally avoids a debug mode; it also means the documented control is false.

**Fix:** Honor `LOG_LEVEL` for the application logger only, and keep FHIR bodies out of every level (M1). FastMCP `FASTMCP_DEBUG=true` turns on Starlette debug tracebacks in the pinned settings; leave it off.

### I1 — Stdio is an open MCP endpoint on purpose

`HTTP_TRANSPORT` defaults false. `main()` then calls `mcp.run()` with no transport, and the pinned FastMCP defaults that to stdio, not to `FASTMCP_TRANSPORT`. A local MCP host that can spawn the process gets the service principal’s FHIR access. PR #7 did not change that, and it should not be described as user authentication. The dangerous case is H1, where that same unauthenticated object is placed on a TCP port.

### I2 — Controls that held

- PR #7’s `main()` path refuses unauthenticated HTTP, including when `FASTMCP_HOST=0.0.0.0`.
- The localhost opt-in cannot be widened by `FASTMCP_HOST`.
- Non-`true` boolean strings do not enable HTTP, OAuth, or the opt-in.
- Empty OAuth client material fails closed at import.
- No health route, no debug route, and no SSE listener in `main()`.
- No secret comparison in this repository.
- `search_fhir` rejects resource types that are not in the catalog, before it requests a token.
- Collection search parameters are passed as `params`, not concatenated into the path.
- `yaml.safe_load`.
- `requests` timeout is 30 seconds. TLS verification is left on.
- Tools are read-only. The catalog has no create, update, or delete handler.
- `.env` is gitignored. Samples use placeholders.
- Off-host SSRF via the resource id was not achieved against `requests` 2.32.3. Cross-host redirects drop `Authorization` on that version.
- CVE-2026-116684’s missing audience check is implemented in this server’s `AzureProvider` / `JWTVerifier` configuration.
- The WebSocket MCP transport and the MCP client redirect advisories are not on this server’s path.

## Suggested order of work

1. Close H1 by enforcing the auth rule inside every listen path, then add a test that `run_async(transport="http")` raises when OAuth is off and the opt-in is off.
2. Set `allowed_client_redirect_uris` (H2) and quote-and-allow-list resource ids (H4).
3. Replace the git `fastmcp` pin with a current release and upgrade `mcp`, `authlib`, `cryptography`, `certifi`, `pyjwt`, `requests`, `urllib3`, `starlette`, and `python-multipart` together (H3, H5, M7). Turn on host/origin protection.
4. Stop logging FHIR bodies (M1) and decide the authorization story in M2 before any non-loopback deploy.
5. Add the CI gate in M8.

## Tests added

`tests/test_security_audit.py` records the behavior above. It does not listen with a real FHIR credential. `uv run pytest tests/` — 104 passed — with `fhirUrl`, `tenantId`, `clientId`, and `clientSecret` set to the mock values the existing suite uses.
