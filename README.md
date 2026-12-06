# Azure AHDS FHIR MCP Server 🚀

A Model Context Protocol (MCP) server implementation for Azure Health Data Services FHIR (Fast Healthcare Interoperability Resources). This service provides a standardized interface for interacting with Azure FHIR servers, enabling healthcare data operations through MCP tools.

[![License](https://img.shields.io/github/license/erikhoward/azure-fhir-mcp-server)](https://opensource.org/licenses/MIT) [![Python Version](https://img.shields.io/badge/python-3.13%2B-blue.svg)](https://www.python.org/) [![MCP](https://img.shields.io/badge/MCP-compatible-green.svg)](https://github.com/modelcontextprotocol/spec)

## Setup 🛠️

### Installation 📦

Requires Python 3.13 or higher and `uv`.

Install [uv](https://docs.astral.sh/uv/getting-started/installation/) first.

### Configuration ⚙️

See the FastMCP guidance on `mcp.json` here: [https://gofastmcp.com/integrations/mcp-json-configuration](https://gofastmcp.com/integrations/mcp-json-configuration)

#### Client Credentials Flow (default):

- Used for service-to-service authentication
- Leave `USE_FAST_MCP_OAUTH_PROXY=false`
- Keep `HTTP_TRANSPORT=false` to use stdio transport. This mode does not open a network port.
- Uses Azure AD client credentials flow

```json
{
    "mcpServers": {
        "fhir": {
            "type": "stdio",
            "command": "uvx",
            "args": [
                "azure-fhir-mcp-server"
            ],
            "env": {
                "fhirUrl": "https://your-fhir-server.azurehealthcareapis.com/fhir",
                "clientId": "your-client-id",
                "clientSecret": "your-client-secret",
                "tenantId": "your-tenant-id"
            }
        }
    }
}
```

#### OAuth On-Behalf-Of Flow:

##### Create the Azure App Registration

The OAuth on-behalf-of flow requires a confidential Azure AD application that represents the MCP server.

1. In the Azure portal, go to **Microsoft Entra ID ➜ App registrations ➜ New registration**. Give it a descriptive name such as `FHIR-MCP-Server`, set **Supported account types** to *Single tenant*, and leave the redirect URI unset for now.
2. After the app is created, capture the generated `Application (client) ID` and `Directory (tenant) ID` for later use.
3. Under **Expose an API**, select **Set** for the Application ID URI and accept the suggested value `api://{appId}`. Add a scope named `user_impersonation` with admin consent display/description also set to `user_impersonation`.
4. Under **Certificates & secrets**, create a **New client secret** (for example `FHIR-MCP-Secret-New`). Copy the secret value immediately; it is required for the MCP server `clientSecret` setting.
5. Under **Authentication**, add the following Web redirect URIs to support the FastMCP OAuth proxy:
    - `http://localhost:9002/auth/callback`
    Ensure **Default client type** remains *No* so the app stays confidential.
6. Under **API permissions**, choose **Add a permission ➜ APIs my organization uses**, search for your Azure Health Data Services FHIR server, and add the delegated scopes required for your scenario. Grant admin consent so the FastMCP proxy can request tokens without an interactive prompt.

- Environment variables:
    - Set `USE_FAST_MCP_OAUTH_PROXY=true` (required whenever the server listens over HTTP)
    - Set `HTTP_TRANSPORT=true`

- Start the MCP server with:

```bash
uv pip install -e .
uv run --env-file .env azure-fhir-mcp-server
```

- Update mcp.json:

```json
{
    "mcpServers": {
        "fhir": {
            "type": "http",
            "url": "http://localhost:9002/mcp"
        }
    }
}
```

### HTTP transport authentication

The OAuth proxy is required for HTTP transport. The process holds the Azure FHIR credential, so an open MCP port is access to that credential. The same rule applies to `python -m`, the `azure-fhir-mcp-server` command, and `fastmcp run` (`run_async` for `http`, `sse`, and `streamable-http`).

- With `HTTP_TRANSPORT=true` and `USE_FAST_MCP_OAUTH_PROXY=true`, the server starts the HTTP endpoint and FastMCP enforces Azure OAuth. MCP clients receive a FastMCP-issued token. The Azure access token stays on the server and is used only for the on-behalf-of exchange.
- With `HTTP_TRANSPORT=true` and the OAuth proxy left unset, the server refuses to start. The error explains that the OAuth proxy must be configured. The server does not open a port, including on `0.0.0.0`. `FASTMCP_TRANSPORT=http` cannot bypass that refusal.
- Stdio transport (`HTTP_TRANSPORT=false`, the default) does not open a port. The console script always passes `transport="stdio"`.
- Local development can opt in with `ALLOW_UNAUTHENTICATED_LOCALHOST=true`. The server then binds only to `127.0.0.1`, ignores a wider host such as `FASTMCP_HOST=0.0.0.0` or `fastmcp run --host 0.0.0.0`, and logs a prominent warning. Leave this unset outside a trusted local machine.
- Every HTTP and SSE listener validates `Host` and `Origin` (DNS-rebinding protection), including `127.0.0.1`. Loopback names are allowed. When the OAuth base URL is public, that hostname is allowed too.

MCP client redirect URIs are restricted:

- A loopback base URL (`localhost`, `127.0.0.1`, or `::1`, the default) allows only loopback client redirects.
- Any other `FASTMCP_SERVER_AUTH_AZURE_BASE_URL` refuses to start until `OAUTH_ALLOWED_CLIENT_REDIRECT_URIS` is set to the client redirects you trust. Space-separated. `*` wildcards are allowed.
- Setting `OAUTH_ALLOWED_CLIENT_REDIRECT_URIS` replaces the loopback default, including on localhost.

FastMCP shows its own consent page before redirecting to Entra. The first login for a client requires that confirmation. The app registration also needs the `offline_access` delegated permission so the server can refresh the Azure token without giving that refresh token to the client.

The following is a table of available environment configuration variables:

| Variable | Description | Default | Required |
|----------|-------------|---------|----------|
| `fhirUrl` | Azure FHIR server base URL (include `/fhir`) | - | Yes |
| `clientId` | Azure App registration client ID | - | Yes |
| `clientSecret` | Azure App registration client secret | - | Yes |
| `tenantId` | Azure AD tenant ID | - | Yes |
| `USE_FAST_MCP_OAUTH_PROXY` | Enable the FastMCP Azure OAuth proxy. Required when `HTTP_TRANSPORT=true` | `false` | No |
| `HTTP_TRANSPORT` | Serve MCP over HTTP. Startup fails unless the OAuth proxy is configured (or the localhost opt-in below is set) | `false` | No |
| `ALLOW_UNAUTHENTICATED_LOCALHOST` | Opt in to unauthenticated HTTP bound only to `127.0.0.1`. Logs a warning. | `false` | No |
| `FASTMCP_HTTP_PORT` | Port exposed when `HTTP_TRANSPORT=true` | `9002` | No |
| `FHIR_SCOPE` | Override FHIR audience scope for the OBO flow (space-separated) | `{fhirUrl}/.default` | No |
| `FASTMCP_SERVER_AUTH_AZURE_BASE_URL` | Public base URL of your FastMCP server. A non-loopback value requires `OAUTH_ALLOWED_CLIENT_REDIRECT_URIS` | `http://localhost:9002` | No |
| `OAUTH_ALLOWED_CLIENT_REDIRECT_URIS` | Space-separated MCP client redirect URI patterns. Required when the base URL is not loopback. Overrides the loopback default | loopback only, when the base URL is loopback | When the base URL is public |
| `FASTMCP_SERVER_AUTH_AZURE_REDIRECT_PATH` | OAuth callback path appended to the base URL | `/auth/callback` | No |
| `FASTMCP_SERVER_AUTH_AZURE_IDENTIFIER_URI` | Azure App registration Application ID URI | `api://{clientId}` | No |
| `FASTMCP_SERVER_AUTH_AZURE_REQUIRED_SCOPES` | Space-separated scopes requested by the Azure provider | `user_impersonation` | No |
| `FASTMCP_SERVER_AUTH_AZURE_ADDITIONAL_AUTHORIZE_SCOPES` | Optional space-separated scopes added to the authorize request | - | No |
| `LOG_LEVEL` | Logging level | `INFO` | No |

### Available Tools 🔧

#### FHIR Resource Operations

* `search_fhir` - Search for FHIR resources based on a dictionary of search parameters
* `get_user_info` - (OAuth only) Returns information about the authenticated Azure user

#### Resource Access

The server provides access to all standard FHIR resources through the MCP resource protocol:

* `fhir://Patient/` - Access all Patient resources
* `fhir://Patient/{id}` - Access a specific Patient resource
* `fhir://Observation/` - Access all Observation resources
* `fhir://Observation/{id}` - Access a specific Observation resource
* `fhir://Medication/` - Access all Medication resources
* `fhir://Medication/{id}` - Access a specific Medication resource
* And many more...

## Development 💻

### Local Development Setup

1 - Clone the repository:

```bash
git clone https://github.com/erikhoward/azure-fhir-mcp-server.git
cd azure-fhir-mcp-server
```

2 - Create and activate virtual environment:

Linux/macOS:

```bash
python -m venv .venv
source .venv/bin/activate
```

Windows:

```bash
python -m venv .venv
.venv\Scripts\activate
```

3 - Install dependencies:

```bash
pip install -e ".[dev]"
```

4 - Copy and configure environment variables:

```bash
cp .env.example .env
```

Edit .env with your settings:

```env
fhirUrl=https://your-fhir-server.azurehealthcareapis.com/fhir
clientId=your-client-id
clientSecret=your-client-secret
tenantId=your-tenant-id
HTTP_TRANSPORT=false
USE_FAST_MCP_OAUTH_PROXY=false
```

5 - Claude Desktop Configuration

Open `claude_desktop_config.json` and add the following configuration.

On MacOs, the file is located here: `~/Library/Application Support/Claude Desktop/claude_desktop_config.json`.

On Windows, the file is located here: `%APPDATA%\Claude Desktop\claude_desktop_config.json`.

```json
{
    "mcpServers": {
        "fhir": {
            "command": "uv",
            "args": [
                "--directory",
                "/path/to/azure-fhir-mcp-server/repo",
                "run",
                "azure_fhir_mcp_server"
            ],
            "env": {
                "LOG_LEVEL": "DEBUG",
                "fhirUrl": "https://your-fhir-server.azurehealthcareapis.com/fhir",
                "clientId": "your-client-id",
                "clientSecret": "your-client-secret",
                "tenantId": "your-tenant-id"
            }
        }
    }
}
```

6 - Restart Claude Desktop.

## Running Tests

```bash
# Run all tests
python -m pytest tests/ -v

# Run with coverage
pytest tests/ --cov=src/azure_fhir_mcp_server

# Run specific test
pytest tests/test_fastmcp_metadata.py::TestFastMCPMetadata::test_fastmcp_server_discovery -v

# Run with detailed output
pytest tests/test_fastmcp_metadata.py::TestFastMCPMetadata::test_output_detailed_metadata -v -s
```

## Contributions 🤝

Contributions are welcome! Please feel free to submit a Pull Request.

1. Fork the repository
2. Create your feature branch (`git checkout -b feature/AmazingFeature`)
3. Commit your changes (`git commit -m '✨ Add some AmazingFeature'`)
4. Push to the branch (`git push origin feature/AmazingFeature`)
5. Open a Pull Request

## License ⚖️

Licensed under MIT - see [LICENSE.md](LICENSE) file.

**This is not an official Microsoft or Azure product.**
