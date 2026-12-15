"""Tests for `gwk clean` and the pre-commit hook. Stdlib only; every repo is a temp dir.

Fixtures that look like secrets or addresses are assembled at run time, so this file itself stays
clean under the same gate it tests. All names are invented.
"""

import os
import subprocess
import sys
import tempfile
import unittest

BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "bin")
GWK = os.path.join(BIN, "gwk.py")
PRE_COMMIT = os.path.join(BIN, "pre-commit")
sys.path.insert(0, BIN)

import gwk  # noqa: E402

NAME = "Erika Mustermann"
KEY = "-----BEGIN " + "RSA PRIVATE KEY-----"
TOKEN = "gh" + "p_" + "a1B2c3D4e5F6g7H8i9J0k1L2m3N4o5P6q7R8"
USERS = "/" + "Users" + "/erika/project"
HOMES = "/" + "home" + "/erika/project"
MAIL = "erika" + "@" + "musterfirma.de"
PUBLIC_IP = ".".join(["8", "8", "8", "8"])
HRB = "HR" + "B 12345"


class Repo:
    """A throwaway git repo with an optional `[clean]` config and a deny-list file."""

    def __init__(self, test, config="enabled = true", deny=None):
        self.tmp = tempfile.TemporaryDirectory()
        test.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "repo")
        os.makedirs(self.root)
        self.deny = None
        if deny is not None:
            self.deny = os.path.join(self.tmp.name, "deny.txt")
            with open(self.deny, "w") as f:
                f.write(deny)
        self.git("init", "-q")
        toml = 'schema = 1\nname = "project"\n'
        if config is not None:
            toml += f"[clean]\n{config}\n"
        self.write("groundwork-layer.toml", toml)

    def git(self, *args):
        return subprocess.run(["git", "-C", self.root, *args], capture_output=True, text=True, check=True)

    def write(self, name, text, add=True):
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        if add:
            self.git("add", name)

    def clean(self, *args, deny=True, home=None):
        env = dict(os.environ, GWK_CLEAN_GITLEAKS="0", GWK_LAYER=self.root,
                   HOME=home or self.tmp.name)
        env["GROUNDWORK_DENY"] = (self.deny or "") if deny else os.path.join(self.tmp.name, "absent.txt")
        if not self.deny and deny:
            env["GROUNDWORK_DENY"] = os.path.join(self.tmp.name, "absent.txt")
        return subprocess.run([sys.executable, GWK, "clean", *args], capture_output=True, text=True,
                              env=env, cwd=self.root)


class Rules(unittest.TestCase):
    def check(self, text, rule, config="enabled = true", deny=None):
        bad = Repo(self, config, deny)
        bad.write("notes.md", f"line one\n{text}\n")
        done = bad.clean()
        self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
        self.assertIn("notes.md:2: " + rule, done.stdout)
        self.assertNotIn(text.strip(), done.stdout + done.stderr)
        good = Repo(self, config, deny)
        good.write("notes.md", "line one\nnothing to see here\n")
        done = good.clean()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_private_key(self):
        self.check(KEY, "secret (private-key)")

    def test_token_shape(self):
        self.check(f"token = {TOKEN}", "secret (github-token)")

    def test_private_paths(self):
        self.check(f"see {USERS}/notes", "private path")
        self.check(f"see {HOMES}/notes", "private path")
        self.check("see ~/Documents/taxes", "private path")
        self.check("see C:" + "\\" + "Users" + "\\erika\\file", "private path")

    def test_placeholder_paths_pass(self):
        repo = Repo(self)
        repo.write("a.md", "use /" + "Users/<name>/x and /" + "home/$USER/y\n")
        self.assertEqual(repo.clean().returncode, 0)

    def test_email(self):
        self.check(f"write to {MAIL}", "e-mail address")

    def test_email_exemptions(self):
        repo = Repo(self, 'enabled = true\nallow_emails = ["security@firma.de"]')
        repo.write("a.md", "\n".join([
            "a@example.com", "b@example.org", "c@example.net", "d@mail.example.com",
            "1234+erika@users.noreply.github.com", "noreply@github.com", "security@firma.de",
            "a@b.example", "t@shop.test", "x@y.invalid", "dev@app.localhost"]) + "\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 0, done.stdout)

    def test_allow_list_is_exact(self):
        repo = Repo(self, 'enabled = true\nallow_emails = ["security@firma.de"]')
        repo.write("a.md", "other@firma.de\n")
        self.assertEqual(repo.clean().returncode, 1)

    def test_ipv4(self):
        self.check(f"host {PUBLIC_IP}", "ipv4 address")
        repo = Repo(self)
        repo.write("a.md", "192.0.2.7 10.1.2.3 192.168.0.1\n")
        self.assertEqual(repo.clean().returncode, 0)

    def test_german_identifier(self):
        self.check(f"Amtsgericht {HRB}", "german registration identifier")

    def test_line_marker_skips_that_line_only(self):
        for marker in ("<!-- gwk:clean-allow -->", "# gwk:clean-allow"):
            repo = Repo(self)
            repo.write("a.md", f"host {PUBLIC_IP} {marker}\nhost {PUBLIC_IP}\n")
            done = repo.clean()
            self.assertEqual(done.returncode, 1, done.stdout)
            self.assertNotIn("a.md:1:", done.stdout)
            self.assertIn("a.md:2: ipv4 address", done.stdout)

    def test_line_marker_covers_the_deny_list_and_decision_shape(self):
        repo = Repo(self, deny="mustermann\\b\n")
        repo.write("a.md", f"{NAME} decided this <!-- gwk:clean-allow -->\n(Mustermann, 2026-03-02) ok\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 1, done.stdout)
        self.assertNotIn("a.md:1:", done.stdout)
        self.assertIn("a.md:2: deny-list rule 1", done.stdout)
        self.assertIn("a.md:2: decision attributed to a person", done.stdout)

    def test_line_marker_applies_per_line_in_the_text_scanner(self):
        # gitleaks findings come from its own report and are not filtered by this marker (see the standard).
        hits = gwk.clean_scan_text("a.md", f"{MAIL} # gwk:clean-allow\n{MAIL}\n", [], set())
        self.assertEqual(hits, ["a.md:2: e-mail address"])

    def test_deny_list_reports_rule_number_not_text(self):
        deny = "# names\n\nmustermann\\b\nsecret-host-\\d+\n"
        repo = Repo(self, deny=deny)
        repo.write("a.md", "fine\nvisit SECRET-HOST-42 today\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 1)
        self.assertIn("a.md:2: deny-list rule 4", done.stdout)
        self.assertNotIn("secret-host", (done.stdout + done.stderr).lower())

    def test_deny_list_passes_when_nothing_matches(self):
        repo = Repo(self, deny="mustermann\n")
        repo.write("a.md", "nothing\n")
        self.assertEqual(repo.clean().returncode, 0)

    def test_invalid_deny_regex_fails_by_number(self):
        repo = Repo(self, deny="ok\n(unclosed\n")
        repo.write("a.md", "x\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 1)
        self.assertIn("deny-list rule 2", done.stdout)

    def test_missing_deny_list_is_a_notice(self):
        repo = Repo(self)
        repo.write("a.md", "x\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 0)
        self.assertIn("notice", done.stdout)

    def test_attribution_near_a_deny_name(self):
        repo = Repo(self, deny="mustermann\n")
        repo.write("a.md", "Erika Mustermann decided to ship it\n")
        done = repo.clean()
        self.assertIn("a.md:1: decision attributed to a person", done.stdout)
        self.assertIn("a.md:1: deny-list rule 1", done.stdout)
        self.assertNotIn("Mustermann", done.stdout)

    def test_attribution_needs_the_verb_close_by(self):
        repo = Repo(self, deny="mustermann\n")
        far = "Mustermann " + "word " * 8 + "decided"
        repo.write("a.md", far + "\n")
        self.assertNotIn("attributed", repo.clean().stdout)

    def test_decision_shape_without_any_deny_list(self):
        self.check(f"as ruled ({NAME}, 2026-03-02)", "decision attributed to a person")

    def test_a_decision_cited_by_id_and_date_passes(self):
        repo = Repo(self)
        repo.write("a.md", "per decision D-12 (2026-03-02) we ship\n")
        self.assertEqual(repo.clean().returncode, 0)


class Exemptions(unittest.TestCase):
    def test_named_files_are_exempt(self):
        repo = Repo(self, deny="mustermann\n")
        text = f"{NAME} <{MAIL}>\n"
        for name in ("LICENSE", "NOTICE", "CONTRIBUTORS", "CONTRIBUTORS.md",
                     ".groundwork/contributors", ".groundwork/allowed-signers"):
            repo.write(name, text)
        self.assertEqual(repo.clean().returncode, 0, repo.clean().stdout)

    def test_changelog_authorship_lines_only(self):
        repo = Repo(self)
        repo.write("CHANGELOG.md", f"- fix thing, thanks to {NAME} <{MAIL}>\n")
        self.assertEqual(repo.clean().returncode, 0)
        repo.write("CHANGELOG.md", f"- mail {MAIL} for details\n")
        self.assertEqual(repo.clean().returncode, 1)

    def test_secrets_are_never_exempt_by_name(self):
        repo = Repo(self)
        repo.write("CHANGELOG.md", f"thanks {KEY}\n")
        self.assertEqual(repo.clean().returncode, 1)

    def test_config_exempt_paths_and_dirs(self):
        repo = Repo(self, 'enabled = true\nexempt = ["fixtures/", "docs/sample.md"]')
        repo.write("fixtures/a.md", MAIL + "\n")
        repo.write("docs/sample.md", MAIL + "\n")
        self.assertEqual(repo.clean().returncode, 0)
        repo.write("docs/other.md", MAIL + "\n")
        self.assertEqual(repo.clean().returncode, 1)

    def test_untracked_and_binary_files_are_not_scanned(self):
        repo = Repo(self)
        repo.write("untracked.md", MAIL + "\n", add=False)
        path = os.path.join(repo.root, "b.bin")
        with open(path, "wb") as f:
            f.write(b"\0" + MAIL.encode())
        repo.git("add", "b.bin")
        self.assertEqual(repo.clean().returncode, 0)


class OptIn(unittest.TestCase):
    def test_is_enabled(self):
        self.assertEqual(Repo(self).clean("--is-enabled").returncode, 0)
        self.assertEqual(Repo(self, config=None).clean("--is-enabled").returncode, 1)
        self.assertEqual(Repo(self, config="enabled = false").clean("--is-enabled").returncode, 1)

    def test_if_enabled_does_nothing_when_off(self):
        repo = Repo(self, config=None)
        repo.write("a.md", MAIL + "\n")
        done = repo.clean("--if-enabled")
        self.assertEqual((done.returncode, done.stdout), (0, ""))

    def test_the_base_layer_does_not_enable_it(self):
        self.assertFalse(gwk.clean_enabled(gwk.BASE_ROOT))


class Staged(unittest.TestCase):
    def test_staged_reads_the_index_not_the_work_tree(self):
        repo = Repo(self)
        repo.write("a.md", "clean\n")
        repo.write("a.md", MAIL + "\n", add=False)         # dirty in the work tree only
        self.assertEqual(repo.clean("--staged").returncode, 0)
        repo.write("b.md", MAIL + "\n")
        self.assertEqual(repo.clean("--staged").returncode, 1)

    def test_staged_ignores_unstaged_files(self):
        repo = Repo(self)
        repo.write("a.md", "ok\n")
        repo.git("-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "x")
        repo.write("a.md", MAIL + "\n", add=False)
        self.assertEqual(repo.clean("--staged").returncode, 0)

    def hook(self, repo):
        env = dict(os.environ, GWK_CLEAN_GITLEAKS="0", GROUNDWORK_DENY=os.path.join(repo.tmp.name, "none"))
        env.pop("GWK_LAYER", None)
        return subprocess.run([sys.executable, PRE_COMMIT], capture_output=True, text=True,
                              env=env, cwd=repo.root)

    def test_pre_commit_hook_blocks_when_enabled_only(self):
        repo = Repo(self)
        repo.write("a.md", MAIL + "\n")
        self.assertEqual(self.hook(repo).returncode, 1)
        off = Repo(self, config=None)
        off.write("a.md", MAIL + "\n")
        self.assertEqual(self.hook(off).returncode, 0)


class Output(unittest.TestCase):
    def test_no_matched_text_anywhere_in_the_output(self):
        repo = Repo(self, deny="mustermann\n")
        repo.write("a.md", "\n".join([KEY, TOKEN, USERS, MAIL, PUBLIC_IP, HRB,
                                      f"{NAME} said yes ({NAME}, 2026-03-02)"]) + "\n")
        done = repo.clean()
        self.assertEqual(done.returncode, 1)
        out = done.stdout + done.stderr
        for secret in (TOKEN, USERS, MAIL, PUBLIC_IP, HRB, NAME, "Mustermann", "erika"):
            self.assertNotIn(secret, out)
        self.assertEqual(out.count("a.md:"), len([l for l in out.splitlines() if "a.md:" in l]))


class Wiring(unittest.TestCase):
    def test_justfile_runs_clean_only_when_enabled_and_checks_the_hook(self):
        with open(os.path.join(os.path.dirname(BIN), "groundwork.just"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('clean --is-enabled; then echo "=== clean ==="', text)
        self.assertIn("pre-commit", text)


if __name__ == "__main__":
    unittest.main()
