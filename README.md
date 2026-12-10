# Kleidophoros

Kleidophoros is a standalone credential-injecting proxy for Git Smart HTTP and
remote MCP servers over Streamable HTTP. It runs as a single Nginx container,
injects upstream credentials from Docker secrets, and exposes only fixed local
routes.

## What it does

- Proxies Git Smart HTTP (`info/refs`, `git-upload-pack`, `git-receive-pack`)
  to explicitly configured Git hostnames.
- Generates Git URL rewrite config (`insteadOf`) for configured Git hosts.
- Proxies MCP Streamable HTTP (JSON and SSE responses) to explicitly configured
  remote MCP endpoints.
- Injects trusted upstream credentials and policy headers from Docker secrets.
  Clients can use the proxy without seeing upstream credentials.

## Container model

The image is based on the official Nginx image and uses its stock
`ENTRYPOINT`, `CMD`, and `/docker-entrypoint.d/` mechanism.

At container startup, `/docker-entrypoint.d/10-generate-config.sh` generates:

- `/run/default.conf` (Nginx config)
- `/srv/gitconfig` (Git `insteadOf` config for clients)

`/etc/nginx/conf.d/default.conf` is a symlink to `/run/default.conf`.

The container is designed to run with:

- read-only root filesystem
- tmpfs mounted at `/run`
- tmpfs mounted at `/var/cache/nginx`
- no separate init container

## Configuration modes

Kleidophoros supports four runtime modes:

- **Git only**: only `git-auth` is configured.
- **MCP only**: only `mcp-auth` is configured.
- **Combined**: both are configured.
- **No-op**: neither is configured.

Configuration is read from Docker secrets mounted at `/run/secrets/git-auth` and
`/run/secrets/mcp-auth`.

- A missing file means the corresponding functionality is not configured.
- An empty file, or a file containing only whitespace characters, is treated as
  missing (not configured).
- A non-empty valid configuration enables the corresponding functionality.
- A non-empty invalid configuration is an explicit startup error and is not
  silently ignored.

In no-op mode Kleidophoros still starts successfully: `/healthz` returns `200`,
no Git or MCP upstream routes are generated, `/srv/gitconfig` is written as an
empty file, and requests to unconfigured endpoints return `404`.

After changing secrets or templates, recreate the proxy container so
configuration is regenerated:

```sh
docker compose up -d --force-recreate kleidophoros
```

## Git secret

Create `config/git-auth.conf` from `config/git-auth.conf.example` and make it
private (`chmod 600 config/git-auth.conf`).

Format (one entry per line, lowercase hostname, quoted value, trailing `;`):

```text
# github.com "Basic BASE64_USERNAME_AND_PAT";
github.com "Basic <base64>";
# anonymous upstream:
# git.example.org "";
```

Generate the Basic header value without putting the PAT in shell command history
(Bash):

```bash
read -r -p 'Git username: ' git_user
read -r -s -p 'Git PAT: ' git_pat; printf '\n'
printf 'Basic %s\n' "$(printf '%s:%s' "$git_user" "$git_pat" | base64 -w0)"
unset git_user git_pat
```

Use separate restricted PATs. Each entry must have a unique lowercase DNS
hostname and either a quoted `Basic ...` header or an empty quoted value for an
explicitly anonymous upstream. Unlisted hosts are not proxied.

## MCP secret

Create `config/mcp-auth.json` from `config/mcp-auth.json.example` and make it
private (`chmod 600 config/mcp-auth.json`).

Format:

```json
{
  "github": {
    "url": "https://api.githubcopilot.com/mcp/",
    "headers": {
      "Authorization": "Bearer <github-pat>",
      "X-MCP-Toolsets": "repos,issues,pull_requests,actions",
      "X-MCP-Readonly": "true"
    }
  },
  "grafana": {
    "url": "http://mcp-grafana:8000/mcp",
    "headers": {
      "Authorization": "Bearer <grafana-service-account-token>"
    }
  }
}
```

Each JSON key is the local route name. The route is exposed as:

```text
http://kleidophoros:8080/mcp/<name>
```

For the example above:

```text
http://kleidophoros:8080/mcp/github
http://kleidophoros:8080/mcp/grafana
```

Rules:

- The top-level value must be a JSON object.
- Route names must be unique, lowercase, and contain only `[a-z0-9_-]`.
- `url` is required and must be an explicit `https://` or `http://` URL with no
  userinfo, query, or fragment.
- `headers` is optional and defaults to an empty object.
- Header names and values are validated. Duplicate headers (including
  case-insensitive duplicates) are rejected.
- Control headers such as `Host`, `Cookie`, and `Proxy-Authorization` cannot be
  configured.
- The upstream URL and injected headers are trusted configuration and are not
  taken from client requests.

## Git-only Compose example

`compose.yml` provides a minimal Git-only single-container example:

```sh
cp config/git-auth.conf.example config/git-auth.conf
chmod 600 config/git-auth.conf
docker compose up -d
```

The example runs the proxy with read-only root filesystem, tmpfs for `/run` and
`/var/cache/nginx`, and a named volume mounted at `/srv` for the generated
`gitconfig`.

## MCP / combined Compose example

For MCP or combined mode, add the `mcp-auth` secret and mount it into the proxy
container:

```yaml
services:
  kleidophoros:
    image: ghcr.io/disafronov/kleidophoros:latest
    restart: always
    read_only: true
    security_opt:
      - no-new-privileges:true
    volumes:
      - git-config:/srv
    secrets:
      - git-auth
      - mcp-auth
    tmpfs:
      - /run
      - /var/cache/nginx

secrets:
  git-auth:
    file: ./config/git-auth.conf
  mcp-auth:
    file: ./config/mcp-auth.json

volumes:
  git-config:
```

For MCP-only mode, remove `git-auth` from the service and `secrets` section.

## Client configuration

The default client DNS name is `kleidophoros`. If the Compose service has
another name, either provide a `kleidophoros` network alias or set the optional
`KLEIDOPHOROS_HOST` environment variable on the Kleidophoros container to a
DNS hostname reachable by clients (for example `git-proxy.internal.example`).
The variable changes only generated Git rewrite URLs; the HTTP listen port
remains 8080. Configure MCP clients with the actual reachable address.
Recreate the service and clients mounting the generated Git configuration
when changing the name or upgrading from the former `proxy` default.

### Git

Git Smart HTTP is served internally at `http://kleidophoros:8080/git/<hostname>/...`.
Mount or copy the generated `/srv/gitconfig` into client containers as
`/etc/gitconfig` (or another Git config location) so canonical Git remotes are
rewritten automatically.

### OpenCode

Configure a remote MCP server pointing to the local proxy endpoint. The proxy
injects credentials and policy headers, so the client config does not contain
the upstream token:

```json
{
  "mcp": {
    "github": {
      "type": "remote",
      "url": "http://kleidophoros:8080/mcp/github"
    }
  }
}
```

Use the MCP route name that matches the key in `mcp-auth.json`.

### OpenClaw

Configure a remote/Streamable HTTP MCP endpoint with the local proxy URL, for
example:

```json
{
  "mcpServers": {
    "github": {
      "url": "http://kleidophoros:8080/mcp/github"
    }
  }
}
```

OpenClaw configuration formats may vary by version; use the equivalent remote
HTTP MCP server setting for your installed version and keep the URL pointed at
the Kleidophoros route.

## Examples

### GitHub MCP with forced tool restrictions

`mcp-auth.json`:

```json
{
  "github": {
    "url": "https://api.githubcopilot.com/mcp/",
    "headers": {
      "Authorization": "Bearer <github-pat>",
      "X-MCP-Toolsets": "repos,issues,pull_requests,actions",
      "X-MCP-Readonly": "true"
    }
  }
}
```

The proxy always injects these headers. A client cannot replace the
Authorization header or widen the configured GitHub MCP toolset/readonly policy
by sending its own headers.

### Internal MCP server

```json
{
  "grafana": {
    "url": "http://mcp-grafana:8000/mcp",
    "headers": {
      "Authorization": "Bearer <service-token>"
    }
  }
}
```

HTTP is allowed only for explicitly configured trusted internal upstreams.
HTTPS upstreams are verified with normal TLS certificate validation.

## Verification

```sh
docker compose config --quiet
docker compose up -d
docker compose exec kleidophoros nginx -t
python3 -m unittest discover -s tests -v
```

The container also exposes an internal health endpoint at `GET /healthz` and
defines a Docker `HEALTHCHECK`.

## Security model and limitations

- The proxy is not an arbitrary HTTP forward proxy. Only fixed Git and MCP
  routes are exposed.
- Upstream URLs and injected headers come only from trusted local secret files.
- Client requests cannot override `Authorization`, `Host`, `Proxy-Authorization`,
  `Cookie`, or the configured MCP policy headers. For MCP routes, client-supplied
  `Authorization` is cleared unless explicitly configured for that upstream.
- MCP response bodies are not rewritten; JSON and SSE payload semantics are
  preserved. Redirect `Location` and upstream auth-challenge headers
  (`WWW-Authenticate`, `Proxy-Authenticate`) are not forwarded. Upstream
  `403` responses on MCP routes are converted to a neutral `502` with an
  administrator-action message. Upstream `401` responses are passed through
  with auth-challenge headers hidden (stock nginx copies `WWW-Authenticate`
  into `headers_out` when intercepting 401, which prevents a safe status
  rewrite without risking challenge-header leakage).
- Requests with a non-empty `Origin` header are rejected. The incoming `Host`
  does not select or restrict routes; upstream hosts come from trusted
  configuration. There is no Host-based DNS rebinding protection. Restrict
  network access to trusted clients; do not expose the service to untrusted
  networks or browsers.
- HTTPS upstream certificate verification is enabled. Internal HTTP upstreams are
  supported only when explicitly configured.
- Any client that can reach a Kleidophoros instance can use the permissions
  granted to that instance. Access control belongs to the deployment
  environment and upstream services.
- `insteadOf` is routing convenience, not a security boundary.
- Git support remains limited to Smart HTTP. No REST API, Git LFS, OAuth, MCP
  discovery, JSON-RPC filtering, or transport conversion is implemented.
- Do not print real secrets or use `nginx -T` on a live instance when sharing
  diagnostic output.
