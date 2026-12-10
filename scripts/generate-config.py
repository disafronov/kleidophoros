#!/usr/bin/env python3

import re
from pathlib import Path

AUTH = Path('/run/secrets/git-auth')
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


def git_entry(host):
    return f'''[url "http://proxy:8080/git/{host}/"]
    insteadOf = https://{host}/
    insteadOf = git@{host}:
    insteadOf = ssh://git@{host}/'''


def nginx_entry(host):
    escaped = host.replace('.', r'\.')
    return f'''    location ~ ^/git/{escaped}/(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+/(info/refs|git-upload-pack|git-receive-pack)$ {{
        set $git_host {host};
        rewrite ^/git/{escaped}(/.*)$ $1 break;
        proxy_pass https://{host};
        proxy_redirect https://{host}/ /git/{host}/;
    }}'''


def render(template, marker, entries):
    text = template.read_text(encoding='utf-8')
    if text.count(marker) != 1:
        raise ValueError(f'Invalid template: {template.name}')
    return text.replace(marker, '\n\n'.join(entries))


def generate(auth, git_template, nginx_template, git_config, nginx_config):
    hosts = read_hosts(auth)
    git_text = render(git_template, '@@URLS@@', map(git_entry, hosts))
    nginx_text = render(nginx_template, '@@LOCATIONS@@', map(nginx_entry, hosts))
    for path, content in ((git_config, git_text), (nginx_config, nginx_text)):
        temporary = path.with_suffix('.tmp')
        temporary.write_text(content, encoding='utf-8')
        temporary.chmod(0o644)
        temporary.replace(path)
    return len(hosts)


if __name__ == '__main__':
    try:
        count = generate(AUTH, GIT_TEMPLATE, NGINX_TEMPLATE, GIT_CONFIG, NGINX_CONFIG)
    except (ValueError, OSError) as error:
        raise SystemExit(str(error)) from None
    print(f'Generated configuration for {count} upstreams')
