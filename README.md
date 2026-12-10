# Kleidophoros

Kleidophoros is a standalone authorization proxy for Git Smart HTTP. It runs as
a single Nginx container, injects upstream credentials from a Docker secret, and
exposes only fixed local Git routes.

## What it does

- Proxies Git Smart HTTP (`info/refs`, `git-upload-pack`, `git-receive-pack`)
  to explicitly configured Git hostnames.
- Generates Git URL rewrite config (`insteadOf`) for configured Git hosts.
- Keeps credentials out of client configuration: the secret is read only by the
  proxy container.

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

## Compose example

`compose.yml` provides a minimal single-container example:

```sh
cp config/git-auth.conf.example config/git-auth.conf
chmod 600 config/git-auth.conf
docker compose up -d
```

The example runs the proxy with read-only root filesystem, tmpfs for `/run` and
`/var/cache/nginx`, and a named volume mounted at `/srv` for the generated
`gitconfig`.

## Client configuration

Git Smart HTTP is served internally at `http://proxy:8080/git/<hostname>/...`.
Mount or copy the generated `/srv/gitconfig` into client containers as
`/etc/gitconfig` (or another Git config location) so canonical Git remotes are
rewritten automatically.

## Verification

```sh
docker compose config --quiet
docker compose up -d
docker compose exec proxy nginx -t
```

The container also exposes an internal health endpoint at `GET /healthz` and
defines a Docker `HEALTHCHECK`.

After changing `git-auth.conf` or templates, recreate the proxy container so
configuration is regenerated:

```sh
docker compose up -d --force-recreate proxy
```

## Scope and limitations

- Git Smart HTTP only; no REST API, Git LFS, or arbitrary upstream routing.
- The proxy does not publish a host port in the example; any client that can
  reach it can use its Git permissions.
- `insteadOf` is routing convenience, not a security boundary.
- Direct egress is not blocked; access control belongs at the upstream.
- Do not print real secrets or use `nginx -T` on a live instance when sharing
  diagnostic output.
