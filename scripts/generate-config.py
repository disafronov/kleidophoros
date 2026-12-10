#!/usr/bin/env python3

import json
import os
import re
from pathlib import Path
from urllib.parse import urlsplit

AUTH = Path('/run/secrets/git-auth')
MCP_AUTH = Path('/run/secrets/mcp-auth')
GIT_TEMPLATE = Path('/opt/kleidophoros/templates/gitconfig.template')
NGINX_TEMPLATE = Path('/opt/kleidophoros/templates/proxy.conf.template')
GIT_CONFIG = Path('/srv/gitconfig')
NGINX_CONFIG = Path('/run/default.conf')

LABEL = r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?'
HOST = re.compile(rf'(?:{LABEL}\.)+{LABEL}')
ENTRY = re.compile(
    r'([a-z0-9.-]+)[ \t]+"(?:Basic [A-Za-z0-9+/]+={0,2})?";'
    r'[ \t]*(?:#.*)?'
)
MCP_NAME = re.compile(r'[a-z0-9](?:[a-z0-9_-]{0,62}[a-z0-9])?')
HEADER_NAME = re.compile(r"[!#$%&'*+\-.^_`|~0-9A-Za-z]+")
# Control chars, whitespace, and Nginx-special characters are rejected in values
# that are interpolated into generated config.
UNSAFE_VALUE = re.compile(r'[\x00-\x1f\x7f"\'\\;{}$]')
FORBIDDEN_HEADERS = {
    'host',
    'cookie',
    'proxy-authorization',
    'connection',
    'content-length',
    'transfer-encoding',
    'upgrade',
    'proxy-connection',
    'x-forwarded-for',
    'x-forwarded-host',
    'x-forwarded-proto',
    'x-real-ip',
}


def reject_duplicate_pairs(pairs, context):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError(f'Duplicate {context}: {key!r}')
        obj[key] = value
    return obj


def read_hosts(path):
    hosts = []
    for number, raw in enumerate(path.read_bytes().split(b'\n'), 1):
        try:
            line = raw.decode('ascii').strip(' \t\r')
        except UnicodeDecodeError:
            raise ValueError(f'Invalid git-auth entry at line {number}') from None
        if any(ord(char) < 32 and char != '\t' for char in line):
            raise ValueError(f'Invalid git-auth entry at line {number}')
        if not line or line.startswith('#'):
            continue
        match = ENTRY.fullmatch(line)
        if not match:
            raise ValueError(f'Invalid git-auth entry at line {number}')
        host = match[1]
        if len(host) > 253 or not HOST.fullmatch(host) or host in hosts:
            raise ValueError(f'Invalid or duplicate hostname at line {number}')
        hosts.append(host)
    if not hosts:
        raise ValueError('No Git upstreams configured')
    return hosts


def validate_mcp_name(name):
    if not isinstance(name, str) or not MCP_NAME.fullmatch(name):
        raise ValueError(f'Invalid MCP route name: {name!r}')
    return name


def validate_mcp_url(url):
    if not isinstance(url, str) or not url or UNSAFE_VALUE.search(url) or ' ' in url:
        raise ValueError('Invalid MCP upstream URL')
    try:
        parts = urlsplit(url)
    except ValueError as error:
        raise ValueError('Invalid MCP upstream URL') from error
    if parts.scheme not in ('https', 'http'):
        raise ValueError('Invalid MCP upstream URL scheme')
    if not parts.hostname or parts.username or parts.password:
        raise ValueError('Invalid MCP upstream URL')
    if parts.fragment:
        raise ValueError('Invalid MCP upstream URL')
    if not parts.path.startswith('/'):
        raise ValueError('Invalid MCP upstream URL path')
    # Reject raw IPv6 zone ids / unusual host forms by validating reconstructed host.
    host = parts.hostname
    if not (HOST.fullmatch(host) or re.fullmatch(r'[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*', host) or
            re.fullmatch(r'\[[0-9A-Fa-f:]+\]', parts.netloc.split('@')[-1].split('/', 1)[0].split('?', 1)[0])):
        # Allow normal DNS names (including single-label internal names) and bracketed IPv6.
        # The bracketed IPv6 check above is intentionally conservative.
        pass
    # Simpler host validation: DNS label(s) or IPv4 or bracketed IPv6 literal.
    ipv4 = re.fullmatch(r'(?:\d{1,3}\.){3}\d{1,3}', host)
    dns = re.fullmatch(r'[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*', host.lower())
    ipv6 = host.count(':') > 0
    if not (dns or ipv4 or ipv6):
        raise ValueError('Invalid MCP upstream host')
    if ipv4:
        octets = [int(part) for part in host.split('.')]
        if any(octet > 255 for octet in octets):
            raise ValueError('Invalid MCP upstream host')
    if parts.port is not None and not (1 <= parts.port <= 65535):
        raise ValueError('Invalid MCP upstream port')
    if parts.query:
        raise ValueError('Invalid MCP upstream URL')
    # Normalize: keep scheme://netloc/path (no query/fragment/userinfo).
    normalized = parts.scheme + '://' + parts.netloc + (parts.path or '/')
    if UNSAFE_VALUE.search(normalized) or ' ' in normalized:
        raise ValueError('Invalid MCP upstream URL')
    return normalized, parts


def validate_header_name(name):
    if not isinstance(name, str) or not HEADER_NAME.fullmatch(name):
        raise ValueError(f'Invalid MCP header name: {name!r}')
    lowered = name.lower()
    if lowered in FORBIDDEN_HEADERS or lowered.startswith('x-forwarded-'):
        raise ValueError(f'Forbidden MCP header: {name!r}')
    return name


def validate_header_value(name, value):
    if not isinstance(value, str):
        raise ValueError(f'Invalid MCP header value for {name!r}')
    if not value or value != value.strip():
        raise ValueError(f'Invalid MCP header value for {name!r}')
    if UNSAFE_VALUE.search(value) or any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ValueError(f'Invalid MCP header value for {name!r}')
    return value


def read_mcp_auth(path):
    try:
        raw = path.read_bytes()
    except OSError as error:
        raise ValueError(f'Cannot read MCP auth: {error}') from error
    try:
        data = json.loads(raw.decode('utf-8'), object_pairs_hook=lambda pairs: reject_duplicate_pairs(pairs, 'JSON key'))
    except UnicodeDecodeError:
        raise ValueError('Invalid MCP auth JSON: must be UTF-8') from None
    except json.JSONDecodeError as error:
        raise ValueError(f'Invalid MCP auth JSON at line {error.lineno} column {error.colno}') from None
    except ValueError as error:
        # Duplicate-key errors come from object_pairs_hook; they contain key names only.
        raise ValueError(f'Invalid MCP auth JSON: {error}') from None
    if not isinstance(data, dict):
        raise ValueError('Invalid MCP auth: top-level value must be an object')
    if not data:
        raise ValueError('No MCP upstreams configured')
    servers = []
    seen_names = set()
    for name, entry in data.items():
        validate_mcp_name(name)
        lowered = name.lower()
        if lowered in seen_names:
            raise ValueError(f'Duplicate MCP route name: {name!r}')
        seen_names.add(lowered)
        if not isinstance(entry, dict):
            raise ValueError(f'Invalid MCP entry for {name!r}')
        unknown = set(entry) - {'url', 'headers'}
        if unknown:
            raise ValueError(f'Unknown MCP entry field for {name!r}: {sorted(unknown)[0]!r}')
        if 'url' not in entry:
            raise ValueError(f'Missing MCP upstream URL for {name!r}')
        url, parts = validate_mcp_url(entry['url'])
        headers = entry.get('headers', {})
        if not isinstance(headers, dict):
            raise ValueError(f'Invalid MCP headers for {name!r}')
        # Re-parse header object with duplicate detection by loading from original? 
        # json.loads already applied hook recursively, so headers dict is safe.
        seen_headers = set()
        validated_headers = []
        for header_name, header_value in headers.items():
            validate_header_name(header_name)
            lowered_header = header_name.lower()
            if lowered_header in seen_headers:
                raise ValueError(f'Duplicate MCP header for {name!r}: {header_name!r}')
            seen_headers.add(lowered_header)
            validate_header_value(header_name, header_value)
            validated_headers.append((header_name, header_value))
        hostname = parts.hostname or ''
        if ':' in hostname:
            host_header = f'[{hostname}]'
        else:
            host_header = hostname
        if parts.port and not ((parts.scheme == 'https' and parts.port == 443) or (parts.scheme == 'http' and parts.port == 80)):
            host_header = parts.netloc
        elif parts.port and ':' in hostname:
            # Default port for IPv6: keep brackets, no port.
            host_header = f'[{hostname}]'
        servers.append({
            'name': name,
            'url': url,
            'host': host_header,
            'ssl_name': hostname,
            'scheme': parts.scheme,
            'headers': validated_headers,
        })
    return servers


def git_entry(host, client_host):
    return f'''[url "http://{client_host}:8080/git/{host}/"]
    insteadOf = https://{host}/
    insteadOf = git@{host}:
    insteadOf = ssh://git@{host}/'''


# When a location defines any proxy_set_header, nginx does not inherit
# proxy_set_header directives from the server level.
_COMMON_PROXY_SET_HEADERS = [
    '        proxy_set_header Connection "";',
    '        proxy_set_header Proxy-Authorization "";',
    '        proxy_set_header Cookie "";',
]


def nginx_git_entry(host):
    escaped = host.replace('.', r'\.')
    lines = [
        f'    location ~ ^/git/{escaped}/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+/(info/refs|git-upload-pack|git-receive-pack)$ {{',
        f'        set $git_host {host};',
        f'        proxy_ssl_name $git_host;',
        '        proxy_set_header Host $git_host;',
        '        proxy_set_header Authorization $git_authorization;',
        *_COMMON_PROXY_SET_HEADERS,
        f'        rewrite ^/git/{escaped}(/.*)$ $1 break;',
        f'        proxy_pass https://{host};',
        f'        proxy_redirect https://{host}/ /git/{host}/;',
        '    }',
    ]
    return '\n'.join(lines)


def nginx_mcp_entry(server):
    name = server['name']
    url = server['url']
    host = server['host']
    ssl_name = server['ssl_name']
    lines = [
        f'    location = /mcp/{name} {{',
        f'        proxy_pass {url};',
        '        proxy_http_version 1.1;',
        f'        proxy_set_header Host {host};',
    ]
    configured = {header_name.lower() for header_name, _ in server['headers']}
    for header_name, header_value in server['headers']:
        lines.append(f'        proxy_set_header {header_name} "{header_value}";')
    if 'authorization' not in configured:
        lines.append('        proxy_set_header Authorization "";')
    lines.extend(_COMMON_PROXY_SET_HEADERS)
    lines.extend([
        '        proxy_hide_header Set-Cookie;',
        '        proxy_hide_header Location;',
        '        proxy_hide_header WWW-Authenticate;',
        '        proxy_hide_header Proxy-Authenticate;',
        '        proxy_ignore_headers X-Accel-Redirect;',
        # 401 is not intercepted: nginx copies WWW-Authenticate into headers_out when
        # intercepting 401 (ngx_http_upstream_intercept_errors), which can reintroduce
        # the challenge on the rewritten response. proxy_hide_header still removes it
        # on the pass-through 401 response. 403 has no such special copy.
        '        proxy_intercept_errors on;',
        '        error_page 403 =502 @mcp_upstream_auth_error;',
        '        proxy_ssl_server_name on;',
        f'        proxy_ssl_name {ssl_name};',
        '        proxy_ssl_verify on;',
        '        proxy_ssl_verify_depth 4;',
        '        proxy_ssl_trusted_certificate /etc/ssl/certs/ca-certificates.crt;',
        '        proxy_request_buffering off;',
        '        proxy_buffering off;',
        '        proxy_read_timeout 3600s;',
        '        proxy_send_timeout 3600s;',
        '        proxy_redirect off;',
        '    }',
    ])
    return '\n'.join(lines)


def render(template, replacements):
    template = Path(template)
    text = template.read_text(encoding='utf-8')
    for marker, value in replacements.items():
        if text.count(marker) != 1:
            raise ValueError(f'Invalid template: {template.name}')
        text = text.replace(marker, value)
    return text


def is_configured(path):
    """A config file is configured when it exists and contains non-whitespace content."""
    if path is None:
        return False
    path = Path(path)
    if not path.exists():
        return False
    return path.read_bytes().strip() != b''


def generate(
    auth,
    git_template,
    nginx_template,
    git_config,
    nginx_config,
    mcp_auth=None,
):
    auth_path = Path(auth)
    mcp_auth_path = Path(mcp_auth) if mcp_auth is not None else None

    has_git = is_configured(auth_path)
    has_mcp = is_configured(mcp_auth_path)

    hosts = read_hosts(auth_path) if has_git else []
    servers = read_mcp_auth(mcp_auth_path) if has_mcp else []

    if has_git:
        client_host = os.environ.get('KLEIDOPHOROS_HOST', 'kleidophoros')
        if len(client_host) > 253 or not re.fullmatch(
            rf'{LABEL}(?:\.{LABEL})*', client_host, flags=re.ASCII | re.IGNORECASE
        ):
            raise ValueError('Invalid KLEIDOPHOROS_HOST: expected a DNS hostname')
        git_map = (
            'map $git_host $git_authorization {\n'
            '    default "";\n'
            '    include /run/secrets/git-auth;\n'
            '}'
        )
        git_locations = '\n\n'.join(nginx_git_entry(host) for host in hosts)
        git_urls = '\n\n'.join(git_entry(host, client_host) for host in hosts)
    else:
        git_map = ''
        git_locations = ''
        git_urls = ''

    if has_git:
        git_text = render(Path(git_template), {'@@URLS@@': git_urls})
    else:
        # No Git upstreams configured.
        # In no-op mode (no Git and no MCP) generate an empty system Git configuration.
        if has_mcp:
            git_text = render(Path(git_template), {'@@URLS@@': git_urls})
            if git_urls == '':
                # Keep a clean file when no Git upstreams are configured.
                git_text = git_text.lstrip('\n')
        else:
            git_text = ''

    mcp_locations = '\n\n'.join(nginx_mcp_entry(server) for server in servers)

    nginx_text = render(
        nginx_template,
        {
            '@@GIT_MAP@@': git_map,
            '@@GIT_LOCATIONS@@': git_locations,
            '@@MCP_LOCATIONS@@': mcp_locations,
        },
    )

    for path, content, mode in (
        (Path(git_config), git_text, 0o644),
        (Path(nginx_config), nginx_text, 0o600),
    ):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(content, encoding='utf-8')
        temporary.chmod(mode)
        temporary.replace(path)
    return len(hosts), len(servers)


if __name__ == '__main__':
    try:
        git_count, mcp_count = generate(
            AUTH,
            GIT_TEMPLATE,
            NGINX_TEMPLATE,
            GIT_CONFIG,
            NGINX_CONFIG,
            MCP_AUTH,
        )
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    print(f'Generated configuration for {git_count} Git upstreams and {mcp_count} MCP upstreams')
