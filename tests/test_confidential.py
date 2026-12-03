"""Tests for the confidential skill: `claude/skills/confidential/`. Stdlib only.

Run with `just gwk-test`. Every test works in a temporary directory with its own HOME and a fake
local model on 127.0.0.1, and uses the `plain` store backend. All data is fictional.
"""

import base64
import json
import os
import random
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import unittest.mock
from http.server import BaseHTTPRequestHandler, HTTPServer

SKILL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "claude", "skills", "confidential")
SCRIPT = os.path.join(SKILL, "scripts", "confidential.py")
GUARD = os.path.join(SKILL, "hooks", "guard.py")
sys.path.insert(0, os.path.join(SKILL, "scripts"))

import confidential  # noqa: E402

IBAN = "DE89 3704 0044 0532 0130 00"  # the well-known documentation example
TAX_ID = "12345678901"
NAME = "Alice Example"
EMAIL = "alice@example.invalid"
DOCUMENT = f"""ACME Revenue Office - Tax notice dated 2024-03-02
Taxpayer: {NAME}
Tax ID: {TAX_ID}
IBAN: {IBAN}
Contact: {EMAIL}
"""
VALUES = [IBAN, TAX_ID, NAME, EMAIL]

CANNED = {
    "category": "tax-notice", "date": "2024-03-02", "title": f"Tax notice for {NAME}",
    "sensitive": [{"kind": "person-name", "text": NAME, "suggested_name": "ACME_TAXPAYER"},
                  {"kind": "tax-id", "text": TAX_ID, "suggested_name": "ACME_TAX_ID"}],
    "summary": f"Notice to {NAME} (tax id {TAX_ID}) about a payment to {IBAN.replace(' ', '')}.",
}


class FakeModel:
    """A local server answering /v1/chat/completions with canned JSON, counting the requests."""

    def __init__(self, canned):
        outer = self
        self.canned, self.hits, self.last, self.finish, self.requests = canned, 0, None, "stop", []
        self.responder = None  # optional: request -> the reply's content text

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self):
                outer.last = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.requests.append(outer.last)
                outer.hits += 1
                content = outer.responder(outer.last) if outer.responder else json.dumps(outer.canned)
                body = json.dumps({"choices": [{"finish_reason": outer.finish,
                                                "message": {"content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.end_headers()
                try:
                    self.wfile.write(body)
                except (BrokenPipeError, ConnectionResetError):
                    pass  # the client gave up first (a timeout test)

            def log_message(self, *_):
                pass

        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}/v1/chat/completions"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = os.path.realpath(self.tmp.name)
        self.home = os.path.join(self.dir, "home")
        os.makedirs(self.home)
        self.store = os.path.join(self.dir, "vault", "store.json")
        self.out = os.path.join(self.dir, "filled")
        self.model = FakeModel(CANNED)
        self.addCleanup(self.model.close)
        self.config = self.write_config()

    def write_config(self, extra="", endpoint=None):
        path = os.path.join(self.dir, "config.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f'[confidential]\nenabled = true\nendpoint = "{endpoint or self.model.url}"\nmodel = "local"\n'
                    f'store = "{self.store}"\noutput_dir = "{self.out}"\nstore_backend = "plain"\n{extra}')
        return path

    def run_cli(self, *args, stdin="", config=None):
        env = dict(os.environ, HOME=self.home, GWK_CONFIDENTIAL_CONFIG=config or self.config)
        return subprocess.run([sys.executable, SCRIPT, *args], input=stdin, capture_output=True, text=True, env=env)

    def write(self, name, text):
        path = os.path.join(self.dir, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def stored(self):
        with open(self.store, encoding="utf-8") as f:
            return json.load(f)["entries"]

    def add(self, name, kind, value):
        proc = self.run_cli("store", "add", name, "--kind", kind, "--from-stdin", stdin=value)
        self.assertEqual(proc.returncode, 0, proc.stderr)

    def assertNoValue(self, *texts):
        for text in texts:
            for v in VALUES:
                self.assertNotIn(v, text)
                self.assertNotIn(v.replace(" ", ""), text)


class Ingest(Base):
    def test_ingest_stores_values_and_prints_only_placeholders(self):
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertNoValue(proc.stdout, proc.stderr.replace("warning: store_backend=plain", ""))
        self.assertIn("category: tax-notice", proc.stdout)
        self.assertIn("date: 2024-03-02", proc.stdout)
        self.assertIn("{{ACME_TAXPAYER}}", proc.stdout)
        self.assertIn("{{ACME_TAX_ID}}", proc.stdout)
        entries = self.stored()
        self.assertEqual(entries["ACME_TAX_ID"]["value"], TAX_ID)
        self.assertEqual({e["value"] for e in entries.values()} & set(VALUES), set(VALUES))
        self.assertEqual(entries["ACME_TAX_ID"]["kind"], "tax-id")
        self.assertEqual(entries["ACME_TAX_ID"]["source"], "notice.txt")

    def test_a_model_summary_that_leaks_an_unstored_value_is_blocked(self):
        self.model.canned = dict(CANNED, summary="Call +49 30 7654321 about {{ACME_TAX_ID}}.")
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT))
        self.assertEqual(proc.returncode, 1)
        self.assertRegex(proc.stdout, r"^BLOCKED: 1 matches \(kinds: phone\)$")

    def test_second_ingest_reuses_names(self):
        path = self.write("notice.txt", DOCUMENT)
        self.run_cli("ingest", path)
        before = self.stored()
        proc = self.run_cli("ingest", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(set(self.stored()), set(before))
        self.assertIn("names added: (none)", proc.stdout)
        self.assertIn("ACME_TAX_ID", proc.stdout.split("names reused:")[1])

    def test_label_only_category_prints_only_category_and_date(self):
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT),
                            config=self.write_config('label_only = ["Tax-Notice"]\n'))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stdout.strip().splitlines(), ["category: tax-notice", "date: 2024-03-02"])
        self.assertIn("ACME_TAX_ID", self.stored())

    def test_unreachable_model_stores_and_prints_nothing(self):
        config = self.write_config(endpoint="http://127.0.0.1:9/v1/chat/completions")
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT), config=config)
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        self.assertEqual(proc.stdout, "")
        self.assertFalse(os.path.exists(self.store))
        self.assertNoValue(proc.stderr)

    def test_a_cut_off_reply_stores_and_prints_nothing(self):
        self.model.finish = "length"
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT))
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        self.assertIn("cut off", proc.stderr)
        self.assertEqual(proc.stdout, "")
        self.assertFalse(os.path.exists(self.store))

    def test_request_options_reach_the_model_but_cannot_replace_the_prompt(self):
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT),
                            config=self.write_config('request_options = { reasoning_effort = "none" }\n'))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model.last["reasoning_effort"], "none")
        proc = self.run_cli("config", config=self.write_config('request_options = { model = "other" }\n'))
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)

    def _image_parts(self, request):
        content = request["messages"][-1]["content"]
        return [part for part in content if isinstance(content, list) and part.get("type") == "image_url"]

    def test_an_image_is_transcribed_by_the_local_model_then_extracted(self):
        path = os.path.join(self.dir, "letter.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG fake image bytes")
        proc = self.run_cli("ingest", path)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model.hits, 2)
        (part,) = self._image_parts(self.model.requests[0])
        self.assertTrue(part["image_url"]["url"].startswith("data:image/png;base64,"))
        self.assertIn("ACME_TAX_ID", self.stored())
        self.assertNoValue(proc.stdout)

    def test_a_pdf_without_a_text_layer_is_read_page_by_page_from_its_images(self):
        pages = self.write("pages.py", "import os, sys\nfor n in (1, 2):\n"
                                       "    open(os.path.join(sys.argv[1], f'p{n}.jpg'), 'wb').write(b'jpg')\n")
        config = self.write_config(f'text_command = ["{sys.executable}", "-c", ""]\n'
                                   f'image_command = ["{sys.executable}", "{pages}", "{{out}}"]\n')
        proc = self.run_cli("ingest", self.write("scan.pdf", "%PDF photo"), config=config)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([len(self._image_parts(r)) for r in self.model.requests], [1, 1, 0])
        self.assertTrue(self._image_parts(self.model.requests[0])[0]["image_url"]["url"].startswith("data:image/jpeg"))
        self.assertEqual(self.stored()["ACME_TAX_ID"]["page"], 1)

    def test_a_pdf_with_a_text_layer_never_runs_the_image_command(self):
        text = self.write("text.py", f"print({DOCUMENT!r})\n")
        marker = os.path.join(self.dir, "image-command-ran")
        config = self.write_config(f'text_command = ["{sys.executable}", "{text}"]\n'
                                   f'image_command = ["{sys.executable}", "-c", "open(r\'{marker}\', \'w\')"]\n')
        proc = self.run_cli("ingest", self.write("digital.pdf", "%PDF text"), config=config)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(self.model.hits, 1)
        self.assertFalse(os.path.exists(marker))

    def test_a_surname_on_its_own_becomes_the_placeholder(self):
        self.model.canned = dict(CANNED, summary="Notice to Ms Example about her tax id.")
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("Ms {{ACME_TAXPAYER}}", proc.stdout)
        self.assertNotIn("Example", proc.stdout)

    def test_the_filter_blocks_a_surname_on_its_own(self):
        self.add("ACME_TAXPAYER", "person-name", NAME)
        proc = self.run_cli("filter", stdin="Letter for Ms Example.")
        self.assertEqual(proc.returncode, confidential.EXIT_BLOCKED)
        proc = self.run_cli("filter", stdin="An example sentence about examples.")
        self.assertEqual(proc.returncode, 0, proc.stdout)

    def test_remote_endpoint_is_refused(self):
        config = self.write_config(endpoint="http://models.example.invalid/v1/chat/completions")
        proc = self.run_cli("ingest", self.write("notice.txt", DOCUMENT), config=config)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("localhost", proc.stderr)
        self.assertEqual(self.model.hits, 0)

    def test_seed_phrase_stores_nothing_and_skips_the_model(self):
        words = "abandon ability able about above absent absorb abstract absurd abuse access accident".split()
        for name, text in (("line.txt", " ".join(words) + "\n"),
                           ("numbered.txt", "".join(f"{i}. {w}\n" for i, w in enumerate(words, 1))),
                           ("column.txt", "\n".join(words) + "\n")):
            proc = self.run_cli("ingest", self.write(name, "Recovery\n" + text))
            self.assertEqual(proc.returncode, confidential.EXIT_SEED, name)
            self.assertEqual(proc.stdout.strip(), f"seed-phrase suspected in {os.path.join(self.dir, name)}")
            for word in words:
                self.assertNotIn(word, proc.stdout.replace("suspected", "").replace("seed-phrase", "").replace(name, ""))
        self.assertFalse(os.path.exists(self.store))
        self.assertEqual(self.model.hits, 0)

    def test_ordinary_prose_is_not_a_seed_phrase(self):
        self.assertFalse(confidential.seed_phrase_suspected("The notice is due in the first week of March, so pay it."))
        self.assertFalse(confidential.seed_phrase_suspected("one\ntwo\nthree\n"))

    def test_non_text_file_runs_text_command_with_the_path(self):
        extract = self.write("extract.py", f"import sys\nprint(open(sys.argv[1]).read())\n")
        config = self.write_config(f'text_command = ["{sys.executable}", "{extract}", "{{in}}"]\n')
        proc = self.run_cli("ingest", self.write("notice.pdf", DOCUMENT), config=config)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("ACME_TAX_ID", self.stored())

    def test_non_text_file_without_text_command_fails(self):
        proc = self.run_cli("ingest", self.write("notice.pdf", DOCUMENT))
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertEqual(proc.stdout, "")

    def test_layer_detector_stores_its_matches(self):
        document = DOCUMENT + "Ref: ZX-4821-QQ\n"
        config = self.write_config('detectors = [{ kind = "case-ref", regex = "ZX-\\\\d{4}-[A-Z]{2}" }]\n')
        proc = self.run_cli("ingest", self.write("notice.txt", document), config=config)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([e["kind"] for e in self.stored().values() if e["value"] == "ZX-4821-QQ"], ["case-ref"])


class Detectors(unittest.TestCase):
    def kinds(self, text):
        return [k for k, *_ in confidential.detect(text)]

    def test_iban_needs_a_valid_checksum(self):
        self.assertEqual(self.kinds(f"pay {IBAN}"), ["iban"])
        self.assertNotIn("iban", self.kinds("pay DE89 3704 0044 0532 0130 01"))

    def test_generic_kinds(self):
        self.assertEqual(self.kinds(f"mail {EMAIL}"), ["email"])
        self.assertEqual(self.kinds("0x" + "ab" * 20), ["evm-address"])
        self.assertEqual(self.kinds("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t4"), ["btc-address"])
        self.assertEqual(self.kinds("bc1qw508d6qejxtdg4y5r3zarvary0c5xw7kv8f3t5"), [])
        self.assertEqual(self.kinds("due EUR 1,234.50"), ["money"])
        self.assertEqual(self.kinds("call +49 30 1234567"), ["phone"])
        self.assertEqual(self.kinds("id 12345678901"), ["digits"])

    def test_dates_and_short_numbers_are_not_findings(self):
        self.assertEqual(self.kinds("dated 2024-03-02, 03.02.2024 and page 12 of 40"), [])


class Filter(Base):
    def setUp(self):
        super().setUp()
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)
        self.add("ACME_IBAN", "iban", IBAN)
        self.add("ACME_TAXPAYER", "person-name", NAME)

    def blocked(self, text):
        proc = self.run_cli("filter", stdin=text)
        self.assertEqual(proc.returncode, 1, text)
        self.assertRegex(proc.stdout, r"^BLOCKED: \d+ matches \(kinds: .+\)$")
        self.assertNoValue(proc.stdout)
        return proc

    def test_clean_text_is_echoed(self):
        text = "Pay {{ACME_TAX_ID}} by 2024-03-02. All checks passed (3 of 3).\n"
        proc = self.run_cli("filter", stdin=text)
        self.assertEqual((proc.returncode, proc.stdout), (0, text))

    def test_blocks_each_normalisation(self):
        self.blocked(f"tax id {TAX_ID}")                       # exact
        self.blocked(f"payee {NAME.upper()}")                   # case
        self.blocked(f"payee alice\n   example")                # whitespace
        self.blocked("account de89370400440532013000")         # separators dropped
        self.blocked("number 123-456-789-01")                   # digits-only, other grouping
        self.blocked("digits 123 abc 456 def 789 ghi 01")       # digits-only across other characters

    def test_blocks_a_detector_hit_that_is_not_stored(self):
        proc = self.blocked("write to bob@example.invalid")
        self.assertIn("email", proc.stdout)

    def test_placeholders_never_block(self):
        self.add("ACME_COMPANY", "org", "ACME")
        proc = self.run_cli("filter", stdin="{{ACME_COMPANY}} {{ACME_TAX_ID}}")
        self.assertEqual(proc.returncode, 0)

    def test_amounts_block_by_default(self):
        self.add("ACME_FEE", "money", "1.234,56 EUR")
        self.blocked("fee 1.234,56 EUR")                        # stored amount
        self.blocked("rent 987,65 EUR")                         # detector hit, never stored

    def test_visible_kinds_lets_amounts_through_and_nothing_else(self):
        self.add("ACME_FEE", "money", "1.234,56 EUR")
        config = self.write_config('visible_kinds = ["money"]\n')
        text = "fee 1.234,56 EUR, rent 987,65 EUR\n"
        proc = self.run_cli("filter", stdin=text, config=config)
        self.assertEqual((proc.returncode, proc.stdout), (0, text))
        proc = self.run_cli("filter", stdin=f"fee 1.234,56 EUR to {IBAN}", config=config)
        self.assertEqual(proc.returncode, 1)
        self.assertNoValue(proc.stdout)


class Store(Base):
    def test_list_never_reveals_a_value(self):
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)
        self.add("ACME_IBAN", "iban", IBAN)
        proc = self.run_cli("store", "list")
        self.assertEqual(proc.returncode, 0)
        self.assertIn("ACME_TAX_ID\ttax-id\t11 chars, digits", proc.stdout)
        self.assertIn("27 chars, letters+digits+spaces", proc.stdout)
        self.assertNoValue(proc.stdout)
        for fragment in ("1234", "DE89", "0130"):
            self.assertNotIn(fragment, proc.stdout)

    def test_a_value_cannot_be_given_in_argv(self):
        proc = self.run_cli("store", "add", "ACME_TAX_ID", "--kind", "tax-id", TAX_ID)
        self.assertNotEqual(proc.returncode, 0)
        self.assertFalse(os.path.exists(self.store))
        proc = self.run_cli("store", "add", "ACME_TAX_ID", "--kind", "tax-id", "--from-file", self.write("v.txt", TAX_ID))
        self.assertEqual(proc.returncode, 0)
        self.assertEqual(self.stored()["ACME_TAX_ID"]["value"], TAX_ID)

    def test_name_rule_rename_and_remove(self):
        for bad in ("acme_tax", "AB", "1ACME", "ACME-TAX"):
            self.assertNotEqual(self.run_cli("store", "add", bad, "--kind", "x", "--from-stdin", stdin="v").returncode, 0)
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)
        self.assertEqual(self.run_cli("store", "rename", "ACME_TAX_ID", "ACME_TIN").returncode, 0)
        self.assertEqual(list(self.stored()), ["ACME_TIN"])
        self.assertEqual(self.run_cli("store", "remove", "ACME_TIN").returncode, 0)
        self.assertEqual(self.stored(), {})

    def test_plain_backend_warns_on_stderr(self):
        self.assertIn("unencrypted", self.run_cli("store", "list").stderr)

    def test_disabled_config_refuses(self):
        path = self.write("off.toml", '[confidential]\nenabled = false\n')
        proc = self.run_cli("store", "list", config=path)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("not enabled", proc.stderr)

    def test_unknown_key_is_reported(self):
        proc = self.run_cli("config", config=self.write_config("colour = 1\n"))
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("colour", proc.stderr)

    @unittest.skipUnless(sys.platform == "darwin", "keychain backend needs macOS")
    def test_keychain_gets_the_value_on_stdin_never_in_argv(self):
        cfg = {"store": self.store, "store_backend": "keychain"}
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 1 if argv[1] == "find-generic-password" else 0, "", "")

        entries = {f"ACME_{i:03d}": {"value": TAX_ID * 20} for i in range(60)}  # large enough to need several items
        with unittest.mock.patch("subprocess.run", fake_run):
            confidential._write_blob(cfg, json.dumps({"entries": entries}).encode())
        argv, kwargs = calls[-1]
        self.assertEqual(argv, ["security", "-i"])
        self.assertGreater(kwargs["input"].count("add-generic-password"), 1)
        for call_argv, call_kwargs in calls:
            self.assertNotIn(TAX_ID, " ".join(call_argv) + call_kwargs.get("input", ""))

    @unittest.skipUnless(sys.platform == "win32", "dpapi backend needs Windows")
    def test_dpapi_round_trip(self):
        cfg = {"store": self.store, "store_backend": "dpapi", "enabled": True}
        confidential.save_entries(cfg, {"ACME_TAX_ID": {"value": TAX_ID}})
        with open(self.store, "rb") as f:
            self.assertNotIn(TAX_ID.encode(), f.read())
        self.assertEqual(confidential.load_entries(cfg)["ACME_TAX_ID"]["value"], TAX_ID)


class Render(Base):
    def setUp(self):
        super().setUp()
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)

    def test_render_fills_known_names_and_reports_missing(self):
        template = self.write("form.md", "Tax ID: {{ACME_TAX_ID}} again {{ACME_TAX_ID}}; bank: {{ACME_IBAN}}\n")
        proc = self.run_cli("render", template)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        target = os.path.join(self.out, "form.md")
        self.assertEqual(proc.stdout.strip(), f"wrote {target}; filled 2; missing: [ACME_IBAN]")
        self.assertNoValue(proc.stdout)
        with open(target, encoding="utf-8") as f:
            self.assertEqual(f.read(), f"Tax ID: {TAX_ID} again {TAX_ID}; bank: {{{{ACME_IBAN}}}}\n")

    def test_render_refuses_paths_outside_output_dir(self):
        template = self.write("form.md", "{{ACME_TAX_ID}}")
        outside = os.path.join(self.dir, "elsewhere.md")
        for target in (outside, os.path.join("..", "escaped.md"), self.out):
            proc = self.run_cli("render", template, target)
            self.assertEqual(proc.returncode, confidential.EXIT_USAGE, target)
            self.assertIn("outside output_dir", proc.stderr)
        self.assertFalse(os.path.exists(outside))
        self.assertFalse(os.path.exists(os.path.join(self.dir, "escaped.md")))

    @unittest.skipIf(sys.platform == "win32", "symlinks need privileges on Windows")
    def test_render_refuses_a_symlink_that_leaves_output_dir(self):
        os.makedirs(self.out)
        elsewhere = os.path.join(self.dir, "elsewhere")
        os.makedirs(elsewhere)
        os.symlink(elsewhere, os.path.join(self.out, "link"))
        proc = self.run_cli("render", self.write("form.md", "{{ACME_TAX_ID}}"), "link/x.md")
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertEqual(os.listdir(elsewhere), [])


class Exec(Base):
    def setUp(self):
        super().setUp()
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)

    def test_exec_gives_the_script_the_value_and_filters_its_output(self):
        script = self.write("leaky.py", "from confidential import value\nprint('id is', value('ACME_TAX_ID'))\n")
        proc = self.run_cli("exec", "--", sys.executable, script)
        self.assertEqual(proc.returncode, 1)
        self.assertRegex(proc.stdout, r"^BLOCKED: \d+ matches")
        self.assertNoValue(proc.stdout, proc.stderr)

    def test_exec_passes_a_derived_answer(self):
        script = self.write("check.py", "from confidential import value\nprint('valid:', len(value('ACME_TAX_ID')) == 11)\n")
        proc = self.run_cli("exec", "--", sys.executable, script)
        self.assertEqual((proc.returncode, proc.stdout.strip()), (0, "valid: True"))

    def test_exec_prints_utf8_whatever_the_console_encoding_is(self):
        script = self.write("arrow.py", "import sys\nsys.stdout.buffer.write('a \\u2192 b\\n'.encode('utf-8'))\n")
        env = dict(os.environ, HOME=self.home, GWK_CONFIDENTIAL_CONFIG=self.config, PYTHONIOENCODING="ascii")
        proc = subprocess.run([sys.executable, SCRIPT, "exec", "--", sys.executable, script], capture_output=True, env=env)
        self.assertEqual((proc.returncode, proc.stdout), (0, "a \u2192 b\n".encode("utf-8")))

    def test_exec_filters_errors_and_keeps_the_exit_code(self):
        script = self.write("boom.py", "from confidential import value\nvalue('ACME_MISSING')\n")
        proc = self.run_cli("exec", "--", sys.executable, script)
        self.assertEqual(proc.returncode, 1)
        self.assertIn("ACME_MISSING", proc.stdout)


class Config(Base):
    def layer(self, name, body):
        root = os.path.join(self.dir, name)
        os.makedirs(root)
        with open(os.path.join(root, "groundwork-layer.toml"), "w", encoding="utf-8") as f:
            f.write(body)
        return root

    def test_highest_ranked_layer_with_the_section_wins(self):
        base = self.layer("base", "[confidential]\nenabled = true\nmodel = \"from-base\"\n")
        mid = self.layer("mid", 'name = "mid"\n')
        top = self.layer("top", "[confidential]\nenabled = true\nmodel = \"from-top\"\n")
        os.makedirs(os.path.join(self.home, ".claude", "groundwork"))
        with open(os.path.join(self.home, ".claude", "groundwork", "ROOTS"), "w") as f:
            f.write("\n".join((base, mid, top)) + "\n")  # lowest rank first, as `just link` writes it
        env = dict(os.environ, HOME=self.home)
        env.pop("GWK_CONFIDENTIAL_CONFIG", None)
        proc = subprocess.run([sys.executable, SCRIPT, "config"], capture_output=True, text=True, env=env)
        self.assertIn("model: from-top", proc.stdout)
        self.assertIn(os.path.join(top, "groundwork-layer.toml"), proc.stdout)

    def test_a_config_with_a_byte_order_mark_is_read(self):
        path = os.path.join(self.dir, "bom.toml")
        with open(path, "w", encoding="utf-8-sig") as f:
            f.write("[confidential]\nenabled = true\nmodel = \"with-bom\"\n")
        env = dict(os.environ, HOME=self.home, GWK_CONFIDENTIAL_CONFIG=path)
        proc = subprocess.run([sys.executable, SCRIPT, "config"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("model: with-bom", proc.stdout)

    def test_no_section_means_disabled(self):
        env = dict(os.environ, HOME=self.home)
        env.pop("GWK_CONFIDENTIAL_CONFIG", None)
        proc = subprocess.run([sys.executable, SCRIPT, "store", "list"], capture_output=True, text=True, env=env)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("not enabled", proc.stderr)


class GuardHelpers(Base):
    def call(self, tool, tool_input, config=None, cwd=None):
        event = {"hook_event_name": "PreToolUse", "tool_name": tool, "tool_input": tool_input, "cwd": cwd or self.dir}
        env = dict(os.environ, HOME=self.home, GWK_CONFIDENTIAL_CONFIG=config or self.config)
        return subprocess.run([sys.executable, GUARD], input=json.dumps(event), capture_output=True, text=True, env=env)

    def denied(self, tool, tool_input, **kw):
        proc = self.call(tool, tool_input, **kw)
        self.assertEqual(proc.returncode, 2, (tool, tool_input, proc.stderr))
        self.assertIn("confidential guard", proc.stderr)

    def allowed(self, tool, tool_input, **kw):
        proc = self.call(tool, tool_input, **kw)
        self.assertEqual((proc.returncode, proc.stdout), (0, ""), (tool, tool_input, proc.stderr))


class Guard(GuardHelpers):
    def test_guards_windows_paths_of_a_store_on_another_host(self):
        # The store lives on a Windows machine reached over ssh; the guard runs on a non-Windows host.
        path = os.path.join(self.dir, "remote.toml")
        with open(path, "w", encoding="utf-8") as f:
            f.write("[confidential]\nenabled = true\nstore_backend = \"dpapi\"\n"
                    "store = 'Q:\\\\vault\\\\store.bin'\noutput_dir = 'Q:\\\\Shared Files\\\\filled'\n")
        self.denied("Bash", {"command": r"ssh winbox type Q:\vault\store.bin"}, config=path)
        self.denied("Bash", {"command": 'ssh winbox dir "q:/shared files/filled"'}, config=path)
        self.allowed("Bash", {"command": r"ssh winbox dir Q:\other"}, config=path)

    def test_denies_store_and_output_paths_for_every_tool(self):
        out_file = os.path.join(self.out, "form.md")
        self.denied("Read", {"file_path": self.store})
        self.denied("Read", {"file_path": out_file})
        self.denied("Edit", {"file_path": out_file, "old_string": "a", "new_string": "b"})
        self.denied("Write", {"file_path": out_file, "content": "x"})
        self.denied("NotebookEdit", {"notebook_path": os.path.join(self.out, "n.ipynb"), "new_source": "x"})
        self.denied("Grep", {"pattern": "x", "path": self.out})
        self.denied("Glob", {"pattern": os.path.join(self.out, "*.md")})
        self.denied("Bash", {"command": f"cat {self.store}"})
        self.denied("Bash", {"command": f"ls '{self.out}'"})

    def test_denies_other_spellings(self):
        self.denied("Read", {"file_path": self.store.upper()})
        self.denied("Read", {"file_path": self.store.replace("/", "\\")})
        self.denied("Bash", {"command": f"ssh alice@example.invalid cat {self.out}/form.md"})

    def test_denies_a_search_from_a_directory_above_them(self):
        self.denied("Grep", {"pattern": "x", "path": self.dir})
        self.denied("Grep", {"pattern": "x"}, cwd=self.dir)
        self.denied("Glob", {"pattern": os.path.join(self.dir, "**", "*.md")})
        self.allowed("Grep", {"pattern": "x", "path": os.path.join(self.dir, "home")})

    def test_allows_unrelated_calls(self):
        self.allowed("Read", {"file_path": os.path.join(self.dir, "notes.md")})
        self.allowed("Bash", {"command": "ls /tmp"})
        self.allowed("Read", {"file_path": self.out + "-other/x"})

    def test_allows_the_skills_own_commands_even_over_ssh(self):
        script = "~/.claude/skills/confidential/scripts/confidential.py"
        out_file = os.path.join(self.out, "form.md")
        self.allowed("Bash", {"command": f"python3 {script} render tpl.md {out_file}"})
        self.allowed("Bash", {"command": f"python3 {script} --config c.toml exec -- python3 check.py {self.out}"})
        self.allowed("Bash", {"command": f"ssh alice@example.invalid 'python3 {script} render tpl.md {out_file}'"})
        self.allowed("Bash", {"command": f"python3 {script} store list"})

    def test_own_command_exception_is_narrow(self):
        script = "~/.claude/skills/confidential/scripts/confidential.py"
        out_file = os.path.join(self.out, "form.md")
        self.denied("Bash", {"command": f"python3 {script} store add ACME_TAX_ID --kind x --from-file {self.out}/v"})
        self.denied("Bash", {"command": f"python3 {script} render tpl.md {self.store}"})
        self.denied("Bash", {"command": f"cat {out_file}; python3 {script} store list"})
        self.denied("Bash", {"command": f"python3 {script} store list && cat {out_file}"})
        self.denied("Bash", {"command": f"python3 other.py render tpl.md {out_file}"})

    def test_does_nothing_when_not_enabled(self):
        off = self.write("off.toml", "[confidential]\nenabled = false\n")
        self.allowed("Read", {"file_path": self.store}, config=off)

    def test_a_broken_config_is_a_visible_non_blocking_error(self):
        proc = self.call("Read", {"file_path": self.store}, config=self.write("bad.toml", "not toml ["))
        self.assertEqual(proc.returncode, 1)
        self.assertIn("not guarding", proc.stderr)


COMMON_WORDS = """rechnung betrag bitte bezahlen sie den der die das und an am von vom bis ist wir ihre sehr geehrte frau
herr mit freundlichen gruessen letter invoice amount please pay the of to for you your seite page im jahr
geboren dr alice example rose paris brauwick tolmer gaertner"""
SURNAMES = ["Brauwick", "Tolmer", "Gaertner"]  # invented surnames that a word list holds as ordinary nouns
INVOICE = "Rechnung vom Jahr {year}\nBitte bezahlen Sie den Betrag.\nMit freundlichen Gruessen"
FIELDS = {"category": "invoice", "date": "2024-03-02", "sender": "Stadtwerke Beispielstadt", "title": "Rechnung",
          "addressee": "Alice Example", "language": "de", "letterhead": True}
TOKEN_RX = re.compile(r"\[[a-z]+:(?:\d{4}:)?[a-z]+\]|\{\{[A-Z0-9_]+\}\}")
SYLLABLES = ["qu", "xo", "z\u00e4", "j\u00f6", "ky", "w\u00fc", "xi", "zo", "q\u00e4", "jy", "k\u00f6", "wa"]


class RedactBase(Base):
    """A work directory, a word list, own identities in the store and a stub model that transcribes and labels."""

    def setUp(self):
        super().setUp()
        self.work, self.agent = os.path.join(self.dir, "work"), os.path.join(self.dir, "agent")
        self.words = self.write("common.txt", "# invented list\n" + "\n".join(COMMON_WORDS.split()) + "\n")
        self.fields, self.images = {}, {}
        self.model.responder = self.respond
        self.config = self.write_config(self.redact_extra())
        self.add("OWN_A", "person-name", "Alice Example")
        self.add("OWN_B", "person-name", "Alicia Example")
        self.add("ACME_TAX_ID", "tax-id", TAX_ID)

    def redact_extra(self, **override):
        keys = {"work_dir": f'"{self.work}"', "wordlists": f'["{self.words}"]',
                "own_identities": '["OWN_A", "OWN_B"]', "label_only_words": '["zebrafish"]',
                "name_leads": '["herr", "frau", "dr", "qlord"]'} | override
        return "".join(f"{k} = {v}\n" for k, v in keys.items())

    def respond(self, request):
        content = request["messages"][-1]["content"]
        if isinstance(content, list):
            return self.images[base64.b64decode(content[1]["image_url"]["url"].split(",", 1)[1])]
        return json.dumps(FIELDS | self.fields.get(content, {}))

    def scan(self, name, *pages):
        return self.write(name, "\f".join(pages))

    def redact(self, *paths, config=None, out=None):
        return self.run_cli("redact", *paths, "--out", out or self.agent, config=config)

    def records(self):
        with open(os.path.join(self.agent, "records.jsonl"), encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def one(self, page, **fields):
        self.fields[page] = fields
        shutil.rmtree(os.path.join(self.work, "pages"), ignore_errors=True)  # each call is a fresh page
        proc = self.redact(self.scan("p.txt", page))
        self.assertIn(proc.returncode, (0, confidential.EXIT_MODEL), proc.stderr)
        (record,) = self.records()
        return record


class RedactRules(RedactBase):
    def test_a_page_is_redacted_by_default_deny_and_the_record_has_its_fields(self):
        page = f"{INVOICE.format(year=2024)}\nKonto {IBAN} bob@acme.invalid Tel 030 7654321 Herr Qxzvk"
        record = self.one(page)
        self.assertEqual(record["status"], "ok")
        text = record["text"]
        self.assertIn("Rechnung vom Jahr 2024\nBitte bezahlen Sie den Betrag.", text)  # listed words and a year stay
        for secret in (IBAN, IBAN.replace(" ", ""), "bob@acme", "7654321", "Qxzvk", "qxzvk"):
            self.assertNotIn(secret, text)
        self.assertRegex(text, r"\[iban:[a-z]{8}\]")
        self.assertRegex(text, r"\[email:[a-z]{8}\]")
        self.assertRegex(text, r"Herr \[word:[a-z]{8}\]$")  # a lead stays, the name after it goes
        self.assertEqual({k: record[k] for k in ("source", "page", "pages", "category", "date", "sender", "title",
                                                 "addressee", "language", "page_marker")},
                         {"source": "p.txt", "page": 1, "pages": 1, "category": "invoice", "date": "2024-03-02",
                          "sender": "Stadtwerke Beispielstadt", "title": "Rechnung", "addressee": "own",
                          "language": "de", "page_marker": None})
        self.assertEqual(record["flags"]["letterhead"], {"value": True, "by": "model"})
        self.assertEqual(record["flags"]["closing"], {"value": True, "by": "rule"})
        counts = record["counts"]
        self.assertEqual(counts["chars"], len(text))
        self.assertGreater(counts["words_kept"], 8)
        self.assertGreaterEqual(counts["words_replaced"], 2)
        self.assertEqual(sum(record["tokens"].values()), len(re.findall(r"\[[a-z]+:", text)))

    def test_the_command_prints_counts_and_statuses_only(self):
        proc = self.redact(self.scan("p.txt", INVOICE.format(year=2024) + f"\n{IBAN} Qxzvk"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertRegex(proc.stdout, r"^redacted 1 pages of 1 files: ok 1; records in ")
        self.assertNoValue(proc.stdout)
        self.assertNotIn("Qxzvk", proc.stdout)

    def test_nothing_is_added_to_the_store(self):
        with open(self.store, "rb") as f:
            before = f.read()
        self.assertEqual(self.redact(self.scan("p.txt", DOCUMENT)).returncode, 0)
        with open(self.store, "rb") as f:
            self.assertEqual(f.read(), before)

    def test_stored_values_become_their_names_and_words_of_a_stored_value_are_denied(self):
        record = self.one(f"Bitte bezahlen Sie {NAME}\nTax ID {TAX_ID}, Herr Example, Alice, und Paris")
        self.assertIn("{{OWN_A}}", record["text"])
        self.assertIn("{{ACME_TAX_ID}}", record["text"])
        self.assertNotIn("xample", record["text"])
        self.assertNotIn("lice", record["text"])  # "alice" and "example" are on the list but occur in a stored value
        self.assertIn("Paris", record["text"])

    def test_the_deny_list_beats_the_word_list(self):
        self.assertIn("Rose", self.one("Bitte Rose")["text"])
        deny = self.write("deny.txt", "rose\n")
        self.write_config(self.redact_extra(wordlist_deny=f'["{deny}"]'))
        self.assertNotIn("Rose", self.one("Bitte Rose")["text"])

    def test_a_stored_value_inside_a_listed_word_is_replaced(self):
        self.add("ACME_CODENAME", "other", "rechn")
        record = self.one("Bitte bezahlen Sie die Rechnung")
        self.assertNotIn("echn", record["text"])
        self.assertIn("{{ACME_CODENAME}}", record["text"])

    def test_the_token_id_is_keyed(self):
        record = self.one("Bitte Qxzvk")
        import hashlib
        plain = hashlib.sha256(b"word\0qxzvk").digest()
        n, unkeyed = int.from_bytes(plain[:8], "big"), ""
        for _ in range(confidential.ID_LEN):
            n, r = divmod(n, 26)
            unkeyed += chr(97 + r)
        self.assertNotIn("word:" + unkeyed, record["tokens"])

    def test_the_sender_and_title_lose_stored_values_numbers_and_the_addressees_words(self):
        record = self.one("Bitte Rechnung", sender="Alice Example Stadtwerke 4711", title=f"Rechnung {TAX_ID} Qxzvk",
                          addressee="Alice Example Qxzvk")
        self.assertRegex(record["sender"], r"^\{\{OWN_A\}\} \[word:[a-z]{8}\] \[num:[a-z]{8}\]$")  # beside a stored name
        self.assertRegex(record["title"], r"^\[word:[a-z]{8}\] \{\{ACME_TAX_ID\}\} \[word:[a-z]{8}\]$")  # Rechnung stands beside a stored value
        self.assertNotIn("Qxzvk", record["title"])
        self.assertNotIn("4711", record["sender"])

    def test_a_date_of_birth_in_the_models_date_keeps_only_its_year(self):
        record = self.one("Bitte geboren am 12.03.1995 Rechnung", date="1995-03-12")
        self.assertEqual(record["date"], "1995")
        self.assertRegex(record["text"], r"geboren am \[date:1995:[a-z]{8}\] Rechnung")
        self.assertEqual(self.one("Rechnung vom 2024-03-02", date="2024-03-02")["date"], "2024-03-02")
        self.assertEqual(self.one("Rechnung", date="1950-01-01")["date"], "unknown")

    def test_hostile_and_odd_model_fields_are_made_safe(self):
        record = self.one("Bitte Rechnung", category="Tax Notice!! 5", language="deutsch", letterhead="yes",
                          addressee=None, sender=["x"])
        self.assertEqual((record["category"], record["language"], record["addressee"]), ("tax notice 5", "unknown", "none"))
        self.assertEqual(record["flags"]["letterhead"]["value"], False)


class RedactYearsAndMarkers(RedactBase):
    def test_years_stay_inside_the_range_and_standing_alone(self):
        text = self.one("Im Jahr 2024 und 1989 und 2040 und 2024 5 und 2024-19")["text"]
        self.assertRegex(text, r"^Im Jahr 2024 und \[num:[a-z]{8}\] und \[num:[a-z]{8}\] und \[num:[a-z]{8}\] und "
                               r"\[num:[a-z]{8}\]$")
        self.write_config(self.redact_extra(year_range="[1980, 1999]"))
        self.assertIn("und 1989 und", self.one("Im Jahr 2024 und 1989 und")["text"])

    def test_a_date_becomes_a_token_that_carries_its_year(self):
        text = self.one("Am 2. M\u00e4rz 2024 und 02.03.2024 und 2024-03-02 und 3/4/24 und 1.1.1985 und 31.02.2024")["text"]
        dates = re.findall(r"\[date:(?:(\d{4}):)?([a-z]{8})\]", text)
        self.assertEqual([d[0] for d in dates[:3]], ["2024"] * 3)
        self.assertEqual(len({d[1] for d in dates[:3]}), 1)  # three spellings, one token
        self.assertEqual(dates[3][0], "")  # two-digit year: no year shown
        self.assertEqual(dates[4][0], "")  # 1985 is outside the default range
        self.assertNotIn("31.02", text)  # not a date, and its digits are tokens
        self.assertNotIn("1985", text)

    def test_a_date_of_birth_in_the_text_carries_only_its_year(self):
        text = self.one("Max geb. 12.03.2001 in Paris")["text"]
        self.assertRegex(text, r"\[date:2001:[a-z]{8}\]")
        self.assertNotIn("12.03", text)

    def test_page_markers_become_a_structured_field(self):
        for line, expected in (("Seite 2 von 3", {"number": 2, "of": 3}), ("Page 2 of 3", {"number": 2, "of": 3}),
                               ("2/3", {"number": 2, "of": 3}), ("Blatt 2", {"number": 2, "of": None}),
                               ("- Seite 3/4", {"number": 3, "of": 4})):
            for page in (f"Bitte bezahlen\n{line}", f"{line}\nBitte bezahlen"):
                record = self.one(page)
                self.assertEqual(record["page_marker"], expected, page)
                self.assertNotRegex(record["text"], r"\d", page)
                self.assertIn("[page]", record["text"])

    def test_a_marker_in_the_middle_of_a_page_or_out_of_order_is_just_text(self):
        record = self.one("Bitte\nbezahlen\nSie\nden\nBetrag Seite 2 von 3\nder\nRechnung\nvom\nJahr")
        self.assertIsNone(record["page_marker"])
        self.assertRegex(record["text"], r"Seite \[num:[a-z]{8}\] von \[num:[a-z]{8}\]")
        self.assertIsNone(self.one("Bitte Seite 4 von 3")["page_marker"])


class RedactStableTokens(RedactBase):
    def ids(self, record):
        return set(record["tokens"])

    def test_one_value_is_one_token_across_pages_and_files_and_spellings(self):
        a = self.scan("a.txt", "Bitte M\u00fcller 12 345 " + IBAN, "Seite 2\nBitte STRASSE Qxzvk")
        b = self.scan("b.txt", "Bitte MUELLER 12345 " + IBAN.replace(" ", "") + " Strasse")
        self.assertEqual(self.redact(a, b).returncode, 0)
        first, second, third = self.records()
        of = lambda record, kind: {k for k in record["tokens"] if k.startswith(kind + ":")}  # noqa: E731
        self.assertEqual(len(of(first, "num")), 1)
        self.assertEqual(of(first, "num"), of(third, "num"))  # "12 345" and "12345"
        self.assertEqual(len(of(first, "iban")), 1)
        self.assertEqual(of(first, "iban"), of(third, "iban"))  # spaced and unspaced
        self.assertLessEqual(of(first, "word"), of(third, "word"))  # M\u00fcller and MUELLER
        self.assertEqual(len(of(second, "word") & of(third, "word")), 2)  # STRASSE and Strasse, and Bitte beside them
        self.assertEqual(len(of(second, "word")), 3)  # and Qxzvk is another token

    def test_tokens_differ_between_work_directories_and_repeat_within_one(self):
        page = self.scan("a.txt", "Bitte Qxzvk 4711")
        self.redact(page)
        first = self.records()
        self.redact(page)
        self.assertEqual(self.records(), first)
        self.write_config(self.redact_extra(work_dir=f'"{os.path.join(self.dir, "other-work")}"'))
        self.redact(page)
        self.assertNotEqual(set(self.records()[0]["tokens"]), set(first[0]["tokens"]))

    def test_the_key_is_made_once_and_kept_in_the_work_directory(self):
        self.redact(self.scan("a.txt", "Bitte Qxzvk"))
        key_path = os.path.join(self.work, "key.bin")
        with open(key_path, "rb") as f:
            key = f.read()
        self.assertEqual(len(key), 32)
        self.redact(self.scan("a.txt", "Bitte Qxzvk"))
        with open(key_path, "rb") as f:
            self.assertEqual(f.read(), key)


class RedactClasses(RedactBase):
    def test_label_only_by_category_and_by_word(self):
        for kwargs, page in (({"category": "identity"}, "Bitte Qxzvk 4711\nSeite 1 von 2"),
                             ({}, "Bitte Zebrafish Qxzvk 4711\nSeite 1 von 2"),
                             ({}, "Bitte ZEBRAFISH, Qxzvk 4711\nSeite 1 von 2")):
            self.write_config(self.redact_extra() + 'label_only = ["identity"]\n')
            record = self.one(page, **kwargs)
            self.assertEqual(record["status"], "label-only", page)
            self.assertEqual(set(record), {"source", "page", "pages", "status", "category", "date", "page_marker", "tokens"})
            self.assertEqual(record["page_marker"], {"number": 1, "of": 2})
            self.assertTrue(all(re.fullmatch(r"(word|num):[a-z]{8}", t) for t in record["tokens"]))
            self.assertNotIn("Qxzvk", json.dumps(record))

    def test_each_addressee_class(self):
        cases = {"Alice Example": "own", "ALICE  EXAMPLE, Musterweg 1": "own", "Example, Alice": "own",
                 "Alicia Example": "own", "Bob Example": "family", "Carol Other": "other", "": "none"}
        for addressee, klass in cases.items():
            record = self.one("Bitte Qxzvk", addressee=addressee)
            self.assertEqual(record["addressee"], klass, addressee)
            self.assertEqual(record["status"], "other-addressee" if klass == "other" else "ok")

    def test_an_own_identity_stored_in_two_spellings(self):
        self.write_config(self.redact_extra(own_identities='["OWN_A"]'))
        self.assertEqual(self.one("Bitte", addressee="Alicia Example")["addressee"], "family")
        self.write_config(self.redact_extra(own_identities='["OWN_A", "OWN_B"]'))
        self.assertEqual(self.one("Bitte", addressee="Alicia Example")["addressee"], "own")

    def test_a_page_of_another_person_is_withheld_entirely(self):
        record = self.one("Bitte Qxzvk 4711 geboren am 12.03.2001", addressee="Carol Other", category="identity")
        self.assertEqual(record, {"source": "p.txt", "page": 1, "pages": 1, "status": "other-addressee",
                                  "addressee": "other"})

    def test_a_page_without_an_addressee_is_redacted_like_any_page(self):
        record = self.one("Bitte Qxzvk", addressee="")
        self.assertEqual((record["status"], record["addressee"]), ("ok", "none"))
        self.assertNotIn("Qxzvk", record["text"])


class RedactStops(RedactBase):
    def test_a_seed_phrase_page_is_not_sent_to_the_model_nor_kept(self):
        words = "abandon ability able about above absent absorb abstract absurd abuse access accident".split()
        proc = self.redact(self.scan("s.txt", "Bitte\n" + " ".join(words), "Bitte Rechnung"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        seed, normal = self.records()
        self.assertEqual(seed, {"source": "s.txt", "page": 1, "pages": 2, "status": "seed-phrase"})
        self.assertEqual(normal["status"], "ok")
        self.assertEqual(self.model.hits, 1)  # only the second page
        for root, _, names in os.walk(self.work):
            for n in names:
                with open(os.path.join(root, n), "rb") as f:
                    self.assertNotIn(b"abandon", f.read())

    def test_an_image_seed_phrase_is_transcribed_but_never_labelled_or_cached(self):
        words = "abandon ability able about above absent absorb abstract absurd abuse access accident".split()
        path = os.path.join(self.dir, "s.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG seed")
        self.images[b"\x89PNG seed"] = " ".join(words)
        self.assertEqual(self.redact(path).returncode, 0)
        self.assertEqual(self.records()[0]["status"], "seed-phrase")
        self.assertEqual(self.model.hits, 1)

    def test_an_unreachable_model_fails_every_page_and_derives_nothing(self):
        config = self.write_config(self.redact_extra(), endpoint="http://127.0.0.1:9/v1/chat/completions")
        proc = self.redact(self.scan("a.txt", "Bitte Qxzvk", "Bitte Qxzvk", "Bitte Qxzvk", "Bitte Qxzvk"), config=config)
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        records = self.records()
        self.assertEqual([r["status"] for r in records], ["failed"] * 4)
        self.assertTrue(all(set(r) == {"source", "page", "pages", "status", "reason"} for r in records))
        self.assertEqual([r["reason"] for r in records], ["fields-failed"] * 3 + ["skipped-after-failures"])
        self.assertNotIn("Qxzvk", proc.stdout + proc.stderr)

    def test_a_cut_off_reply_is_a_failure_and_the_run_stops_after_three(self):
        self.model.finish = "length"
        proc = self.redact(self.scan("a.txt", *["Bitte Qxzvk"] * 5))
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        self.assertEqual([r["status"] for r in self.records()], ["failed"] * 5)
        self.assertEqual(self.model.hits, 3)

    def test_a_reply_that_is_not_json_is_a_failure(self):
        self.model.responder = lambda request: "not json"
        self.assertEqual(self.one("Bitte")["status"], "failed")

    def test_a_blank_page_is_blank(self):
        proc = self.redact(self.scan("a.txt", "  \n ", "Bitte Rechnung"))
        self.assertEqual([r["status"] for r in self.records()], ["blank", "ok"])
        self.assertEqual(self.model.hits, 1)

    def test_the_filter_replaces_a_record_and_never_retries_with_less(self):
        record = self.one("Bitte Rechnung", category=f"invoice {TAX_ID}")
        self.assertEqual(record, {"source": "p.txt", "page": 1, "pages": 1, "status": "withheld-by-filter",
                                  "filter": {"count": 2, "kinds": ["digits", "tax-id"]}})
        self.assertEqual(self.model.hits, 1)

    def test_a_source_name_that_fails_the_filter_is_replaced(self):
        path = self.scan(f"{TAX_ID}.txt", "Bitte Rechnung")
        self.assertEqual(self.redact(path).returncode, 0)
        self.assertRegex(self.records()[0]["source"], r"^file-[0-9a-f]{6}$")


class RedactResume(RedactBase):
    def test_a_second_run_and_another_word_list_need_no_model(self):
        scan = self.scan("a.txt", "Bitte Rose Qxzvk", "Seite 2\nBitte Paris")
        self.assertEqual(self.redact(scan).returncode, 0)
        hits, first = self.model.hits, self.records()
        longer = self.write("longer.txt", "\n".join(COMMON_WORDS.split() + ["qxzvk"]))
        dead = self.write_config(self.redact_extra(wordlists=f'["{longer}"]'),
                                 endpoint="http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(self.redact(scan, config=dead).returncode, 0)
        self.assertEqual(self.model.hits, hits)
        again = self.records()
        self.assertIn("Qxzvk", again[0]["text"])
        self.assertNotIn("Qxzvk", first[0]["text"])
        self.assertEqual([r["status"] for r in again], ["ok", "ok"])

    def test_a_failed_page_resumes_with_its_cached_transcription(self):
        path = os.path.join(self.dir, "a.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG one")
        self.images[b"\x89PNG one"] = "Bitte Qxzvk"
        self.model.finish = "stop"
        good = self.model.responder
        self.model.responder = lambda r: "broken" if not isinstance(r["messages"][-1]["content"], list) else good(r)
        self.assertEqual(self.redact(path).returncode, confidential.EXIT_MODEL)
        transcriptions = sum(isinstance(r["messages"][-1]["content"], list) for r in self.model.requests)
        self.model.responder = good
        self.assertEqual(self.redact(path).returncode, 0)
        self.assertEqual(sum(isinstance(r["messages"][-1]["content"], list) for r in self.model.requests), transcriptions)
        self.assertEqual(self.records()[0]["status"], "ok")

    def test_a_scan_pdf_is_read_page_by_page_from_images(self):
        pages = self.write("pages.py", "import os, sys\nfor n in (1, 2):\n"
                                       "    open(os.path.join(sys.argv[1], f'p{n}.jpg'), 'wb').write(b'jpg%d' % n)\n")
        self.images.update({b"jpg1": "Bitte Rechnung", b"jpg2": "Seite 2 von 2\nBitte Qxzvk"})
        config = self.write_config(self.redact_extra() + f'text_command = ["{sys.executable}", "-c", ""]\n'
                                   f'image_command = ["{sys.executable}", "{pages}", "{{out}}"]\n')
        self.assertEqual(self.redact(self.write("scan.pdf", "%PDF"), config=config).returncode, 0)
        one, two = self.records()
        self.assertEqual((one["page"], one["pages"], two["page"], two["page_marker"]), (1, 2, 2, {"number": 2, "of": 2}))

    def test_a_folder_is_read_in_name_order_and_unlisted_files_are_skipped(self):
        folder = os.path.join(self.dir, "pile")
        os.makedirs(folder)
        for name in ("b.txt", "a.txt", "notes.docx", ".hidden.txt"):
            with open(os.path.join(folder, name), "w", encoding="utf-8") as f:
                f.write("Bitte Rechnung")
        self.assertEqual(self.redact(folder).returncode, 0)
        self.assertEqual([r["source"] for r in self.records()], ["a.txt", "b.txt"])


class RedactRefusals(RedactBase):
    def refused(self, *args, config=None, out=None, contains=""):
        proc = self.redact(*args, config=config, out=out)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE, proc.stdout + proc.stderr)
        self.assertIn(contains, proc.stderr)
        self.assertEqual(self.model.hits, 0)
        self.assertFalse(os.path.exists(os.path.join(self.agent, "records.jsonl")))

    def test_no_word_list_means_no_redaction_and_never_shows_words(self):
        config = self.write_config(self.redact_extra(wordlists="[]"))
        self.refused(self.scan("a.txt", "Bitte"), config=config, contains="wordlists")

    def test_an_empty_or_missing_word_list_is_refused(self):
        empty = self.write("empty.txt", "# nothing\n\n")
        self.refused(self.scan("a.txt", "Bitte"), config=self.write_config(self.redact_extra(wordlists=f'["{empty}"]')),
                     contains="empty")
        self.refused(self.scan("a.txt", "Bitte"), config=self.write_config(self.redact_extra(
            wordlists=f'["{self.dir}/missing.txt"]')), contains="word list")

    def test_own_identities_must_be_named_and_stored(self):
        self.refused(self.scan("a.txt", "Bitte"), config=self.write_config(self.redact_extra(own_identities="[]")),
                     contains="own_identities")
        self.refused(self.scan("a.txt", "Bitte"), config=self.write_config(self.redact_extra(
            own_identities='["NOT_STORED"]')), contains="NOT_STORED")

    def test_out_inside_the_stores_folder_output_dir_or_work_dir_is_refused(self):
        scan = self.scan("a.txt", "Bitte")
        for out in (os.path.join(self.dir, "vault", "x"), os.path.join(self.dir, "vault"), self.out,
                    os.path.join(self.out, "sub"), self.work, os.path.join(self.work, "sub")):
            self.refused(scan, out=out, contains="--out overlaps")

    def test_a_work_dir_inside_out_is_refused(self):
        config = self.write_config(self.redact_extra(work_dir=f'"{os.path.join(self.agent, "work")}"'))
        self.refused(self.scan("a.txt", "Bitte"), config=config, contains="--out overlaps")

    def test_a_missing_work_dir_key_or_scan_is_refused(self):
        self.refused(self.scan("a.txt", "Bitte"), config=self.write_config(self.redact_extra(work_dir='""')),
                     contains="work_dir")
        self.refused(os.path.join(self.dir, "none.txt"), config=self.write_config(self.redact_extra()),
                     contains="no such file")


class PageGen:
    """Generated pages with invented values of every kind, and what must not survive of them."""

    def setUp(self):
        super().setUp()
        self.cfg = confidential.load_config(self.config)
        self.entries = {"OWN_A": {"value": "Alice Example", "kind": "person-name"},
                        "ACME_TAX_ID": {"value": TAX_ID, "kind": "tax-id"},
                        "ACME_PHONE": {"value": "+49 30 7654321", "kind": "phone"},
                        "ACME_STREET": {"value": "Qu\u00e4xo Allee 7", "kind": "address"}}
        self.allowed = {confidential.fold(w) for w in COMMON_WORDS.split()}
        self.safe_grams = {w[i:i + 4] for w in list(self.allowed) + ["date", "word", "num", "mix", "sym", "page", "iban",
                                                                     "email", "money", "phone", "digits"]
                           for i in range(len(w) - 3)}
        self.red = confidential.Redactor(self.cfg, self.entries, b"k" * 32, self.allowed, set())

    def secret_word(self, rng):
        word = "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 4)))
        return word.capitalize() if rng.random() < 0.5 else word

    def number(self, rng):
        while True:
            n = "".join(rng.choice("0123456789") for _ in range(rng.randint(1, 20)))
            if not (len(n) == 4 and 1990 <= int(n) <= 2039):
                return n

    def piece(self, rng):
        """(text, the pieces that must not appear in the output)."""
        kind = rng.randrange(14)
        if kind == 12:  # a listed surname after a lead
            name = rng.choice(SURNAMES)
            return f"{rng.choice(['Herr', 'Frau', 'Dr.', 'Qlord'])} {name}", [("exact", name)]
        if kind == 13:  # a listed surname beside a capitalised word that is replaced
            name, other = rng.choice(SURNAMES), self.secret_word(rng).capitalize()
            first, second = rng.choice([(name, other), (other, name)])
            return f"{first}{rng.choice([' ', '-', ', ', '. '])}{second}", [("exact", name), other]
        if kind == 0:
            w = self.secret_word(rng)
            return w, [w]
        if kind == 1:
            a, b = self.secret_word(rng), self.secret_word(rng)
            return f"{a}{rng.choice([' ', chr(10), '-', '-' + chr(10)])}{b}", [a, b]
        if kind == 2:
            n = self.number(rng)
            return rng.choice([n, " ".join(n[i:i + 3] for i in range(0, len(n), 3)), n[:2] + "." + n[2:]]), [n]
        if kind == 3:
            iban = rng.choice([IBAN, IBAN.replace(" ", ""), "GB82 WEST 1234 5698 7654 32", "GB82WEST12345698765432"])
            return iban, [iban.replace(" ", "")]
        if kind == 4:
            w = self.secret_word(rng)
            return f"{w}@example.invalid", [w, "example.invalid"]
        if kind == 5:
            d, m, y = rng.randint(1, 28), rng.randint(1, 12), rng.randint(1900, 2090)
            return rng.choice([f"{d:02d}.{m:02d}.{y}", f"{y}-{m:02d}-{d:02d}", f"{d}/{m}/{y}"]), []
        if kind == 6:
            a, b, n = self.secret_word(rng), self.secret_word(rng), self.number(rng)
            return f"{a}{n}-{b}!{n[:2]}#", [a, b, n]
        if kind == 7:
            return rng.choice(["Alice Example", "ALICE  EXAMPLE", "Alice\nExample", "Alice-\nExample", "alice, example",
                               "Herr Example", "Alice"]), ["alice", "example"]
        if kind == 8:
            return rng.choice([TAX_ID, "+49 30 7654321", "030-7654321", "Qu\u00e4xo Allee 7", "Quaexo\nAllee 7"]), \
                [TAX_ID, "7654321", "quaexo", "quäxo"]
        if kind == 9:
            return rng.choice(["#!?%$", "<<>>", "_____", "a_b", "x\u00a7y", "\u20ac"]), []
        if kind == 10:
            amount = f"{rng.randint(1, 99999)},{rng.randint(10, 99)}"
            return rng.choice([f"EUR {amount}", f"{amount} \u20ac", f"${amount}"]), [amount]
        return rng.choice(["Rechnung", "Bitte bezahlen Sie den Betrag", "Seite", "Mit freundlichen Gruessen", "2024"]), []

    def page(self, rng):
        text, secrets_ = "", []
        for _ in range(rng.randint(3, 25)):
            piece, must_not = self.piece(rng)
            text += piece + rng.choice([" ", " ", "\n", ", ", ". "])
            secrets_ += must_not
        return text, secrets_

    def assert_hidden(self, out, secrets_):
        visible = TOKEN_RX.sub(" ", out)
        folded = confidential.fold(visible)
        shown = {confidential.fold(w) for w in confidential._letters(visible)}
        for s in secrets_:
            if isinstance(s, tuple):
                self.assertNotIn(confidential.fold(s[1]), shown, f"{s[1]!r} in {out!r}")
                continue
            s = confidential.fold(s)
            for g in {s[i:i + 4] for i in range(len(s) - 3)} - self.safe_grams:
                self.assertNotIn(g, folded, f"{g!r} of {s!r} in {out!r}")
        for word in confidential._letters(visible):
            self.assertIn(confidential.fold(word), self.allowed, out)
            self.assertNotIn(confidential.fold(word), {"alice", "example"}, out)  # on the list, but stored
        for digits in re.findall(r"\d+", visible):
            self.assertTrue(len(digits) == 4 and 1990 <= int(digits) <= 2039, f"{digits} in {out!r}")
        self.assertEqual(confidential.check_text(out, self.entries, self.cfg["_detectors"]), (0, []), out)
        for value in ("Alice Example", TAX_ID, "Qu\u00e4xo Allee 7"):
            self.assertNotIn(value.casefold(), visible.casefold())


class RedactProperty(PageGen, RedactBase):
    def check(self, red, rng, rounds=300):
        for _ in range(rounds):
            text, secrets_ = self.page(rng)
            self.assert_hidden(red.page(text)["text"], secrets_)

    def test_no_value_and_no_piece_of_an_unlisted_word_reaches_a_record(self):
        self.check(self.red, random.Random(20260101))

    def test_the_property_fails_when_the_deny_step_is_removed(self):
        for patched in ("keep_word", "not_denied"):
            with unittest.mock.patch.object(confidential.Redactor, patched, lambda self, word: True):
                with self.assertRaises(AssertionError, msg=patched):
                    self.check(confidential.Redactor(self.cfg, self.entries, b"k" * 32, self.allowed, set()),
                               random.Random(20260101), rounds=60)

    def test_the_property_fails_when_a_name_rule_is_removed(self):
        for patched in ("_after_leads", "_capitalised_runs"):
            with unittest.mock.patch.object(confidential.Redactor, patched, lambda self, *args: None):
                with self.assertRaises(AssertionError, msg=patched):
                    self.check(confidential.Redactor(self.cfg, self.entries, b"k" * 32, self.allowed, set()),
                               random.Random(20260101), rounds=120)

    def test_line_breaks_are_kept(self):
        out = self.red.page("Bitte\n\nRechnung 4711\n  Qxzvk\n")["text"]
        self.assertEqual([len(l) > 0 for l in out.split("\n")], [True, False, True, True, False])
        self.assertTrue(out.startswith("Bitte\n\nRechnung [num:") and out.endswith("]\n"))


class RedactEndToEnd(PageGen, RedactBase):
    def test_every_record_of_a_whole_run_is_clean(self):
        rng = random.Random(7)
        pages = [self.page(rng) for _ in range(12)]
        self.assertEqual(self.redact(self.scan("big.txt", *(p[0] for p in pages))).returncode, 0)
        records = self.records()
        self.assertEqual(len(records), 12)
        self.cfg = confidential.load_config(self.config)
        self.entries = {n: {"value": e["value"], "kind": e["kind"]} for n, e in self.stored().items()}
        for record, (_, secrets_) in zip(records, pages):
            self.assertEqual(record["status"], "ok")
            self.assert_hidden(record["text"], [s for s in secrets_ if s not in ("alice", "example")])


class RedactNameRules(RedactBase):
    def text(self, page, **fields):
        return self.one(page, **fields)["text"]

    def test_a_lead_replaces_the_capitalised_words_after_it_even_when_listed(self):
        text = self.text("Frau Brauwick und Herr Dr. Tolmer Gaertner Betrag Rechnung")
        word = r"\[word:[a-z]{8}\]"
        self.assertRegex(text, rf"^Frau {word} und Herr Dr\. {word} {word} {word} {word}$")  # Betrag, Rechnung: a run beside the name

    def test_up_to_three_words_follow_a_lead_and_the_fourth_is_judged_by_the_list(self):
        text = self.text("Herr Brauwick Tolmer Gaertner und\nHerr Brauwick-Tolmer Gaertner Brauwick, Gaertner")
        first, second = text.split("\n")
        self.assertRegex(first, r"^Herr (\[word:[a-z]{8}\] ){3}und$")
        self.assertNotIn("Brauwick", text)

    def test_a_lead_does_not_reach_across_a_line_or_a_lower_case_word(self):
        self.assertEqual(self.text("Herr\nBrauwick"), "Herr\nBrauwick")
        self.assertEqual(self.text("Herr und Brauwick"), "Herr und Brauwick")
        self.assertEqual(self.text("Herr brauwick"), "Herr brauwick")

    def test_further_leads_between_are_skipped(self):
        text = self.text("Frau Dr. Herr Brauwick")
        self.assertRegex(text, r"^Frau Dr\. Herr \[word:[a-z]{8}\]$")

    def test_a_lead_may_be_a_form_label_with_a_colon(self):
        word = r"\[word:[a-z]{8}\]"
        self.assertRegex(self.text("Herr: Brauwick Tolmer"), rf"^Herr: {word} {word}$")
        self.assertRegex(self.text("Frau:Gaertner"), rf"^Frau:{word}$")

    def test_a_colon_between_ordinary_capitalised_words_does_not_join_a_run(self):
        self.assertTrue(self.text("Betrag: Qxzvk").startswith("Betrag: [word:"))
        self.assertTrue(self.text("Betrag:Qxzvk").startswith("Betrag:[word:"))

    def test_a_lead_that_is_not_listed_is_not_kept(self):
        self.assertRegex(self.text("Qlord Brauwick"), r"^\[word:[a-z]{8}\] \[word:[a-z]{8}\]$")

    def test_a_capitalised_run_is_kept_or_replaced_as_a_whole(self):
        for joiner in (" ", "-", ", ", ". "):
            text = self.text(f"Betrag{joiner}Qxzvk")
            self.assertNotIn("Betrag", text, joiner)
            self.assertEqual(len(re.findall(r"\[word:", text)), 2, joiner)
        self.assertEqual(self.text("Betrag Rechnung"), "Betrag Rechnung")

    def test_an_initial_counts_as_a_member_of_a_run(self):
        self.assertNotIn("Betrag", self.text("Betrag J. Brauwick"))
        self.assertNotIn("Betrag", self.text("Betrag X"))

    def test_a_stored_name_counts_as_a_replaced_member_of_a_run(self):
        text = self.text("Betrag Alice Example Rechnung")
        self.assertRegex(text, r"^\[word:[a-z]{8}\] \{\{OWN_A\}\} \[word:[a-z]{8}\]$")

    def test_a_run_ends_at_a_line_a_lower_case_word_or_another_gap(self):
        self.assertEqual(self.text("Betrag\nQxzvk"), "Betrag\n" + re.search(r"\[word:[a-z]{8}\]", self.text("Betrag\nQxzvk")).group())
        self.assertTrue(self.text("Betrag und Qxzvk").startswith("Betrag und [word:"))
        self.assertTrue(self.text("Betrag; Qxzvk").startswith("Betrag; [word:"))

    def test_the_rules_apply_to_the_sender_and_title_with_the_fields_own_keep_function(self):
        record = self.one("Bitte Rechnung", sender="Herr Tolmer", title="Rechnung Qxzvk Betrag",
                          addressee="Alice Example Zork")
        self.assertRegex(record["sender"], r"^Herr \[word:[a-z]{8}\]$")
        self.assertEqual(record["title"], "Rechnung Qxzvk Betrag")  # a field keeps what it does not deny
        record = self.one("Bitte Rechnung", sender="Stadtwerke Zork", title="Rechnung", addressee="Alice Example Zork")
        self.assertRegex(record["sender"], r"^\[word:[a-z]{8}\] \[word:[a-z]{8}\]$")  # Zork is the addressee's

    def test_a_lower_case_name_that_is_a_listed_word_standing_alone_is_not_covered(self):
        self.assertEqual(self.text("bitte tolmer"), "bitte tolmer")  # the documented limit


class RedactMonthAndYear(RedactBase):
    def test_a_month_and_a_year_become_a_date_token_that_carries_the_year(self):
        text = self.text_of("Bitte 03/2024 und 03.2024 und 3-2024 und 12.2024")
        dates = re.findall(r"\[date:2024:([a-z]{8})\]", text)
        self.assertEqual(len(dates), 4)
        self.assertEqual(len(set(dates[:3])), 1)  # three spellings, one token
        self.assertNotEqual(dates[3], dates[0])

    def text_of(self, page):
        return self.one(page)["text"]

    def test_it_stays_a_number_outside_the_range_with_another_first_number_or_inside_a_longer_number(self):
        for page in ("13/2024", "00.2024", "03/1985", "03/2040", "12 03/2024", "03/2024 5", "31.02.2024"):
            text = self.text_of("Bitte " + page)
            self.assertNotRegex(text, r"\d{2}[/.]\d{4}", page)
        self.assertRegex(self.text_of("Bitte 13/2024"), r"^Bitte \[num:[a-z]{8}\]$")

    def test_a_full_date_is_still_a_full_date(self):
        text = self.text_of("Bitte 03.04.2024")
        self.assertEqual(len(re.findall(r"\[date:2024:", text)), 1)


class RedactLabelCategories(RedactBase):
    def setUp(self):
        super().setUp()
        self.write_config(self.redact_extra() + 'label_only = ["medical", "Health", "personal-letter"]\n')

    def test_a_category_is_label_only_when_the_entry_is_a_run_of_its_parts(self):
        for category, expected in (("medical", True), ("medical-report", True), ("health-insurance", True),
                                   ("Health Insurance", True), ("my_health_plan", True), ("personal-letter", True),
                                   ("personal-letter-2", True), ("letter", False), ("personal", False),
                                   ("letter-personal", False), ("personal-or-letter", False),
                                   ("medically", False), ("healthy-food", False), ("invoice", False)):
            record = self.one("Bitte Rechnung", category=category)
            self.assertEqual(record["status"] == "label-only", expected, category)

    def test_the_fields_prompt_names_the_label_only_categories(self):
        self.one("Bitte Rechnung")
        system = self.model.requests[-1]["messages"][0]["content"]
        self.assertIn("use exactly that word as the category: medical, Health, personal-letter", system)

    def test_the_prompt_stays_plain_without_label_only_entries(self):
        self.write_config(self.redact_extra())
        self.one("Bitte Rechnung")
        self.assertNotIn("use exactly that word", self.model.requests[-1]["messages"][0]["content"])


class RedactProgress(RedactBase):
    def test_one_line_per_source_file_on_stderr_and_state_after_each(self):
        proc = self.redact(self.scan("a.txt", "Bitte erste", "Bitte zweite"), self.scan("b.txt", "  "))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(proc.stderr.replace("warning: store_backend=plain keeps values unencrypted; use it for tests only\n", "").splitlines(),
                         ["a.txt: 2 pages; ok 2", "b.txt: 1 pages; blank 1"])

    def test_a_run_that_is_cut_off_leaves_a_usable_state_and_a_second_run_completes_it(self):
        folder = os.path.join(self.dir, "pile")
        os.makedirs(folder)
        self.write("pile/a.txt", "Bitte erste")
        os.symlink(os.path.join(self.dir, "z-missing.txt"), os.path.join(folder, "z.txt"))
        proc = self.redact(folder)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertEqual([r["source"] for r in self.records()], ["a.txt"])
        with open(os.path.join(self.agent, "index.json"), encoding="utf-8") as f:
            self.assertFalse(json.load(f)["complete"])
        os.remove(os.path.join(folder, "z.txt"))
        self.write("pile/z.txt", "Bitte letzte")
        hits = self.model.hits
        self.assertEqual(self.redact(folder).returncode, 0)
        self.assertEqual(self.model.hits, hits + 1)  # a.txt came from the cache
        self.assertEqual([r["source"] for r in self.records()], ["a.txt", "z.txt"])
        with open(os.path.join(self.agent, "index.json"), encoding="utf-8") as f:
            self.assertTrue(json.load(f)["complete"])


class RedactFamilyFromPersonsOnly(RedactBase):
    def setUp(self):
        super().setUp()
        self.add("OWN_CO", "company", "Acme UG")
        self.write_config(self.redact_extra(own_identities='["OWN_A", "OWN_CO"]'))

    def test_a_company_gives_own_on_a_full_match_and_never_family(self):
        self.assertEqual(self.one("Bitte", addressee="Acme UG")["addressee"], "own")
        self.assertEqual(self.one("Bitte", addressee="Acme UG, Musterweg 1")["addressee"], "own")
        record = self.one("Bitte", addressee="Other UG (haftungsbeschraenkt)")
        self.assertEqual((record["status"], record["addressee"]), ("other-addressee", "other"))
        self.assertEqual(self.one("Bitte", addressee="Acme Other")["status"], "other-addressee")

    def test_a_person_still_gives_family(self):
        self.assertEqual(self.one("Bitte", addressee="Bob Example")["addressee"], "family")


class Assemble(RedactBase):
    BUILD = "import json, sys\nspec = json.load(open(sys.argv[1]))\nopen(sys.argv[2], 'w').write(json.dumps(spec))\n"

    def setUp(self):
        super().setUp()
        self.builder = self.write("build.py", self.BUILD)
        self.write_config(self.redact_extra() + f'pdf_command = ["{sys.executable}", "{self.builder}", "{{spec}}", "{{out}}"]\n')
        self.fields["Bitte other"] = {"addressee": "Carol Other"}
        self.paths = [self.scan("a.txt", "Bitte erste", "Bitte zweite"), self.scan("b.txt", "Bitte other", "Bitte dritte")]
        self.assertEqual(self.redact(*self.paths).returncode, 0)
        self.target = os.path.join(self.out, "sorted")

    def plan(self, documents=None, dropped=None, **extra):
        documents = documents if documents is not None else [
            {"pages": [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}], "folder": "Taxes/2024",
             "name": "Rechnung {{OWN_A}}"},
            {"pages": [{"source": "b.txt", "page": 2}], "folder": "", "name": "Brief.pdf"}]
        path = os.path.join(self.agent, "plan.json")
        with open(path, "w", encoding="utf-8") as f:
            json.dump({"documents": documents, "dropped": dropped or [], **extra}, f)
        return path

    def assemble(self, plan=None, out=None):
        return self.run_cli("assemble", plan or self.plan(), "--out", out or self.target)

    def refused(self, plan, contains):
        proc = self.assemble(plan)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE, proc.stdout + proc.stderr)
        self.assertIn("plan refused", proc.stderr)
        self.assertIn(contains, proc.stderr)
        self.assertFalse(os.path.exists(self.target))
        self.assertFalse(os.path.exists(os.path.join(self.work, "set-aside")))

    def test_a_good_plan_builds_the_documents_and_sets_the_other_page_aside(self):
        proc = self.assemble()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertEqual(proc.stdout.splitlines(), [
            "document 1: ok (2 pages)", "document 2: ok (1 pages)", "set-aside file 1: ok (1 pages)",
            "documents 2, set-aside files 1 (1 pages, 0 by the plan), dropped pages 0, failed 0"])
        self.assertNoValue(proc.stdout)
        built = os.path.join(self.target, "Taxes", "2024", "Rechnung Alice Example.pdf")  # the name is filled locally
        with open(built, encoding="utf-8") as f:
            self.assertEqual([p["page"] for p in json.load(f)["pages"]], [1, 2])
        self.assertTrue(os.path.isfile(os.path.join(self.target, "Brief.pdf")))
        aside = os.path.join(self.work, "set-aside", "b.txt.pdf")
        with open(aside, encoding="utf-8") as f:
            self.assertEqual([p["page"] for p in json.load(f)["pages"]], [1])

    def test_a_page_may_be_dropped_with_a_reason_and_reused_on_request(self):
        plan = self.plan([{"pages": [{"source": "a.txt", "page": 1}], "name": "x"},
                          {"pages": [{"source": "a.txt", "page": 1, "reuse": True}, {"source": "b.txt", "page": 2}],
                           "name": "y"}], dropped=[{"source": "a.txt", "page": 2, "reason": "duplicate"}])
        proc = self.assemble(plan)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertIn("dropped pages 1", proc.stdout)

    def test_refuses_a_page_that_does_not_exist(self):
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 3}], "name": "x"}]), "does not exist")
        self.refused(self.plan([{"pages": [{"source": "zz.txt", "page": 1}], "name": "x"}]), "does not exist")

    def test_refuses_a_page_used_twice_without_reuse(self):
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 1}], "name": "x"}]),
                     "twice")

    def test_refuses_a_page_that_is_neither_placed_nor_dropped(self):
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 1}], "name": "x"}]), "neither placed, dropped nor set aside")

    def test_refuses_a_dropped_page_without_a_reason_or_also_placed(self):
        both = [{"pages": [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}, {"source": "b.txt", "page": 2}],
                 "name": "x"}]
        self.refused(self.plan(both, dropped=[{"source": "a.txt", "page": 1, "reason": "r"}]), "both placed and dropped")
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 1}, {"source": "b.txt", "page": 2}], "name": "x"}],
                               dropped=[{"source": "a.txt", "page": 2, "reason": " "}]), "dropped without a `reason`")

    def test_refuses_to_place_or_drop_a_set_aside_page(self):
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2},
                                           {"source": "b.txt", "page": 1}], "name": "x"}]), "held back by its status")
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2},
                                           {"source": "b.txt", "page": 2}], "name": "x"}],
                               dropped=[{"source": "b.txt", "page": 1, "reason": "r"}]), "cannot be dropped")

    def test_refuses_a_path_that_leaves_the_output_directory(self):
        ok = [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}, {"source": "b.txt", "page": 2}]
        for folder in ("../escape", "a/../../escape", "/etc", "C:\\x", "\\\\host\\share", "./x"):
            self.refused(self.plan([{"pages": ok, "folder": folder, "name": "x"}]), "leaves the output directory")
        for name in ("a/b", "..\\b", "..", " . "):
            self.refused(self.plan([{"pages": ok, "name": name}]), "not a plain file name")

    def test_a_filled_value_cannot_add_a_separator(self):
        self.add("ACME_SLASH", "other", "../../etc/x")
        ok = [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}, {"source": "b.txt", "page": 2}]
        proc = self.assemble(self.plan([{"pages": ok, "folder": "{{ACME_SLASH}}", "name": "{{ACME_SLASH}}"}]))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual(sorted(os.listdir(self.target)), [".. .. etc x", "manifest.json"])

    def test_refuses_an_unknown_placeholder_a_clash_and_a_wrong_shape(self):
        ok = [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}, {"source": "b.txt", "page": 2}]
        self.refused(self.plan([{"pages": ok, "name": "{{NOT_STORED}}"}]), "unknown placeholder")
        self.refused(self.plan([{"pages": ok[:2], "name": "x"}, {"pages": ok[2:], "name": "x.pdf"}]),
                     "used twice or already exists")
        self.refused(self.plan([]), "needs a list")
        self.refused(self.plan([{"pages": [{"source": "a.txt", "page": "1"}], "name": "x"}]), "integer `page`")
        self.refused(self.plan([{"pages": ok}]), "needs `pages`, `name`")

    def test_out_may_lie_anywhere_but_in_the_store_work_dir_or_the_redact_out(self):
        elsewhere = os.path.join(self.dir, "archive", "sorted")
        proc = self.assemble(out=elsewhere)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertTrue(os.path.isfile(os.path.join(elsewhere, "Brief.pdf")))

    def test_refuses_an_out_in_the_stores_folder(self):
        self.refused_out(os.path.join(self.dir, "vault", "docs"))

    def test_refuses_an_out_in_the_work_directory(self):
        self.refused_out(os.path.join(self.work, "docs"))

    def test_refuses_an_out_in_the_redact_out(self):
        self.refused_out(os.path.join(self.agent, "docs"))
        self.refused_out(self.agent)

    def refused_out(self, out):
        proc = self.assemble(out=out)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE, proc.stdout)
        self.assertIn("--out overlaps", proc.stderr)
        self.assertFalse(os.path.exists(os.path.join(out, "Brief.pdf")))

    def test_refuses_an_existing_destination(self):
        self.assertEqual(self.assemble().returncode, 0)
        proc = self.assemble()
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("already exists", proc.stderr)

    def test_the_manifest_lists_each_document_with_size_and_hash_and_no_name_filled(self):
        self.assertEqual(self.assemble().returncode, 0)
        with open(os.path.join(self.target, "manifest.json"), encoding="utf-8") as f:
            manifest = json.load(f)
        first, second = manifest["documents"]
        self.assertEqual((first["path"], first["pages"], first["status"]), ("Taxes/2024/Rechnung {{OWN_A}}", 2, "ok"))
        built = os.path.join(self.target, "Taxes", "2024", "Rechnung Alice Example.pdf")
        self.assertEqual(first["size"], os.path.getsize(built))
        self.assertEqual(first["sha256_base32"], confidential._b32_sha256(built))
        import hashlib
        with open(built, "rb") as f:
            digest = hashlib.sha256(f.read()).digest()
        self.assertEqual(base64.b32decode(first["sha256_base32"].upper() + "===="), digest)
        self.assertEqual((second["path"], second["pages"]), ("Brief.pdf", 1))
        self.assertEqual(manifest["set_aside"]["files"], 1)
        self.assertEqual(manifest["set_aside"]["pages"], 1)
        self.assertEqual(confidential.leak_check(confidential.load_config(self.config), self.stored(), manifest), (0, []))
        self.assertNoValue(json.dumps(manifest))

    def test_a_failed_document_is_listed_as_failed_without_size_and_hash(self):
        fail = self.write("fail.py", "import sys\nsys.exit(1)\n")
        self.write_config(self.redact_extra() + f'pdf_command = ["{sys.executable}", "{fail}", "{{spec}}", "{{out}}"]\n')
        self.assertEqual(self.assemble().returncode, confidential.EXIT_MODEL)
        with open(os.path.join(self.target, "manifest.json"), encoding="utf-8") as f:
            documents = json.load(f)["documents"]
        self.assertEqual([(d["status"], sorted(d)) for d in documents], [("failed", ["pages", "path", "status"])] * 2)

    def test_a_manifest_entry_that_fails_the_filter_is_replaced(self):
        ok = [{"source": "a.txt", "page": 1}, {"source": "a.txt", "page": 2}, {"source": "b.txt", "page": 2}]
        self.assertEqual(self.assemble(self.plan([{"pages": ok, "name": f"{TAX_ID}"}])).returncode, 0)
        with open(os.path.join(self.target, "manifest.json"), encoding="utf-8") as f:
            (entry,) = json.load(f)["documents"]
        self.assertEqual(entry["status"], "withheld-by-filter")
        self.assertEqual(entry["path"], "(withheld)")
        self.assertNotIn(TAX_ID, json.dumps(entry))

    def test_refuses_after_a_cut_off_redact_run(self):
        folder = os.path.join(self.dir, "pile")
        os.makedirs(folder)
        self.write("pile/a.txt", "Bitte erste")
        os.symlink(os.path.join(self.dir, "missing.txt"), os.path.join(folder, "z.txt"))  # a file that cannot be read
        self.assertEqual(self.redact(folder).returncode, confidential.EXIT_USAGE)
        proc = self.assemble()
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("cut off", proc.stderr)

    def test_refuses_when_a_source_changed_or_redact_never_ran_or_a_page_failed(self):
        with open(self.paths[0], "a", encoding="utf-8") as f:
            f.write("x")
        self.refused(self.plan(), "changed or vanished")
        os.remove(os.path.join(self.work, "index.json"))
        proc = self.assemble()
        self.assertIn("run redact first", proc.stderr)

    def test_refuses_while_a_page_failed(self):
        self.model.responder = lambda request: "broken"
        self.assertEqual(self.redact(self.scan("c.txt", "Bitte neu")).returncode, confidential.EXIT_MODEL)
        plan = self.plan([{"pages": [{"source": "c.txt", "page": 1}], "name": "x"}])
        self.refused(plan, "page 1 of c.txt, which failed in redact")

    def test_a_failing_pdf_command_gives_a_failed_verdict_and_exit_4(self):
        fail = self.write("fail.py", "import sys\nsys.exit(1)\n")
        self.write_config(self.redact_extra() + f'pdf_command = ["{sys.executable}", "{fail}", "{{spec}}", "{{out}}"]\n')
        proc = self.assemble()
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        self.assertIn("document 1: failed (2 pages)", proc.stdout)
        self.assertIn("failed 3", proc.stdout)

    def test_assemble_needs_a_pdf_command(self):
        self.write_config(self.redact_extra())
        proc = self.assemble()
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("pdf_command", proc.stderr)


class GuardWorkDir(GuardHelpers):
    def setUp(self):
        super().setUp()
        self.work = os.path.join(self.dir, "work")
        self.config = self.write_config(f'work_dir = "{self.work}"\n')

    def test_denies_the_work_directory_for_every_tool_and_every_command(self):
        raw = os.path.join(self.work, "pages", "abc", "1.json")
        self.denied("Read", {"file_path": raw})
        self.denied("Grep", {"pattern": "x", "path": self.work})
        self.denied("Glob", {"pattern": os.path.join(self.work, "**", "*.json")})
        self.denied("Bash", {"command": f"cat {raw}"})
        self.denied("Bash", {"command": f"ls {self.work}"})
        script = "~/.claude/skills/confidential/scripts/confidential.py"
        self.denied("Bash", {"command": f"python3 {script} assemble plan.json --out {self.work}/x"})
        self.denied("Bash", {"command": f"python3 {script} redact {self.work}/pile --out agent"})

    def test_the_two_new_commands_are_allowed_when_they_name_only_output_dir_or_nothing_guarded(self):
        script = "~/.claude/skills/confidential/scripts/confidential.py"
        agent = os.path.join(self.dir, "agent")
        self.allowed("Bash", {"command": f"python3 {script} redact ~/Scans --out {agent}"})
        self.allowed("Bash", {"command": f"python3 {script} assemble {agent}/plan.json --out {self.out}/sorted"})
        self.allowed("Read", {"file_path": os.path.join(agent, "records.jsonl")})
        self.denied("Bash", {"command": f"python3 other.py assemble plan.json --out {self.out}/sorted"})
        self.denied("Bash", {"command": f"cat {self.out}/sorted/x.pdf"})

    def test_a_config_without_work_dir_guards_as_before(self):
        self.config = self.write_config()
        self.allowed("Read", {"file_path": os.path.join(self.work, "x")})
        self.denied("Read", {"file_path": self.store})



class FailedPageReasons(RedactBase):
    def failing(self, **extra):
        self.write_config(self.redact_extra(**extra))

    def reason_of(self, proc):
        (record,) = [r for r in self.records() if r["status"] == "failed"]
        self.assertEqual(set(record), {"source", "page", "pages", "status", "reason"})
        with open(os.path.join(self.work, "index.json"), encoding="utf-8") as f:
            info = json.load(f)["sources"]["p.txt"]
        self.assertEqual(info["reasons"], [record["reason"]])
        self.assertIn(f"page 1 {record['reason']}", proc.stderr)
        self.assertIn(f"failed by reason: {record['reason']} 1", proc.stderr)
        self.assertNotIn("Qxzvk", proc.stdout + proc.stderr)
        return record["reason"]

    def run_one(self, config=None):
        self.fields = {}
        proc = self.redact(self.scan("p.txt", "Bitte Qxzvk"), config=config)
        self.assertEqual(proc.returncode, confidential.EXIT_MODEL)
        return proc

    def test_each_reason_class_is_named_on_stderr_and_kept_in_the_index(self):
        config = self.write_config(self.redact_extra(), endpoint="http://127.0.0.1:9/v1/chat/completions")
        self.assertEqual(self.reason_of(self.run_one(config)), "fields-failed")
        self.write_config(self.redact_extra())
        self.model.finish = "length"
        shutil.rmtree(self.work)
        self.assertEqual(self.reason_of(self.run_one()), "fields-cut-off")
        self.model.finish = "stop"
        self.model.responder = lambda request: "not json {"
        shutil.rmtree(self.work)
        self.assertEqual(self.reason_of(self.run_one()), "fields-unparsable")

    def test_a_timeout_is_its_own_class(self):
        import time
        self.write_config(self.redact_extra(timeout_s=1))
        self.model.responder = lambda request: time.sleep(2) or "{}"
        self.assertEqual(self.reason_of(self.run_one()), "fields-timeout")

    def test_a_failed_transcription_is_told_apart_from_failed_fields(self):
        path = os.path.join(self.dir, "s.png")
        with open(path, "wb") as f:
            f.write(b"\x89PNG one")
        self.images[b"\x89PNG one"] = "Bitte Qxzvk"
        self.model.finish = "length"
        proc = self.redact(path)
        (record,) = self.records()
        self.assertEqual((record["status"], record["reason"]), ("failed", "transcription-cut-off"))
        self.assertIn("page 1 transcription-cut-off", proc.stderr)

    def test_a_source_that_cannot_be_opened_names_its_class(self):
        broken = self.write("fail.py", "import sys\nsys.exit(1)\n")
        self.write_config(self.redact_extra(text_command=f'["{sys.executable}", "{broken}", "{{in}}"]'))
        path = self.write("x.pdf", "%PDF")
        proc = self.redact(path)
        (record,) = self.records()
        self.assertEqual((record["pages"], record["reason"]), (None, "source-failed"))
        self.assertIn("x.pdf: ? pages; failed 1 (source-failed)", proc.stderr)

    def test_pages_skipped_after_repeated_failures_say_so(self):
        self.model.responder = lambda request: "not json"
        proc = self.redact(self.scan("a.txt", *["Bitte Qxzvk"] * 5))
        self.assertEqual([r["reason"] for r in self.records()], ["fields-unparsable"] * 3 + ["skipped-after-failures"] * 2)
        self.assertIn("failed by reason: fields-unparsable 3, skipped-after-failures 2", proc.stderr)


class AssembleSetAside(RedactBase):
    BUILD = "import json, sys\nspec = json.load(open(sys.argv[1]))\nopen(sys.argv[2], 'w').write(json.dumps(spec))\n"

    def setUp(self):
        super().setUp()
        self.builder = self.write("build.py", self.BUILD)
        self.write_config(self.redact_extra() + f'pdf_command = ["{sys.executable}", "{self.builder}", "{{spec}}", "{{out}}"]\n')
        self.fields["Bitte other"] = {"addressee": "Carol Other"}
        self.paths = [self.scan("a.txt", "Bitte erste", "Bitte zweite", "Bitte dritte"),
                      self.scan("b.txt", "Bitte other", "Bitte vierte")]
        self.assertEqual(self.redact(*self.paths).returncode, 0)
        self.target = os.path.join(self.out, "sorted")

    def plan(self, documents, dropped=(), set_aside=None):
        path = os.path.join(self.agent, "plan.json")
        body = {"documents": documents, "dropped": list(dropped)}
        if set_aside is not None:
            body["set_aside"] = set_aside
        with open(path, "w", encoding="utf-8") as f:
            json.dump(body, f)
        return path

    def doc(self, *pages):
        return [{"pages": [{"source": s, "page": n} for s, n in pages], "name": "x"}]

    def assemble(self, plan):
        return self.run_cli("assemble", plan, "--out", self.target)

    def refused(self, plan, *contains):
        proc = self.assemble(plan)
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE, proc.stdout + proc.stderr)
        self.assertIn("plan refused", proc.stderr)
        for text in contains:
            self.assertIn(text, proc.stderr)
        self.assertFalse(os.path.exists(self.target))

    def aside(self, source, page, reason="cannot judge"):
        return {"source": source, "page": page, "reason": reason}

    def manifest(self):
        with open(os.path.join(self.target, "manifest.json"), encoding="utf-8") as f:
            return json.load(f)

    def test_a_page_set_aside_by_the_plan_goes_with_the_held_back_page_of_its_source(self):
        plan = self.plan(self.doc(("a.txt", 1), ("b.txt", 2)), [self.aside("a.txt", 3, "x")][:0],
                         set_aside=[self.aside("a.txt", 2, "page of credentials"), self.aside("a.txt", 3)])
        proc = self.assemble(plan)
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("set-aside files 2 (3 pages, 2 by the plan)", proc.stdout)
        with open(os.path.join(self.work, "set-aside", "a.txt.pdf"), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["pages"], [{"path": self.paths[0], "page": 2}, {"path": self.paths[0], "page": 3}])
        manifest = self.manifest()
        self.assertEqual(manifest["set_aside"]["by_plan"], 2)
        self.assertEqual(manifest["set_aside"]["items"][0], {
            "source": "a.txt", "page": 2, "file": "set-aside/a.txt.pdf", "position": 1, "by": "plan",
            "reason": "page of credentials"})
        self.assertEqual(manifest["dropped"], 0)

    def test_held_back_and_planned_pages_share_one_file_in_source_order(self):
        plan = self.plan(self.doc(("a.txt", 1), ("a.txt", 2), ("a.txt", 3)), set_aside=[self.aside("b.txt", 2)])
        self.assertEqual(self.assemble(plan).returncode, 0)
        items = self.manifest()["set_aside"]["items"]
        self.assertEqual([(i["page"], i["position"], i["by"], i["reason"]) for i in items],
                         [(1, 1, "status", "held back: other-addressee"), (2, 2, "plan", "cannot judge")])
        self.assertEqual({i["file"] for i in items}, {"set-aside/b.txt.pdf"})

    def test_a_reason_that_trips_the_filter_is_not_written(self):
        plan = self.plan(self.doc(("a.txt", 1), ("a.txt", 2), ("b.txt", 2)), set_aside=[self.aside("a.txt", 3, f"id {TAX_ID}")])
        self.assertEqual(self.assemble(plan).returncode, 0)
        with open(os.path.join(self.target, "manifest.json"), encoding="utf-8") as f:
            raw = f.read()
        self.assertNotIn(TAX_ID, raw)
        self.assertIn("(withheld by filter)", raw)

    def test_a_page_is_exactly_one_of_placed_dropped_set_aside_or_held_back(self):
        everything = [("a.txt", 1), ("a.txt", 2), ("a.txt", 3), ("b.txt", 2)]
        self.refused(self.plan(self.doc(*everything), set_aside=[self.aside("a.txt", 1)]),
                     "page 1 of a.txt", "also sets aside")
        self.refused(self.plan(self.doc(*everything[1:]), [{"source": "a.txt", "page": 1, "reason": "r"}],
                               set_aside=[self.aside("a.txt", 1)]), "page 1 of a.txt is both dropped and set aside")
        self.refused(self.plan(self.doc(*everything[1:]), set_aside=[self.aside("a.txt", 1), self.aside("a.txt", 1)]),
                     "page 1 of a.txt is set aside twice")
        self.refused(self.plan(self.doc(*everything), set_aside=[self.aside("b.txt", 1)]),
                     "page 1 of b.txt is already held back by its status (other-addressee)")
        self.refused(self.plan(self.doc(*everything[1:]), set_aside=[self.aside("a.txt", 1, " ")]),
                     "page 1 of a.txt is set aside without a `reason`")
        self.refused(self.plan(self.doc(*everything[1:]), set_aside=[self.aside("a.txt", 9)]), "does not exist")
        self.refused(self.plan(self.doc(*everything[1:]), set_aside="a.txt"), "lists")
        self.refused(self.plan(self.doc(*everything[1:])), "page 1 of a.txt is neither placed, dropped nor set aside")

    def fail_one_page(self):
        self.model.responder = lambda request: "not json" if request["messages"][-1]["content"] == "Bitte neu" else self.respond(request)
        self.paths.append(self.scan("c.txt", "Bitte neu", "Bitte letzte"))
        self.assertEqual(self.redact(*self.paths).returncode, confidential.EXIT_MODEL)

    def test_a_failed_page_blocks_assemble_unless_the_plan_sets_it_aside(self):
        self.fail_one_page()
        rest = [("a.txt", 1), ("a.txt", 2), ("a.txt", 3), ("b.txt", 2), ("c.txt", 2)]
        self.refused(self.plan(self.doc(*rest)), "page 1 of c.txt failed in redact (fields-unparsable)",
                     "set_aside")
        self.refused(self.plan(self.doc(*rest, ("c.txt", 1))), "document 1 uses page 1 of c.txt, which failed in redact")
        proc = self.assemble(self.plan(self.doc(*rest), [{"source": "c.txt", "page": 1, "reason": "r"}]))
        self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
        self.assertIn("page 1 of c.txt failed in redact (fields-unparsable) and cannot be dropped", proc.stderr)
        self.assertFalse(os.path.exists(self.target))
        proc = self.assemble(self.plan(self.doc(*rest), set_aside=[self.aside("c.txt", 1, "unreadable")]))
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn({"source": "c.txt", "page": 1, "file": "set-aside/c.txt.pdf", "position": 1, "by": "plan",
                       "reason": "unreadable"}, self.manifest()["set_aside"]["items"])

    def test_a_source_that_failed_as_a_whole_cannot_be_set_aside(self):
        broken = self.write("fail.py", "import sys\nsys.exit(1)\n")
        self.write_config(self.redact_extra() + f'pdf_command = ["{sys.executable}", "{self.builder}", "{{spec}}", "{{out}}"]\n'
                          f'text_command = ["{sys.executable}", "{broken}", "{{in}}"]\n')
        self.assertEqual(self.redact(self.write("x.pdf", "%PDF")).returncode, confidential.EXIT_MODEL)
        self.refused(self.plan(self.doc(("x.pdf", 1))), "the source x.pdf failed in redact (source-failed)")

    def test_an_index_from_before_the_reasons_still_refuses_a_failed_page_by_name(self):
        self.fail_one_page()
        index = os.path.join(self.work, "index.json")
        with open(index, encoding="utf-8") as f:
            data = json.load(f)
        for info in data["sources"].values():
            info.pop("reasons", None)
        with open(index, "w", encoding="utf-8") as f:
            json.dump(data, f)
        self.refused(self.plan(self.doc(("a.txt", 1), ("a.txt", 2), ("a.txt", 3), ("b.txt", 2), ("c.txt", 2))),
                     "page 1 of c.txt failed in redact (no reason recorded)")


MNEMONIC = "marlo tivek bonaz quelm drisk fenno gavit hulop jerin kovat lumbo nerit".split()
SEED_LIST = MNEMONIC + "ostav pelik rusen sabek tolva ulmin vexor wimak about above all also after again any art answer almost able act add age air".split()
ENGLISH = ("Above all, the answer about the notice is also clear. We almost added the age of the account after "
           "the payment, and any art of the matter is again about the air in the office. It is able to act, "
           "so please add all of it to the file before the end of the month.")
GERMAN = ("Sehr geehrte Frau Beispiel, wir bestaetigen den Eingang Ihrer Zahlung. Der Betrag wurde am Montag "
          "gebucht und die Rechnung ist damit ausgeglichen. Bitte beachten Sie, dass die Art der Buchung im "
          "naechsten Monat noch einmal angezeigt wird, auch wenn alle Posten bereits erledigt sind.")


class SeedWordList(unittest.TestCase):
    WORDS = {w for w in SEED_LIST}

    def check(self, text):
        return confidential._mnemonic_run(text, self.WORDS)

    def test_layouts_that_the_line_rule_does_not_know(self):
        two = "\n".join(f"{i}. {MNEMONIC[i - 1]} {i + 1}. {MNEMONIC[i]}" for i in range(1, 12, 2))
        table = "| No | Word |\n" + "\n".join(f"| {i} | {w.capitalize()} |" for i, w in enumerate(MNEMONIC, 1))
        framed = "Your recovery list\n\n" + ", ".join(w.upper() for w in MNEMONIC) + "\n\nKeep this page safe. Page 1/1"
        for text in (two, table, framed, "\n".join(f"{i}) {w}" for i, w in enumerate(MNEMONIC[:6], 1)) + "\nand\n" + " ".join(MNEMONIC[6:])):
            self.assertFalse(confidential._layout_seed(text), text)
            self.assertTrue(self.check(text), text)
            self.assertTrue(confidential.seed_phrase_suspected(text, self.WORDS))

    def test_a_word_split_by_a_cell_border_still_counts(self):
        words = list(MNEMONIC)
        words[3:5] = ["que", "lm", "dri", "sk"]
        self.assertTrue(self.check(" | ".join(words)))

    def test_one_single_misread_word_is_tolerated(self):
        for at in (1, 5, 10):
            self.assertTrue(self.check(" ".join(MNEMONIC[:at] + ["xxqz"] + MNEMONIC[at + 1:])), at)

    def test_two_in_a_row_or_a_second_interruption_or_eleven_words_do_not_count(self):
        self.assertFalse(self.check(" ".join(MNEMONIC[:5] + ["xxqz", "yyqz"] + MNEMONIC[7:])))
        two = [("xxqz" if i in (2, 8) else w) for i, w in enumerate(MNEMONIC)]
        self.assertFalse(self.check(" ".join(two)))
        self.assertFalse(self.check(" ".join(MNEMONIC[:11])))
        self.assertFalse(self.check(" ".join(MNEMONIC[:6]) + "\n\n" + "xxqz yyqz " + " ".join(MNEMONIC[6:11])))

    def test_ordinary_english_and_german_prose_is_not_a_phrase(self):
        for text in (ENGLISH, GERMAN, ENGLISH + "\n" + GERMAN):
            self.assertFalse(self.check(text))
            self.assertFalse(confidential.seed_phrase_suspected(text, self.WORDS))

    def labelled(self, label, count=12, head="Recovery sheet", foot="Never share"):
        lines = [f"{label} {i}: {w}" for i, w in enumerate(MNEMONIC[:count], 1)]
        return "\n".join([head] + lines + [foot])

    def test_a_label_before_every_word_does_not_break_the_run(self):
        for label in ("Word #", "Wort", "Recovery word", "WORT NR."):
            text = self.labelled(label)
            self.assertFalse(confidential._layout_seed(text), label)
            self.assertTrue(self.check(text), label)

    def test_two_labelled_words_per_line_and_a_misread_at_the_end(self):
        pairs = [f"Word {i}: {MNEMONIC[i - 1]}   Word {i + 1}: {MNEMONIC[i]}" for i in range(1, 12, 2)]
        self.assertTrue(self.check("Recovery sheet\n" + "\n".join(pairs) + "\nNever share"))

    def test_a_labelled_list_with_a_misread_word_is_a_known_miss(self):
        # the misread word cuts the chain of labels; `set_aside_words` is the net for this layout
        self.assertFalse(self.check(self.labelled("Word").replace("kovat", "xxqz")))

    def test_a_label_form_that_is_frequent_but_not_a_chain_is_no_label(self):
        scattered = " ".join(f"{a} the {b} the {c} xxqz" for a, b, c in zip(MNEMONIC[0:3], MNEMONIC[3:6], MNEMONIC[6:9]))
        text = scattered + (" all the art is clear." * 12) + " " + " ".join(MNEMONIC[:4]) + " the " + " ".join(MNEMONIC[4:8])
        self.assertFalse(self.check(text))

    def test_a_label_does_not_pay_for_a_short_list_or_for_misreads_beyond_the_rule(self):
        self.assertFalse(self.check(self.labelled("Word", count=11)))
        two = self.labelled("Word").replace("tivek", "xxqz").replace("hulop", "yyqz")  # a known miss, see the README
        self.assertFalse(self.check(two))

    def test_prose_with_a_much_repeated_ordinary_word_is_not_a_phrase(self):
        english = ("The notice says the bank will pay the amount after the account is checked. The bank may add the "
                   "fee, but the answer about the fee is clear: the bank cannot act before the date, and the "
                   "letter above is also the proof that the age of the account is not in doubt. The end.")
        german = ("Die Bank prueft die Zahlung. Die Antwort auf die Frage ist, dass die Bank die Gebuehr nicht vor "
                  "dem Datum bucht, auch wenn die Art der Zahlung about die Konten geaendert wird. Die Bank "
                  "schreibt die Kundin an, sobald die Buchung all die Posten umfasst, die almost fertig sind.")
        for text in (english, german):
            self.assertGreaterEqual(max(text.lower().split().count(w) for w in ("the", "die")), confidential.MNEMONIC_LABEL)
            self.assertFalse(self.check(text))

    def test_without_a_list_only_the_line_rule_applies(self):
        text = "\n".join(f"{i}. {MNEMONIC[i - 1]} {i + 1}. {MNEMONIC[i]}" for i in range(1, 12, 2))
        self.assertFalse(confidential.seed_phrase_suspected(text))
        self.assertFalse(confidential.seed_phrase_suspected(text, set()))
        self.assertTrue(confidential.seed_phrase_suspected(" ".join(["abcdef"] * 12)))


class SeedPageRules(RedactBase):
    def setUp(self):
        super().setUp()
        self.seed_list = self.write("seed.txt", "\n".join(SEED_LIST) + "\n")
        self.odd = "Recovery list\n" + "\n".join(f"{i}. {MNEMONIC[i - 1]} {i + 1}. {MNEMONIC[i]}" for i in range(1, 12, 2))

    def configure(self, **extra):
        self.write_config(self.redact_extra(**extra))

    def cached(self):
        out = []
        for root, _, names in os.walk(os.path.join(self.work, "pages")):
            for n in names:
                if n != "meta.json":
                    with open(os.path.join(root, n), encoding="utf-8") as f:
                        out.append(json.load(f))
        return out

    def assertNoPhraseOnDisk(self):
        for top in (self.work, self.agent):
            for root, _, names in os.walk(top):
                for n in names:
                    with open(os.path.join(root, n), "rb") as f:
                        data = f.read()
                    for word in MNEMONIC:
                        self.assertNotIn(word.encode(), data, os.path.join(root, n))

    def test_a_page_in_an_odd_layout_is_a_seed_phrase_with_the_list_and_not_without(self):
        self.configure()
        self.assertEqual(self.one(self.odd)["status"], "ok")  # the layout rule alone misses it
        self.configure(seed_wordlists=f'["{self.seed_list}"]')
        hits = self.model.hits
        self.assertEqual(self.one(self.odd)["status"], "seed-phrase")
        self.assertEqual(self.model.hits, hits)  # judged on the text: no model call for the fields
        self.assertEqual(self.cached(), [{"seed": True}])
        self.assertNoPhraseOnDisk()

    def test_a_cache_from_before_is_judged_again_without_the_model(self):
        self.configure()
        self.assertEqual(self.one(self.odd)["status"], "ok")
        self.assertIn("text", self.cached()[0])
        self.configure(seed_wordlists=f'["{self.seed_list}"]')
        hits = self.model.hits
        proc = self.redact(os.path.join(self.dir, "p.txt"))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        self.assertEqual([r["status"] for r in self.records()], ["seed-phrase"])
        self.assertEqual((self.model.hits, self.cached()), (hits, [{"seed": True}]))
        self.assertNoPhraseOnDisk()

    def test_a_set_aside_word_in_the_text_sets_the_page_aside_without_the_model(self):
        self.configure(set_aside_words='["recovery phrase", "Wiederherstellungsphrase"]')
        hits = self.model.hits
        self.assertEqual(self.one("Ihre WIEDERHERSTELLUNGSPHRASE:\nBitte notieren")["status"], "seed-phrase")
        self.assertEqual(self.one("Your Recovery-Phrase\nBitte")["status"], "seed-phrase")
        self.assertEqual(self.model.hits, hits)
        self.assertEqual(self.cached(), [{"seed": True}])

    def test_a_set_aside_word_in_the_models_title_or_category_drops_the_text_again(self):
        self.configure(set_aside_words='["recovery phrase"]')
        for field in ("title", "category"):
            record = self.one("Bitte Rechnung zwei", **{field: "Recovery phrase list"})
            self.assertEqual(record["status"], "seed-phrase", field)
            self.assertEqual(self.cached(), [{"seed": True}], field)

    def test_a_page_without_the_words_is_not_touched(self):
        self.configure(set_aside_words='["recovery phrase"]', seed_wordlists=f'["{self.seed_list}"]')
        self.assertEqual(self.one(ENGLISH)["status"], "ok")
        self.assertEqual(self.one(GERMAN)["status"], "ok")

    def test_an_unreadable_or_empty_seed_list_stops_the_run_before_any_page(self):
        for content in (None, "# nothing\n"):
            if content is None:
                listed = os.path.join(self.dir, "missing.txt")
            else:
                listed = self.write("empty.txt", content)
            self.configure(seed_wordlists=f'["{listed}"]')
            hits = self.model.hits
            proc = self.redact(self.scan("p.txt", "Bitte"))
            self.assertEqual(proc.returncode, confidential.EXIT_USAGE, proc.stderr)
            self.assertEqual(self.model.hits, hits)

    def test_ingest_uses_the_list_too(self):
        self.configure(seed_wordlists=f'["{self.seed_list}"]')
        proc = self.run_cli("ingest", self.write("odd.txt", self.odd))
        self.assertEqual(proc.returncode, confidential.EXIT_SEED)
        self.assertFalse(os.path.exists(self.store + ".x"))

    def test_the_new_keys_must_be_lists_of_strings(self):
        for key in ("seed_wordlists", "set_aside_words"):
            self.configure(**{key: '"x"'})
            proc = self.run_cli("config")
            self.assertEqual(proc.returncode, confidential.EXIT_USAGE)
            self.assertIn(f"{key} must be a list of strings", proc.stderr)


if __name__ == "__main__":
    unittest.main()
