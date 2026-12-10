import importlib.util
import tempfile
import unittest
from pathlib import Path


def load_generator():
    script = Path(__file__).resolve().parents[1] / "scripts" / "generate-config.py"
    spec = importlib.util.spec_from_file_location("generate_config", script)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


class GenerateConfigTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.gen = load_generator()

    def generate(self, git_auth):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            auth = root / "git-auth"
            auth.write_text(git_auth, encoding="utf-8")
            git_template = root / "gitconfig.template"
            git_template.write_text(
                '@@URLS@@\n\n[protocol "ssh"]\n    allow = never\n',
                encoding="utf-8",
            )
            nginx_template = root / "proxy.conf.template"
            nginx_template.write_text(
                "map $git_host $git_authorization {\n"
                '    default "";\n'
                "    include /run/secrets/git-auth;\n"
                "}\n"
                "server {\n"
                "@@LOCATIONS@@\n"
                "}\n",
                encoding="utf-8",
            )
            git_out = root / "gitconfig"
            nginx_out = root / "default.conf"
            count = self.gen.generate(
                auth,
                git_template,
                nginx_template,
                git_out,
                nginx_out,
            )
            return (
                count,
                git_out.read_text(encoding="utf-8"),
                nginx_out.read_text(encoding="utf-8"),
            )

    def test_generates_git_routes(self):
        count, gitconfig, nginx = self.generate(
            'github.com "Basic dGVzdA==";\n'
            'gitlab.com "Basic dGVzdA==";\n'
        )
        self.assertEqual(count, 2)
        self.assertIn('[url "http://proxy:8080/git/github.com/"]', gitconfig)
        self.assertIn("insteadOf = git@github.com:", gitconfig)
        self.assertIn("location ~ ^/git/github\\.com/", nginx)
        self.assertIn("set $git_host github.com;", nginx)
        self.assertNotIn("mcp", nginx.lower())

    def test_duplicate_git_host_rejected(self):
        with self.assertRaises(ValueError):
            self.generate(
                'github.com "Basic dGVzdA==";\n'
                'github.com "Basic dGVzdA==";\n'
            )

    def test_invalid_git_entry_rejected(self):
        with self.assertRaises(ValueError):
            self.generate("github.com Bearer nope\n")

    def test_anonymous_upstream_allowed(self):
        count, _, nginx = self.generate('git.example.org "";\n')
        self.assertEqual(count, 1)
        self.assertIn("set $git_host git.example.org;", nginx)


if __name__ == "__main__":
    unittest.main()
