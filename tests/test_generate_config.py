import importlib.util
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch


def load_generator():
    script = Path(__file__).resolve().parents[1] / "scripts" / "generate-config.py"
    spec = importlib.util.spec_from_file_location("generate_config", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


GIT_TEMPLATE = '@@URLS@@\n\n[protocol "ssh"]\n    allow = never\n'
NGINX_TEMPLATE = """# Selected by the fixed upstream in each location, never by a client header.
@@GIT_MAP@@

map $http_origin $kleidophoros_block_origin {
    default 1;
    "" 0;
}

server {
    listen 8080;

    if ($kleidophoros_block_origin) {
        return 403;
    }

    proxy_hide_header WWW-Authenticate;
    proxy_hide_header Proxy-Authenticate;
@@GIT_LOCATIONS@@
@@MCP_LOCATIONS@@
    location @mcp_upstream_auth_error {
        internal;
        js_content mcp.auth_error;
    }
    location = /healthz { return 200 "ok\\n"; }
    location / { return 404; }
}
"""


class GenerateConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gen = load_generator()

    def setUp(self):
        env = patch.dict(os.environ)
        env.start()
        self.addCleanup(env.stop)
        os.environ.pop('KLEIDOPHOROS_HOST', None)

    def generate(self, git_auth=None, mcp_auth=None):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = root / "git-auth"
            if git_auth is not None:
                auth.write_text(git_auth, encoding="utf-8")
            mcp = root / "mcp-auth"
            if mcp_auth is not None:
                if isinstance(mcp_auth, str):
                    mcp.write_text(mcp_auth, encoding="utf-8")
                else:
                    mcp.write_text(json.dumps(mcp_auth), encoding="utf-8")
            git_template = root / "gitconfig.template"
            git_template.write_text(GIT_TEMPLATE, encoding="utf-8")
            nginx_template = root / "proxy.conf.template"
            nginx_template.write_text(NGINX_TEMPLATE, encoding="utf-8")
            git_out = root / "gitconfig"
            nginx_out = root / "default.conf"
            git_count, mcp_count = self.gen.generate(
                auth,
                git_template,
                nginx_template,
                git_out,
                nginx_out,
                mcp,
            )
            return (
                git_count,
                mcp_count,
                git_out.read_text(encoding="utf-8"),
                nginx_out.read_text(encoding="utf-8"),
            )

    def test_generates_git_routes(self):
        git_count, mcp_count, gitconfig, nginx = self.generate(
            git_auth='github.com "Basic dGVzdA==";\n'
            'gitlab.com "Basic dGVzdA==";\n'
        )
        self.assertEqual((git_count, mcp_count), (2, 0))
        self.assertIn('[url "http://kleidophoros:8080/git/github.com/"]', gitconfig)
        self.assertIn("insteadOf = git@github.com:", gitconfig)
        self.assertIn("location ~ ^/git/github\\.com/", nginx)
        self.assertIn("set $git_host github.com;", nginx)
        self.assertIn("proxy_ssl_name $git_host;", nginx)
        self.assertIn("include /run/secrets/git-auth;", nginx)
        self.assertIn("proxy_set_header Host $git_host;", nginx)
        self.assertIn("proxy_set_header Authorization $git_authorization;", nginx)
        self.assertNotIn("location = /mcp/", nginx)

    def test_duplicate_git_host_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(git_auth='github.com "Basic dGVzdA==";\n'
                           'github.com "Basic dGVzdA==";\n')

    def test_invalid_git_entry_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(git_auth="github.com Bearer nope\n")

    def test_anonymous_upstream_allowed(self):
        git_count, mcp_count, _, nginx = self.generate(git_auth='git.example.org "";\n')
        self.assertEqual((git_count, mcp_count), (1, 0))
        self.assertIn("set $git_host git.example.org;", nginx)

    def test_mcp_only_generates_routes(self):
        git_count, mcp_count, gitconfig, nginx = self.generate(
            mcp_auth={
                "github": {
                    "url": "https://api.githubcopilot.com/mcp/",
                    "headers": {
                        "Authorization": "Bearer TOKEN",
                        "X-MCP-Toolsets": "repos,issues,pull_requests,actions",
                        "X-MCP-Readonly": "true",
                    },
                }
            }
        )
        self.assertEqual((git_count, mcp_count), (0, 1))
        self.assertNotIn("insteadOf =", gitconfig)
        self.assertIn('[protocol "ssh"]', gitconfig)
        self.assertNotIn("include /run/secrets/git-auth;", nginx)
        self.assertNotIn("proxy_set_header Host $git_host;", nginx)
        self.assertIn("location = /mcp/github {", nginx)
        self.assertIn("proxy_pass https://api.githubcopilot.com/mcp/;", nginx)
        self.assertIn("proxy_set_header Host api.githubcopilot.com;", nginx)
        self.assertIn('proxy_set_header Authorization "Bearer TOKEN";', nginx)
        self.assertIn('proxy_set_header X-MCP-Toolsets "repos,issues,pull_requests,actions";', nginx)
        self.assertIn('proxy_set_header X-MCP-Readonly "true";', nginx)
        self.assertIn('proxy_hide_header Location;', nginx)
        self.assertIn('proxy_redirect off;', nginx)
        self.assertIn('proxy_buffering off;', nginx)

    def test_combined_mode(self):
        git_count, mcp_count, gitconfig, nginx = self.generate(
            git_auth='github.com "Basic dGVzdA==";\n',
            mcp_auth={"grafana": {"url": "http://mcp-grafana:8000/mcp", "headers": {"Authorization": "Bearer T"}}},
        )
        self.assertEqual((git_count, mcp_count), (1, 1))
        self.assertIn('[url "http://kleidophoros:8080/git/github.com/"]', gitconfig)
        self.assertIn("include /run/secrets/git-auth;", nginx)
        self.assertIn("location ~ ^/git/github\\.com/", nginx)
        self.assertIn("location = /mcp/grafana {", nginx)
        self.assertIn("proxy_pass http://mcp-grafana:8000/mcp;", nginx)
        self.assertIn("proxy_set_header Host mcp-grafana:8000;", nginx)

    def test_no_config_noop_mode(self):
        git_count, mcp_count, gitconfig, nginx = self.generate()
        self.assertEqual((git_count, mcp_count), (0, 0))
        self.assertEqual(gitconfig, "")
        self.assertNotIn("include /run/secrets/git-auth;", nginx)
        self.assertNotIn("proxy_set_header Host $git_host;", nginx)
        self.assertNotIn("location ~ ^/git/", nginx)
        self.assertNotIn("location = /mcp/", nginx)
        self.assertIn("location = /healthz { return 200 \"ok\\n\"; }", nginx)
        self.assertIn("location / { return 404; }", nginx)

    def test_empty_or_whitespace_configs_treated_as_not_configured(self):
        cases = [
            ("empty git, missing mcp", "", None),
            ("whitespace git, missing mcp", " \n\t\n", None),
            ("missing git, empty mcp", None, ""),
            ("missing git, whitespace mcp", None, " \n\t\n"),
            ("empty git, empty mcp", "", ""),
            ("whitespace git, whitespace mcp", " \n\t\n", "   \n"),
            ("empty git, whitespace mcp", "", "   \n"),
        ]
        for name, git_auth, mcp_auth in cases:
            with self.subTest(name=name):
                git_count, mcp_count, gitconfig, nginx = self.generate(git_auth=git_auth, mcp_auth=mcp_auth)
                self.assertEqual((git_count, mcp_count), (0, 0))
                self.assertEqual(gitconfig, "")
                self.assertNotIn("location = /mcp/", nginx)
                self.assertNotIn("location ~ ^/git/", nginx)
                self.assertIn("location = /healthz { return 200 \"ok\\n\"; }", nginx)
                self.assertIn("location / { return 404; }", nginx)

    def test_invalid_mcp_json_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(mcp_auth="{not json")

    def test_mcp_duplicate_name_rejected(self):
        # JSON duplicate keys are rejected by parser hook.
        with self.assertRaises(ValueError):
            self.generate(mcp_auth='{"a":{"url":"https://x.example/mcp","headers":{}},"a":{"url":"https://y.example/mcp","headers":{}}}')

    def test_mcp_invalid_url_rejected(self):
        for url in [
            "ftp://example.com/mcp",
            "https://user@example.com/mcp",
            "https://example.com/mcp#frag",
            "https://example.com/mcp?x=1",
            "https://example.com/mcp;evil",
            "http://example.com/mcp$host",
        ]:
            with self.subTest(url=url):
                with self.assertRaises(ValueError):
                    self.generate(mcp_auth={"a": {"url": url, "headers": {}}})

    def test_mcp_invalid_name_rejected(self):
        for name in ["", "A", "has space", "../x", "a/b", "healthz;", "a" * 65]:
            with self.subTest(name=name):
                with self.assertRaises(ValueError):
                    self.generate(mcp_auth={name: {"url": "https://example.com/mcp", "headers": {}}})

    def test_mcp_forbidden_header_rejected(self):
        for header in ["Host", "Cookie", "Proxy-Authorization", "Content-Length", "host"]:
            with self.subTest(header=header):
                with self.assertRaises(ValueError):
                    self.generate(mcp_auth={"a": {"url": "https://example.com/mcp", "headers": {header: "x"}}})

    def test_mcp_duplicate_header_case_rejected(self):
        # object_pairs_hook catches exact duplicates; case-insensitive duplicates are checked too.
        with self.assertRaises(ValueError):
            self.generate(mcp_auth={"a": {"url": "https://example.com/mcp", "headers": {"X-A": "1", "x-a": "2"}}})

    def test_mcp_header_value_injection_rejected(self):
        for value in ['bad"value', 'bad;value', 'bad\nvalue', 'bad$var', ' bad', 'bad ']:
            with self.subTest(value=value):
                with self.assertRaises(ValueError):
                    self.generate(mcp_auth={"a": {"url": "https://example.com/mcp", "headers": {"X-Ok": value}}})

    def test_mcp_unknown_field_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(mcp_auth={"a": {"url": "https://example.com/mcp", "headers": {}, "extra": True}})

    def test_mcp_empty_object_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(mcp_auth={})

    def test_mcp_http_internal_upstream_allowed(self):
        git_count, mcp_count, _, nginx = self.generate(
            mcp_auth={"local": {"url": "http://mcp-grafana:8000/mcp"}}
        )
        self.assertEqual((git_count, mcp_count), (0, 1))
        self.assertIn("proxy_pass http://mcp-grafana:8000/mcp;", nginx)
        self.assertIn("proxy_ssl_verify on;", nginx)

    def test_valid_git_with_missing_empty_or_whitespace_mcp_is_git_only(self):
        for name, mcp_auth in [
            ("missing", None),
            ("empty", ""),
            ("whitespace", " \n\t\n"),
        ]:
            with self.subTest(name=name):
                git_count, mcp_count, gitconfig, nginx = self.generate(
                    git_auth='github.com "Basic dGVzdA==";\n',
                    mcp_auth=mcp_auth,
                )
                self.assertEqual((git_count, mcp_count), (1, 0))
                self.assertIn('[url "http://kleidophoros:8080/git/github.com/"]', gitconfig)
                self.assertIn("location ~ ^/git/github\\.com/", nginx)
                self.assertNotIn("location = /mcp/", nginx)

    def test_valid_mcp_with_missing_empty_or_whitespace_git_is_mcp_only(self):
        for name, git_auth in [
            ("missing", None),
            ("empty", ""),
            ("whitespace", " \n\t\n"),
        ]:
            with self.subTest(name=name):
                git_count, mcp_count, gitconfig, nginx = self.generate(
                    git_auth=git_auth,
                    mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer TOKEN"}}},
                )
                self.assertEqual((git_count, mcp_count), (0, 1))
                self.assertNotIn("insteadOf =", gitconfig)
                self.assertIn('[protocol "ssh"]', gitconfig)
                self.assertIn("location = /mcp/github {", nginx)
                self.assertNotIn("include /run/secrets/git-auth;", nginx)

    def test_invalid_nonempty_git_fails_even_when_mcp_valid(self):
        with self.assertRaises(ValueError):
            self.generate(
                git_auth="github.com Bearer nope\n",
                mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/"}},
            )

    def test_invalid_nonempty_mcp_fails_even_when_git_valid(self):
        with self.assertRaises(ValueError):
            self.generate(
                git_auth='github.com "Basic dGVzdA==";\n',
                mcp_auth="{not json",
            )

    def test_comments_only_git_auth_is_nonempty_invalid(self):
        with self.assertRaises(ValueError):
            self.generate(git_auth="# github.com \"Basic dGVzdA==\";\n\n")

    def test_origin_validation_without_host_filter(self):
        _, _, _, nginx = self.generate(git_auth='github.com "Basic dGVzdA==";\n')
        self.assertIn("map $http_origin $kleidophoros_block_origin", nginx)
        self.assertIn("if ($kleidophoros_block_origin)", nginx)
        self.assertNotIn("$http_host", nginx)
        self.assertNotIn("return 421", nginx)

    def test_git_hostname_override_only_changes_client_config(self):
        auth = 'github.com "Basic dGVzdA==";\n'
        _, _, _, default_nginx = self.generate(git_auth=auth)
        for host in ('proxy', 'git-proxy', 'git-proxy.internal.example'):
            with self.subTest(host=host), patch.dict(os.environ, {'KLEIDOPHOROS_HOST': host}):
                _, _, gitconfig, nginx = self.generate(git_auth=auth)
                self.assertIn(f'[url "http://{host}:8080/git/github.com/"]', gitconfig)
                self.assertEqual(nginx, default_nginx)

    def test_invalid_git_hostname_override_rejected(self):
        for host in ('', '-proxy', 'proxy-', 'proxy..example', 'proxy:8080',
                     'http://proxy', 'proxy/path', 'proxy\n', 'proxy"', 'a' * 64):
            with self.subTest(host=host), patch.dict(os.environ, {'KLEIDOPHOROS_HOST': host}):
                with self.assertRaisesRegex(ValueError, 'Invalid KLEIDOPHOROS_HOST'):
                    self.generate(git_auth='github.com "Basic dGVzdA==";\n')

    def test_git_config_still_uses_fixed_proxy_route(self):
        _, _, gitconfig, _ = self.generate(git_auth='github.com "Basic dGVzdA==";\n')
        self.assertIn('[url "http://kleidophoros:8080/git/github.com/"]', gitconfig)
        self.assertIn("insteadOf = https://github.com/", gitconfig)
        self.assertIn("insteadOf = git@github.com:", gitconfig)
        self.assertIn("insteadOf = ssh://git@github.com/", gitconfig)

    def test_mcp_location_does_not_expose_git_auth_vars(self):
        _, _, _, nginx = self.generate(
            git_auth='github.com "Basic dGVzdA==";\n',
            mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer TOKEN"}}},
        )
        # MCP location should set its own auth/host and not contain $git_authorization.
        mcp_block = nginx.split("location = /mcp/github {", 1)[1].split("location = /healthz", 1)[0]
        self.assertNotIn("$git_authorization", mcp_block)
        self.assertNotIn("$git_host", mcp_block)
        self.assertIn('proxy_set_header Authorization "Bearer TOKEN";', mcp_block)
        self.assertIn("proxy_set_header Host api.githubcopilot.com;", mcp_block)

    def test_mcp_location_clears_client_authorization_when_not_configured(self):
        _, _, _, nginx = self.generate(
            mcp_auth={"local": {"url": "http://mcp-grafana:8000/mcp", "headers": {"X-Custom": "ok"}}}
        )
        mcp_block = nginx.split("location = /mcp/local {", 1)[1].split("location = /healthz", 1)[0]
        self.assertIn('proxy_set_header Authorization "";', mcp_block)
        self.assertIn('proxy_set_header X-Custom "ok";', mcp_block)

    def test_mcp_location_does_not_double_set_authorization_when_configured(self):
        _, _, _, nginx = self.generate(
            mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer TOKEN"}}}
        )
        mcp_block = nginx.split("location = /mcp/github {", 1)[1].split("location = /healthz", 1)[0]
        self.assertEqual(mcp_block.count('proxy_set_header Authorization '), 1)
        self.assertIn('proxy_set_header Authorization "Bearer TOKEN";', mcp_block)

    def test_mcp_location_hides_upstream_auth_challenge_headers(self):
        _, _, _, nginx = self.generate(
            mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer TOKEN"}}}
        )
        mcp_block = nginx.split("location = /mcp/github {", 1)[1].split("location = /healthz", 1)[0]
        self.assertIn("proxy_hide_header WWW-Authenticate;", mcp_block)
        self.assertIn("proxy_hide_header Proxy-Authenticate;", mcp_block)
        # Server-level hide also present (defense in depth / applies to git locations too).
        self.assertIn("proxy_hide_header WWW-Authenticate;", nginx)
        self.assertIn("proxy_hide_header Proxy-Authenticate;", nginx)

    def test_git_auth_headers_are_scoped_to_git_location_not_server(self):
        _, _, _, nginx = self.generate(
            git_auth='github.com "Basic dGVzdA==";\n',
            mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/"}},
        )
        server_prefix = nginx.split("location ~ ^/git/", 1)[0]
        self.assertNotIn("proxy_set_header Host $git_host;", server_prefix)
        self.assertNotIn("proxy_set_header Authorization $git_authorization;", server_prefix)
        git_block = nginx.split("location ~ ^/git/github\\.com/", 1)[1].split("location = /mcp/github", 1)[0]
        self.assertIn("proxy_set_header Host $git_host;", git_block)
        self.assertIn("proxy_set_header Authorization $git_authorization;", git_block)

    def test_combined_mode_git_credentials_do_not_leak_into_mcp_location(self):
        _, _, _, nginx = self.generate(
            git_auth='github.com "Basic dGVzdA==";\n',
            mcp_auth={"local": {"url": "http://mcp-grafana:8000/mcp"}},
        )
        mcp_block = nginx.split("location = /mcp/local {", 1)[1].split("location = /healthz", 1)[0]
        self.assertNotIn("$git_authorization", mcp_block)
        self.assertNotIn("$git_host", mcp_block)
        self.assertIn('proxy_set_header Authorization "";', mcp_block)

    def test_git_location_repeats_common_proxy_set_headers_after_override(self):
        _, _, _, nginx = self.generate(git_auth='github.com "Basic dGVzdA==";\n')
        git_block = nginx.split("location ~ ^/git/github\\.com/", 1)[1].split("location @mcp_upstream_auth_error", 1)[0]
        self.assertIn('proxy_set_header Host $git_host;', git_block)
        self.assertIn('proxy_set_header Authorization $git_authorization;', git_block)
        self.assertIn('proxy_set_header Connection "";', git_block)
        self.assertIn('proxy_set_header Proxy-Authorization "";', git_block)
        self.assertIn('proxy_set_header Cookie "";', git_block)

    def test_mcp_location_maps_upstream_401_403_to_neutral_502(self):
        _, _, _, nginx = self.generate(
            mcp_auth={"github": {"url": "https://api.githubcopilot.com/mcp/", "headers": {"Authorization": "Bearer TOKEN"}}}
        )
        mcp_block = nginx.split("location = /mcp/github {", 1)[1].split("location @mcp_upstream_auth_error", 1)[0]
        self.assertIn("proxy_intercept_errors on;", mcp_block)
        self.assertIn("error_page 401 403 =502 @mcp_upstream_auth_error;", mcp_block)
        self.assertIn("js_content mcp.auth_error;", nginx)

    def test_runtime_generator_writes_only_gitconfig_and_default_conf(self):
        # Production runs with read_only rootfs; only /run and /srv are writable.
        # The main nginx config must be immutable in the image, not generated at startup.
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = root / "git-auth"
            auth.write_text('github.com "Basic dGVzdA==";\n', encoding="utf-8")
            mcp = root / "mcp-auth"
            mcp.write_text(json.dumps({"github": {"url": "https://api.githubcopilot.com/mcp/"}}), encoding="utf-8")
            git_template = root / "gitconfig.template"
            git_template.write_text(GIT_TEMPLATE, encoding="utf-8")
            nginx_template = root / "proxy.conf.template"
            nginx_template.write_text(NGINX_TEMPLATE, encoding="utf-8")
            git_out = root / "gitconfig"
            nginx_out = root / "default.conf"
            sentinel = root / "nginx.conf"
            self.gen.generate(
                auth,
                git_template,
                nginx_template,
                git_out,
                nginx_out,
                mcp,
            )
            self.assertTrue(git_out.exists())
            self.assertTrue(nginx_out.exists())
            self.assertFalse(sentinel.exists())
            self.assertEqual(sorted(p.name for p in root.iterdir()), [
                "default.conf", "git-auth", "gitconfig", "gitconfig.template",
                "mcp-auth", "proxy.conf.template",
            ])

    def test_dockerfile_installs_immutable_main_nginx_config(self):
        dockerfile = (Path(__file__).resolve().parents[1] / "Dockerfile").read_text(encoding="utf-8")
        self.assertIn("COPY templates/nginx.conf.template /etc/nginx/nginx.conf", dockerfile)
        self.assertNotIn("NGINX_MAIN_CONFIG", (Path(__file__).resolve().parents[1] / "scripts" / "generate-config.py").read_text(encoding="utf-8"))

    def test_compose_read_only_has_no_etc_nginx_writable_mount(self):
        compose = (Path(__file__).resolve().parents[1] / "compose.yml").read_text(encoding="utf-8")
        self.assertIn("read_only: true", compose)
        self.assertNotIn("/etc/nginx", compose)

    def test_entrypoint_runs_generator_only(self):
        entrypoint = (Path(__file__).resolve().parents[1] / "docker-entrypoint.d" / "10-generate-config.sh").read_text(encoding="utf-8")
        self.assertIn("python3 /opt/kleidophoros/generate-config.py", entrypoint)
        self.assertNotIn("nginx.conf", entrypoint)
        self.assertNotIn("/etc/nginx", entrypoint)

    def test_main_nginx_template_loads_njs_for_mcp_auth_error_handler(self):
        main = (Path(__file__).resolve().parents[1] / "templates" / "nginx.conf.template").read_text(encoding="utf-8")
        self.assertIn("load_module modules/ngx_http_js_module.so;", main)
        self.assertIn("js_import mcp from /opt/kleidophoros/mcp_errors.js;", main)
        self.assertIn("include /etc/nginx/conf.d/*.conf;", main)

    def test_mcp_auth_error_js_clears_challenges_and_returns_neutral_502(self):
        js = (Path(__file__).resolve().parents[1] / "scripts" / "mcp_errors.js").read_text(encoding="utf-8")
        self.assertIn("delete r.headersOut['WWW-Authenticate']", js)
        self.assertIn("delete r.headersOut['Proxy-Authenticate']", js)
        self.assertIn("r.return(502", js)
        self.assertIn("proxy administrator intervention required", js)
        self.assertNotIn("Bearer", js)
        self.assertNotIn("TOKEN", js)

    def test_generated_config_file_permissions(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = root / "git-auth"
            auth.write_text('github.com "Basic dGVzdA==";\n', encoding="utf-8")
            mcp = root / "mcp-auth"
            mcp.write_text('{"github":{"url":"https://api.githubcopilot.com/mcp/","headers":{"Authorization":"Bearer TOKEN"}}}', encoding="utf-8")
            git_template = root / "gitconfig.template"
            git_template.write_text(GIT_TEMPLATE, encoding="utf-8")
            nginx_template = root / "proxy.conf.template"
            nginx_template.write_text(NGINX_TEMPLATE, encoding="utf-8")
            git_out = root / "gitconfig"
            nginx_out = root / "default.conf"
            self.gen.generate(auth, git_template, nginx_template, git_out, nginx_out, mcp)
            self.assertEqual(oct(git_out.stat().st_mode & 0o777), '0o644')
            self.assertEqual(oct(nginx_out.stat().st_mode & 0o777), '0o600')


if __name__ == "__main__":
    unittest.main()
