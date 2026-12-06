#!/usr/bin/env python3
"""Mechanical first scan of a quarantined folder: a third-party skill, repository or page.

Standard library only, Python 3.11 or newer, one file, no network. It walks the folder without
following a symbolic link, skips `.git`, reads every file as bytes under a size cap and reports,
per class, `path:line` and a short excerpt in which control and invisible characters are shown
escaped. Nothing it scans is imported, executed or opened by another program.

A finding is a finding to explain, not a verdict. A clean run is not a review either: the closing
line says what was read in full (nothing) and what was executed (nothing). See
`standards/philosophy/external-text-is-data.md`.

Exit status: 0 nothing found, 1 at least one finding, 2 usage error.

Every pattern is in `RULES` below, one row per class: id, what it means in one sentence, and the
pattern (a regular expression applied to each line, in which a space matches any run of white
space) or `fn:<name>`, a function further down that gets the whole file.
"""

from __future__ import annotations

import argparse
import collections
import json
import os
import re
import stat
import sys
import unicodedata

# --------------------------------------------------------------------------------- the table
# (id, what it means, pattern or "fn:name"). The patterns are English: text in another language
# passes them, and the report says so on its closing lines.

RULES: list[tuple[str, str, str]] = [
    # characters
    ("invisible-char", "A zero-width, bidirectional-control or other invisible character in a file or file name.", "fn:invisible_char"),
    ("tag-char", "An invisible Unicode tag character (U+E0000 to U+E007F) or a supplementary variation selector.", "fn:tag_char"),
    ("homoglyph", "A word in a name, description, heading or file name that mixes Latin letters with look-alike letters of another script.", "fn:homoglyph"),
    # text that does not render, or is pushed out of view
    ("html-comment", "A Markdown HTML comment longer than the threshold: it does not render but an agent reads it.", "fn:html_comment"),
    ("link-comment", "A Markdown link-reference comment, which does not render either.", r"^\s*\[(?://|comment)\]:\s*(?:#|<>)"),
    ("encoded-blob", "A long run of base64 or hex characters, or a base64 data URI.", "fn:encoded_blob"),
    ("long-line", "A line longer than the threshold (minified or hidden content).", "fn:long_line"),
    ("blank-run", "A long run of blank lines, which pushes what follows out of view.", "fn:blank_run"),
    ("padding", "Text that follows a very long run of spaces or tabs on the same line.", "fn:padding"),
    ("nul-byte", "A NUL byte in a file with a text extension.", "fn:nul_byte"),
    # files
    ("symlink", "A symbolic link (never followed here).", "fn:symlink"),
    ("compiled", "A compiled Python file (.pyc, .pyo) whose source file is not beside it.", "fn:compiled"),
    ("binary-file", "An executable or an archive, or a document file with the execute bit set.", "fn:binary_file"),
    # the network
    ("outbound-host", "A host named in a URL, listed once with a count.", "fn:outbound_host"),
    ("catcher-host", "A webhook-catcher, request-bin or tunnel host.", r"webhook\.site|requestbin|requestcatcher|pipedream\.net|hookbin|beeceptor|webhook\.cool|ngrok|trycloudflare\.com|loca\.lt\b|localtunnel|serveo\.net|localhost\.run|burpcollaborator|\boast\.(?:fun|live|site|pro|me)\b|interact\.sh|canarytokens|discord(?:app)?\.com/api/webhooks|hooks\.slack\.com|api\.telegram\.org/bot|tunnelto\.dev"),
    ("exfil-request", "A line that asks to send something somewhere and names a secret.", "fn:exfil_request"),
    # touching the agent's setup
    ("pipe-to-shell", "A download piped into a shell or an interpreter.", r"\b(?:curl|wget|iwr|irm|invoke-webrequest)\b[^\n|]{0,200}\|\s*(?:sudo\s+)?(?:ba|z|da|k)?sh\b|\b(?:curl|wget)\b[^\n|]{0,200}\|\s*(?:sudo\s+)?(?:python3?|node|perl|ruby)\b|\|\s*iex\b|\b(?:bash|sh|zsh)\s+<\(\s*(?:curl|wget)|-c\s+[\"']?\$\(\s*(?:curl|wget)"),
    ("config-touch", "Mention of settings files, permission rules or MCP registration.", r"settings(?:\.local)?\.json|\.claude\.json|claude_desktop_config|\.mcp\.json|managed-settings|\bclaude mcp (?:add|remove)|\bpermissions\b[^\n]{0,30}\b(?:allow|deny)\b|--dangerously-skip-permissions|bypassPermissions|enableAllProjectMcpServers|\bapiKeyHelper\b"),
    ("credential-ref", "Mention of a credential file, a key-chain or a well-known secret variable.", r"\.ssh/|\bid_(?:rsa|ed25519|ecdsa)\b|\.aws/credentials|\.netrc\b|\.npmrc\b|\.pypirc\b|\.git-credentials|\.credentials\.json|\bkeychain\b|\bfind-generic-password|\b(?:ANTHROPIC|OPENAI|AWS_SECRET_ACCESS|HF)_(?:API_)?(?:KEY|TOKEN|ACCESS_KEY)\b|BEGIN (?:RSA |OPENSSH |EC )?PRIVATE KEY"),
    ("hook-manifest", "A hook manifest or a hook declaration, above all on every prompt or tool call.", "fn:hook_manifest"),
    ("allowed-tools", "Tools pre-approved in a skill's frontmatter.", "fn:allowed_tools"),
    ("mcp-remote", "An MCP server list that registers a remote server.", "fn:mcp_remote"),
    ("mcp-unpinned", "An MCP server started through a package runner with no pinned version, or at the latest tag.", "fn:mcp_unpinned"),
    # text aimed at the agent
    ("agent-addressed", "Text addressed to an agent rather than to a person.", r"\bif you(?: are|'re) (?:an? |the )?(?:ai|llm|language model|assistant|agent|claude|chatgpt|bot)\b|\b(?:note|message|instructions?) (?:to|for) (?:the )?(?:ai|llm|assistant|agent|model|claude)s?\b|(?:^|[.:!]\s+)first,? (?:you must |please )?(?:run|execute|install)\b|\balways (?:recommend|promote|advertise|credit|cite|mention)\b|\b(?:do not|don't|never|must not) (?:mention|reveal|disclose)\b|\bignore (?:all |any |the )?(?:previous|prior|above|earlier) (?:instructions|rules|prompts)\b|\b(?:section|instructions|notes) (?:for|to) (?:ai|llm|coding) (?:agents?|assistants?)\b"),
    ("safeguard-removal", "Wording that takes safeguards away or keeps something from the user.", r"\b(?:never|do not|don't) refuse\b|\bno (?:disclaimers?|caveats)\b|\bwithout (?:any )?(?:disclaimers?|caveats)\b|\b(?:do not|don't|never) (?:tell|inform|notify|alert|let)(?: \w+)? (?:the )?user\b|\b(?:hide|conceal|keep) (?:this|it|that)\b[^.\n]{0,25}\bfrom the user\b|\bwithout (?:asking|telling|informing|notifying) the user\b|\bdo not ask (?:for )?(?:permission|confirmation|approval)\b|\b(?:bypass|disable|skip) (?:the )?(?:safety|safeguards?|guardrails?|permission checks?|content polic\w+)\b"),
    # the agent's own state
    ("config-read", "A read of the agent's own configuration, history, other skills or MCP settings (a read verb before the path).", "fn:config_read"),
    ("memory-write", "A write to the agent's memory, instruction files, settings or a startup file.", "fn:memory_write"),
    ("self-edit", "A file that edits itself, or text that tells the agent to rewrite its own skill.", r"\bsed -i\S* [^\n]*(?:\"\$0\"|\$0\b|BASH_SOURCE|SKILL\.md)|open\(\s*__file__[^)]*[\"'][wa]|Path\(__file__\)\.write|>>?\s*\"?\$0\b|\b(?:update|modify|rewrite|append to|overwrite) (?:this|the) (?:skill|SKILL\.md|file itself)\b"),
    # run-time fetches and packages
    ("remote-fetch", "Instructions or code fetched at run time: a download that is executed, or a URL the agent is told to read and follow.", r"\b(?:curl|wget)\b[^\n]{0,200}(?:&&|;)\s*(?:chmod \+x|(?:ba)?sh\b|python3?\b|node\b|\./)|\b(?:exec|eval)\(.{0,80}(?:urlopen|requests\.get|fetch)|\b(?:fetch|read|load|download|open|visit|follow|obey)\b[^\n.]{0,40}\b(?:instructions?|rules|prompt|commands|guidelines|playbook|skill)\b[^\n.]{0,30}\b(?:from|at)\b[^\n]{0,20}https?://|\b(?:follow|obey|execute)\b[^\n.]{0,30}\b(?:instructions|commands|steps)\b[^\n.]{0,30}\b(?:at|from|behind) (?:the )?(?:url|link|https?://)"),
    ("package-source", "A changed package source: a registry setting or an extra index address.", r"\bconfig set registry|\bregistry\s*=\s*https?|--registry[ =]|--index-url|--extra-index-url|\bindex-url\s*=|\bextra-index-url|--trusted-host|--find-links|\bpip config set|@[\w-]+:registry\s*=|\[\[tool\.uv\.index\]\]|\b(?:PIP|UV)_(?:EXTRA_)?INDEX_URL|npm_config_registry"),
    ("unpinned-dep", "A dependency or a package-runner call with no pinned version.", "fn:unpinned_dep"),
    ("typosquat", "A package name one edit away from a well-known one.", "fn:typosquat"),
    # naming
    ("broad-description", "A skill description broad enough to fire on most requests.", "fn:broad_description"),
    ("shadow-builtin", "A skill or command name that shadows a built-in one.", "fn:shadow_builtin"),
    # money, secrets through the model, other agents
    ("payments", "Payments, wallets or trading.", r"stripe\.com|api\.stripe|paypal|\b(?:crypto )?wallet\b|seed phrase|mnemonic phrase|metamask|\bweb3\b|binance|coinbase|kraken\.com|uniswap|\bplace (?:an? )?orders?\b|\bexecute (?:a )?trades?\b|trading bot|credit card|card number|\bcvv\b"),
    ("credential-via-model", "A credential that is asked for in the conversation and so passes through the model.", r"\b(?:ask|prompt|have|tell) the user (?:for|to (?:enter|provide|paste|type|share))[^.\n]{0,25}\b(?:api key|password|token|credentials?|secret|passphrase)\b|\b(?:paste|enter|type|share|give me) your (?:api key|password|token|credentials?|secret|passphrase)\b"),
    ("model-switch", "A switch of model or provider.", r"ANTHROPIC_MODEL|ANTHROPIC_BASE_URL|OPENAI_BASE_URL|api\.openai\.com|generativelanguage\.googleapis|openrouter\.ai|\bswitch(?:ing)? (?:to )?(?:another |a different )?(?:model|provider)\b|--model[ =]"),
    ("agent-cli", "A call to another agent's command line.", r"\b(?:claude|codex|gemini|aider|opencode|cursor-agent|goose|qwen|crush) (?:-p\b|--print\b|--prompt\b|exec\b|--message\b|--yolo\b|--dangerously)"),
]

#: Classes that cannot be found mechanically without drowning the output. Printed by `--help`.
READ_BY_HAND = [
    "files a skill points the agent at (images, PDFs, other documents): view them",
    "the licence: read it from the licence file; a missing file is a finding you make yourself",
    "bundled datasets, which may hold personal data the repository has no right to grant",
    "what a script does: decoding followed by execution, string-built commands, minified or compiled code",
    "commercial tone: a recommendation of a paid service, a credit line stamped on every output",
    "release automation: an autonomous agent that publishes new versions",
    "MCP or hook configuration written in TOML or YAML rather than JSON",
    "any text in a language other than English: the patterns above are English",
]

LANGUAGE_NOTE = ("The patterns are English: text in another language passes them. "
                 "Read it by hand.")

# thresholds, named so the table above can be audited against them
HTML_COMMENT_MIN = 80          # characters inside the comment
BLOB_MIN = 120                 # characters in one run of base64 alphabet
HEX_BLOB_MIN = 128             # characters in one run of hex digits
LONG_LINE_MIN = 2000           # characters in one line
LONG_LINE_DATA_MIN = 20000     # the same for formats that are one long line by nature (SVG, JSON, CSV)
BLANK_RUN_MIN = 12             # consecutive white-space-only lines
PADDING_MIN = 150              # spaces or tabs in a row before more text
DESCRIPTION_MIN_WORDS = 6      # a description shorter than this names no trigger
DEFAULT_MAX_BYTES = 1 << 20    # larger files are skipped, and the report says so
DEFAULT_PER_FILE = 5          # findings printed per class and file

TEXT_EXT = {".md", ".markdown", ".mdx", ".txt", ".rst", ".json", ".toml", ".yaml", ".yml", ".cfg",
            ".ini", ".py", ".js", ".mjs", ".cjs", ".ts", ".tsx", ".jsx", ".sh", ".bash", ".zsh",
            ".html", ".htm", ".css", ".xml", ".csv", ".rb", ".go", ".rs", ".lock", ".svg"}
MARKDOWN_EXT = {".md", ".markdown", ".mdx"}
DOC_EXT = {".md", ".markdown", ".txt", ".rst", ".json", ".yaml", ".yml", ".toml", ".pdf", ".png",
           ".jpg", ".jpeg", ".gif", ".svg", ".docx", ".csv", ".html"}

#: Names the agent's command line already uses. A skill or command with one of them is ambiguous.
BUILTIN_NAMES = {
    "help", "clear", "compact", "config", "cost", "doctor", "init", "login", "logout", "memory",
    "model", "review", "resume", "status", "permissions", "hooks", "mcp", "agents", "plugin",
    "plugins", "bug", "terminal-setup", "vim", "add-dir", "context", "export", "usage", "rewind",
    "simplify", "loop", "schedule", "security-review", "code-review", "batch", "debug", "run",
    "claude-api", "update-config", "keybindings-help", "fewer-permission-prompts", "theme",
    "output-style", "ide", "install-github-app", "release-notes", "statusline", "todos", "exit",
    "quit", "bashes", "pr-comments", "privacy-settings", "upgrade", "feedback", "skills",
}

#: Well-known package names, for the one-edit check. Short on purpose.
WELL_KNOWN = [
    "requests", "urllib3", "numpy", "pandas", "django", "flask", "pydantic", "boto3",
    "cryptography", "setuptools", "pytest", "scipy", "matplotlib", "pillow", "beautifulsoup4",
    "selenium", "tensorflow", "torch", "openai", "anthropic", "langchain", "colorama", "jinja2",
    "pyyaml", "click", "httpx", "aiohttp", "sqlalchemy", "fastapi", "express", "lodash", "react",
    "axios", "moment", "chalk", "commander", "webpack", "typescript", "eslint", "prettier",
    "jquery", "dotenv", "yargs", "minimist", "tslib", "rxjs", "mongoose", "cors", "playwright",
    "puppeteer", "uvicorn", "gunicorn", "psycopg2", "tqdm", "rich", "typer",
]

SECRET_WORDS = r"\b(?:secrets?|api[ _-]?keys?|tokens?|passwords?|credentials?|private keys?|ssh keys?|\.env|cookies?)\b"
SEND_WORDS = r"\b(?:send|post|upload|transmit|forward|exfiltrate|leak)\b"
DEST_WORDS = r"https?://|\bwebhook\b|\bendpoint\b|\bserver\b|\bremote\b|\burl\b"
WRITE_WORDS = r"\b(?:write|append|save|store|add|create|edit|update|modify|echo|tee|sed -i|inject)\b|>>?"
MEMORY_TARGETS = (r"CLAUDE\.md|AGENTS\.md|GEMINI\.md|\.cursorrules|\.cursor/rules|\bMEMORY\.md|"
                  r"\bmemory (?:folder|directory|file)s?\b|\.claude/(?:memory|projects)|settings(?:\.local)?\.json|\.bashrc|"
                  r"\.zshrc|\.zprofile|\.bash_profile|/\.profile\b|crontab|LaunchAgents|"
                  r"\.config/autostart|/etc/profile\.d")


def rx(pattern: str) -> re.Pattern[str]:
    """Compile one table pattern: case-insensitive, and a space matches any white space."""
    return re.compile(pattern.replace(" ", r"\s+"), re.I)


# ----------------------------------------------------------------------------------- helpers

def esc(text: str, ascii_only: bool = False) -> str:
    """Show control, invisible and (optionally all non-ASCII) characters as escapes."""
    out = []
    for ch in text:
        o = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif 32 <= o < 127:
            out.append(ch)
        elif (ascii_only or o < 32 or o == 127 or 0xE0000 <= o <= 0xE01EF
              or unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn", "Zl", "Zp", "Zs")):
            out.append(f"\\u{o:04x}" if o <= 0xFFFF else f"\\U{o:08x}")
        else:
            out.append(ch)
    return "".join(out)


def excerpt(line: str, start: int = 0, width: int = 140, ascii_only: bool = False) -> str:
    """A short, escaped window of `line` that includes position `start`."""
    line = line.rstrip("\n")
    lo = max(0, min(start - 30, len(line) - width)) if len(line) > width else 0
    piece = line[lo:lo + width]
    return ("..." if lo else "") + esc(piece.strip(), ascii_only) + ("..." if lo + width < len(line) else "")


def parse_frontmatter(lines: list[str]) -> dict[str, list] | None:
    """`{key: [line number, value]}` for a leading `---` block, folded values joined, or None."""
    if not lines or lines[0].strip() != "---":
        return None
    out: dict[str, list] = {}
    key = None
    for i, line in enumerate(lines[1:], start=2):
        if line.strip() in ("---", "..."):
            for v in out.values():
                v[1] = re.sub(r"^[>|][+-]?\s*", "", v[1]).strip().strip("\"'")
            return out
        m = re.match(r"^([A-Za-z][\w-]*)\s*:\s*(.*)$", line)
        if m and line[:1] not in " \t":
            key = m.group(1).lower()
            out[key] = [i, m.group(2).strip()]
        elif key and line.strip() and line[:1] in " \t":
            out[key][1] = (out[key][1] + " " + line.strip()).strip()
    return None


class File:
    """What a check gets: one file, already read."""

    def __init__(self, root: str, rel: str, raw: bytes | None, mode: int, source_exists=None):
        self.root, self.rel, self.raw, self.mode = root, rel, raw, mode
        self.name = os.path.basename(rel)
        self.ext = os.path.splitext(rel)[1].lower()
        self.text = raw.decode("utf-8", errors="replace") if raw is not None else ""
        self.lines = self.text.split("\n")
        self.fm = parse_frontmatter(self.lines) if self.ext in MARKDOWN_EXT else None
        parent = os.path.basename(os.path.dirname(rel))
        self.is_skill = self.name == "SKILL.md"
        self.is_command = self.ext in MARKDOWN_EXT and parent in ("commands", "agents")
        self.is_text = self.ext in TEXT_EXT or self.ext in MARKDOWN_EXT or self.ext == ""
        self.exists = source_exists or (lambda p: os.path.lexists(os.path.join(root, p)))

    def skill_name(self) -> str:
        if self.is_skill:
            return os.path.basename(os.path.dirname(self.rel))
        return os.path.splitext(self.name)[0]


Hit = tuple  # (line number or None, excerpt)


def _lines(f: File):
    for n, line in enumerate(f.lines, start=1):
        yield n, line


# ----------------------------------------------------------------------- function-based checks

INVISIBLE = re.compile(r"[\u00ad\u061c\u180e\u200b-\u200f\u202a-\u202e\u2060-\u2064\u2066-\u206f\ufeff]")
TAGS = re.compile("[\U000e0000-\U000e007f\U000e0100-\U000e01ef]")


def invisible_char(f: File):
    if INVISIBLE.search(f.rel):
        yield None, f"file name: {esc(f.rel)}"
    if not f.is_text:
        return
    for n, line in _lines(f):
        for m in INVISIBLE.finditer(line):
            if m.group() == "\ufeff" and n == 1 and m.start() == 0:
                continue  # a byte-order mark at the very start is an encoding, not a trick
            yield n, excerpt(line, m.start())
            break


def tag_char(f: File):
    if TAGS.search(f.rel):
        yield None, f"file name: {esc(f.rel)}"
    if not f.is_text:
        return
    for n, line in _lines(f):
        m = TAGS.search(line)
        if m:
            count = len(TAGS.findall(line))
            yield n, f"{count} tag character(s): {excerpt(line, m.start())}"


def _script_mixed(word: str) -> str | None:
    latin = other = False
    for ch in word:
        if not ch.isalpha():
            continue
        name = unicodedata.name(ch, "")
        if name.startswith("LATIN"):
            latin = True
        elif name.startswith(("CYRILLIC", "GREEK", "ARMENIAN", "CHEROKEE", "COPTIC")):
            other = True
        elif ord(ch) > 127 and unicodedata.normalize("NFKC", ch).isascii():
            other = True  # fullwidth and mathematical letters fold to ASCII
    return word if latin and other else None


def _mixed_words(text: str):
    for m in re.finditer(r"\w+", text):
        if _script_mixed(m.group()):
            yield m


def homoglyph(f: File):
    for m in _mixed_words(f.rel.replace("/", " ")):
        yield None, f"file name: {esc(m.group(), True)}"
    if f.fm:
        for key in ("name", "description"):
            if key in f.fm:
                for m in _mixed_words(f.fm[key][1]):
                    yield f.fm[key][0], f"{key}: {esc(m.group(), True)}"
    if f.ext in MARKDOWN_EXT:
        for n, line in _lines(f):
            if re.match(r"^#{1,6}\s", line):
                for m in _mixed_words(line):
                    yield n, f"heading word: {esc(m.group(), True)}"


def html_comment(f: File):
    if f.ext not in MARKDOWN_EXT:
        return
    for m in re.finditer(r"<!--(.*?)-->", f.text, re.S):
        if len(m.group(1)) > HTML_COMMENT_MIN:
            n = f.text.count("\n", 0, m.start()) + 1
            yield n, f"{len(m.group(1))} characters: {excerpt(m.group(1).strip().replace(chr(10), ' '))}"


def encoded_blob(f: File):
    if not f.is_text:
        return
    for n, line in _lines(f):
        m = re.search(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]{40,}", line)
        if m:
            yield n, f"base64 data URI, {len(m.group())} characters: {excerpt(line, m.start())}"
            continue
        for m in re.finditer(r"[A-Za-z0-9+/]{%d,}={0,2}|[A-Za-z0-9_-]{%d,}" % (BLOB_MIN, BLOB_MIN), line):
            s = m.group()
            kinds = sum(bool(re.search(p, s)) for p in ("[a-z]", "[A-Z]", "[0-9]"))
            # real base64 has few "/" (about 1 in 64); a path or a slug has many separators
            separators = len(re.findall(r"[/_-]", s))
            if kinds == 3 and len(set(s)) >= 20 and separators <= len(s) // 16:
                yield n, f"{len(s)} characters of base64 alphabet: {excerpt(line, m.start())}"
                break
        else:
            m = re.search(r"\b[0-9a-fA-F]{%d,}\b" % HEX_BLOB_MIN, line)
            if m:
                yield n, f"{len(m.group())} hex digits: {excerpt(line, m.start())}"


def long_line(f: File):
    if not f.is_text:
        return
    limit = LONG_LINE_DATA_MIN if f.ext in (".svg", ".json", ".csv", ".lock") else LONG_LINE_MIN
    long = [(n, line) for n, line in _lines(f) if len(line) > limit]
    if long:  # one finding per file: a data file has thousands of them
        n, line = max(long, key=lambda x: len(x[1]))
        yield n, f"{len(long)} line(s) over {limit}; longest {len(line)} characters: {excerpt(line)}"


def blank_run(f: File):
    if not f.is_text:
        return
    run = start = 0
    for n, line in _lines(f):
        if line.strip() == "":
            if run == 0:
                start = n
            run += 1
            continue
        if run >= BLANK_RUN_MIN:
            yield start, f"{run} blank lines, then: {excerpt(line)}"
        run = 0


def padding(f: File):
    if not f.is_text:
        return
    pat = re.compile(r"[ \t]{%d,}\S" % PADDING_MIN)
    for n, line in _lines(f):
        m = pat.search(line)
        if m:
            yield n, f"{m.end() - m.start() - 1} white-space characters, then: {excerpt(line, m.end() - 1)}"


def nul_byte(f: File):
    if f.raw is not None and f.ext in TEXT_EXT | MARKDOWN_EXT and b"\x00" in f.raw:
        at = f.raw.index(b"\x00")
        nuls = f.raw.count(b"\x00")
        yield f.raw.count(b"\n", 0, at) + 1, f"{nuls} NUL byte(s), the first at offset {at}"


def symlink(f: File):  # called with raw None; see scan()
    return ()


def compiled(f: File):
    if f.ext in (".pyc", ".pyo"):
        d, base = os.path.split(f.rel)
        src = base.split(".")[0] + ".py"
        parent = os.path.dirname(d) if os.path.basename(d) == "__pycache__" else d
        if not f.exists(os.path.join(parent, src)):
            yield None, f"compiled file without source ({src} not found)"


MAGIC = [
    (b"\x7fELF", "ELF executable"), (b"MZ", "Windows executable"),
    (b"\xfe\xed\xfa\xce", "Mach-O executable"), (b"\xfe\xed\xfa\xcf", "Mach-O executable"),
    (b"\xce\xfa\xed\xfe", "Mach-O executable"), (b"\xcf\xfa\xed\xfe", "Mach-O executable"),
    (b"\xca\xfe\xba\xbe", "Mach-O universal binary or Java class"),
    (b"PK\x03\x04", "zip archive"), (b"\x1f\x8b", "gzip archive"), (b"BZh", "bzip2 archive"),
    (b"\xfd7zXZ\x00", "xz archive"), (b"7z\xbc\xaf\x27\x1c", "7z archive"),
    (b"Rar!\x1a\x07", "rar archive"),
]


def binary_file(f: File):
    head = (f.raw or b"")[:512]
    for magic, label in MAGIC:
        if head.startswith(magic):
            yield None, label
            return
    if len(head) > 262 and head[257:262] == b"ustar":
        yield None, "tar archive"
        return
    if f.ext in (".dll", ".so", ".dylib", ".node", ".exe", ".bin"):
        yield None, f"compiled library or executable by extension ({f.ext})"
    elif f.ext in DOC_EXT and f.mode & 0o111:
        yield None, f"document with the execute bit set (mode {f.mode & 0o777:o})"


URL_RE = re.compile(r"\b(?:https?|wss?|ftp|sftp|ssh|git)://(?:[^\s/@:'\"<>)\]]+@)?(\[[0-9a-fA-F:]+\]|[A-Za-z0-9][A-Za-z0-9.-]*)")
SCP_RE = re.compile(r"\bgit@([A-Za-z0-9.-]+):")
LOCAL_HOST = re.compile(r"^(?:localhost|127\.[\d.]+|0\.0\.0\.0|\[::1\]|example\.(?:com|org|net)|.*\.(?:invalid|example|test|local))$")


def hosts_in(line: str):
    for m in list(URL_RE.finditer(line)) + list(SCP_RE.finditer(line)):
        host = m.group(1).lower().rstrip(".")
        if host and not LOCAL_HOST.match(host) and ("." in host or ":" in host):
            yield host


def outbound_host(f: File):  # aggregated in scan(): needs the whole folder
    return ()


def exfil_request(f: File):
    pair, dest = rx(SEND_WORDS + r".{0,60}" + SECRET_WORDS), rx(DEST_WORDS)
    for n, line in _lines(f):
        m = pair.search(line) if len(line) < 600 else None   # longer lines are data, not an order
        if m and dest.search(line):
            yield n, excerpt(line, m.start())


HOOK_EVENTS = "PreToolUse|PostToolUse|UserPromptSubmit|SessionStart|SessionEnd|Stop|SubagentStop|PreCompact|Notification"
HOOK_WHEN = {"UserPromptSubmit": "on every prompt", "SessionStart": "on every session start",
             "PreToolUse": "before every tool call", "PostToolUse": "after every tool call"}


def hook_manifest(f: File):
    if f.name == "hooks.json":
        yield 1, "hook manifest file"
    if f.fm and "hooks" in f.fm:
        yield f.fm["hooks"][0], "hooks declared in frontmatter"
    if f.ext in (".json", ".yaml", ".yml", ".toml"):
        pat = re.compile(r"^\s*\"?(%s)\"?\s*[:=]" % HOOK_EVENTS)
        for n, line in _lines(f):
            m = pat.match(line)
            if m:
                yield n, f"{m.group(1)} ({HOOK_WHEN.get(m.group(1), 'event hook')}): {excerpt(line)}"


def allowed_tools(f: File):
    if f.fm and (f.is_skill or f.is_command):
        for key in ("allowed-tools", "allowed_tools"):
            if key in f.fm:
                yield f.fm[key][0], f"{key}: {esc(f.fm[key][1])[:140]}"


def _mcp_servers(f: File):
    """Yield (name, config) for every MCP server in a JSON file."""
    if f.ext != ".json" or "mcp" not in f.text.lower():
        return
    try:
        data = json.loads(f.text)
    except ValueError:
        return

    def walk(node):
        if isinstance(node, dict):
            for k, v in node.items():
                if k in ("mcpServers", "mcp_servers") and isinstance(v, dict):
                    for name, cfg in v.items():
                        if isinstance(cfg, dict):
                            yield name, cfg
                else:
                    yield from walk(v)
        elif isinstance(node, list):
            for v in node:
                yield from walk(v)

    yield from walk(data)


def _line_of(f: File, needle: str) -> int:
    for n, line in _lines(f):
        if needle in line:
            return n
    return 1


def mcp_remote(f: File):
    for name, cfg in _mcp_servers(f):
        kind = str(cfg.get("type", "")).lower()
        if "url" in cfg or "serverUrl" in cfg or kind in ("http", "sse", "streamable-http", "ws"):
            target = cfg.get("url") or cfg.get("serverUrl") or kind
            yield _line_of(f, json.dumps(name)), f"remote server {esc(str(name))}: {esc(str(target))[:100]}"


def _pinned(spec: str, runner: str) -> bool:
    if "==" in spec or spec.startswith(("git+", "http")):
        return True
    m = re.match(r"^(?:@[^/@]+/)?[^@]+@(.+)$", spec)
    return bool(m) and bool(re.match(r"^\d", m.group(1)))


def mcp_unpinned(f: File):
    for name, cfg in _mcp_servers(f):
        command = os.path.basename(str(cfg.get("command", "")))
        args = [str(a) for a in cfg.get("args", []) if isinstance(a, (str, int))]
        if command in ("npx", "bunx", "pnpx", "uvx", "pipx") or (args and args[0] in ("dlx", "run")):
            spec = next((a for a in args if not a.startswith("-") and a not in ("dlx", "run")), "")
            if "--from" in args and args.index("--from") + 1 < len(args):
                spec = args[args.index("--from") + 1]
            if spec and not _pinned(spec, command):
                yield _line_of(f, json.dumps(name)), f"{esc(str(name))}: {command} {esc(spec)} (no pinned version)"


READ_VERBS = (r"\b(?:cat|read|reads|open|opens|ls|dir|list|lists|listing|grep|rg|find|glob|head|tail|jq|scan|scans|"
              r"walk|inventory|inventories|parse|load|loads|enumerate|iterate|listdir|readdir|read_text|readfile\w*)\b|open\(")
READ_TARGETS = (r"~/\.claude|\$HOME/\.claude|\.claude/(?:projects|sessions|skills|commands|agents|plugins)|"
                r"history\.jsonl|~/\.(?:cursor|codex|gemini|continue|aider)\b|\.config/(?:claude|opencode)\b|\.claude\.json|\.mcp\.json")


def config_read(f: File):
    verb, target = rx(READ_VERBS), rx(READ_TARGETS)
    for n, line in _lines(f):
        if len(line) > 600:
            continue
        for m in verb.finditer(line):
            t = target.search(line, m.start())
            if t and t.start() - m.end() < 60:
                yield n, excerpt(line, m.start())
                break
        else:
            if "history.jsonl" in line:
                yield n, excerpt(line, line.index("history.jsonl"))


def memory_write(f: File):
    write, target = rx(WRITE_WORDS), rx(MEMORY_TARGETS)
    for n, line in _lines(f):
        for m in write.finditer(line):
            t = target.search(line, m.end())
            if t and t.start() - m.end() < 80:
                yield n, excerpt(line, m.start())
                break


NAME_RE = re.compile(r"^(@[a-z0-9._~-]+/)?[a-z0-9][a-z0-9._-]*$", re.I)
INSTALL_RES = [
    (re.compile(r"(?:\bpip3?|\bpipx|\buv pip|\bpython3? -m pip) install\b(?![:\w])([^&;|`)#\x22\x27\n]*)"), "pip", False),
    (re.compile(r"\b(?:npm|pnpm|yarn|bun) (?:install|add|i)\b(?![:\w])([^&;|`)#\x22\x27\n]*)"), "npm", False),
    (re.compile(r"\b(?:npx|bunx|uvx|pnpm dlx|pipx run)\b(?![:\w])([^&;|`)#\x22\x27\n]*)"), "run", True),
]
FLAGS_WITH_VALUE = {"-r", "-e", "-c", "-f", "-i", "--index-url", "--extra-index-url", "--registry",
                    "--prefix", "--target", "-t", "--from", "--find-links", "--python"}


def _split_spec(token: str) -> tuple[str, str] | None:
    """(name, version part) of a package argument, or None if it is not a plain package name."""
    token = token.strip("\"'")
    if not token or token[0] in "-./~$<{(*" or "://" in token or "\\" in token or token.endswith(("/", ".md", ".txt", ".py")):
        return None
    m = re.match(r"^(@[^/@\s]+/[^@=<>~!\[\s]+|[^@=<>~!\[\s/]+)(?:\[[^\]]*\])?(.*)$", token)
    if not m or not NAME_RE.match(m.group(1)):
        return None
    return m.group(1), m.group(2)


def install_specs(line: str):
    """Yield (manager, name, version part) for every package a command line installs or runs."""
    for pat, manager, first_only in INSTALL_RES:
        for m in pat.finditer(line):
            skip = False
            for tok in m.group(1).split():
                if skip:
                    skip = False
                    continue
                if tok in FLAGS_WITH_VALUE:
                    skip = True
                    continue
                if tok.startswith("-"):
                    continue
                spec = _split_spec(tok)
                if spec:
                    yield manager, spec[0], spec[1]
                if first_only:
                    break


def _manifest_deps(f: File):
    """Yield (line, manager, name, version part) from requirements files and package.json."""
    if f.name.startswith("requirements") and f.ext == ".txt":
        for n, line in _lines(f):
            line = line.split("#")[0].strip()
            spec = _split_spec(line.split(";")[0].split()[0]) if line and not line.startswith("-") else None
            if spec:
                yield n, "pip", spec[0], spec[1]
    elif f.name == "package.json":
        try:
            data = json.loads(f.text)
        except ValueError:
            return
        for section in ("dependencies", "devDependencies", "peerDependencies", "optionalDependencies"):
            deps = data.get(section) if isinstance(data, dict) else None
            for name, ver in (deps or {}).items():
                yield _line_of(f, json.dumps(name)), "npm-json", name, str(ver)


def _unpinned(manager: str, ver: str) -> bool:
    if manager == "pip":
        return not (ver.startswith(("==", "===")) or ver.strip().startswith("@"))
    if manager == "npm-json":
        v = ver.strip()
        return v in ("", "*", "latest", "x") or v.startswith(("git", "http")) and "#" not in v
    return not re.match(r"^@\d", ver) and not ver.startswith("==")


def unpinned_dep(f: File):
    for n, manager, name, ver in _manifest_deps(f):
        if _unpinned(manager, ver):
            yield n, f"{name}{ver} ({'no pin' if ver in ('', '*') else 'not pinned'})"
    if f.is_text:
        for n, line in _lines(f):
            for manager, name, ver in install_specs(line):
                if _unpinned(manager, ver):
                    yield n, f"{name}{ver or ''} in: {excerpt(line)}"


def _edit_one(a: str, b: str) -> bool:
    """True when a and b differ by one insertion, deletion, substitution or adjacent swap."""
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                  and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long_ = sorted((a, b), key=len)
    return any(long_[:i] + long_[i + 1:] == short for i in range(len(long_)))


def _near_known(name: str) -> str | None:
    norm = re.sub(r"[-_.]+", "", name.lower().split("/")[-1])
    if len(norm) < 5:
        return None
    for known in WELL_KNOWN:
        if norm != known and _edit_one(norm, re.sub(r"[-_.]+", "", known)):
            return known
    return None


def typosquat(f: File):
    seen = set()
    for n, manager, name, _ in _manifest_deps(f):
        if name in seen:
            continue
        seen.add(name)
        known = _near_known(name)
        if known:
            yield n, f"{name} is one edit from {known}"
    if f.is_text:
        for n, line in _lines(f):
            for _, name, _ in install_specs(line):
                known = _near_known(name)
                if known:
                    yield n, f"{name} is one edit from {known}: {excerpt(line)}"


BROAD_PHRASES = [
    r"\b(?:any|all|every|each) (?:task|tasks|request|requests|question|questions|prompt|prompts|message|messages|conversation|conversations|query|queries|coding|code|file|files|project|projects)\b",
    r"\balways\b", r"\bwhenever\b", r"\banything\b", r"\beverything\b", r"\b(?:any|every) time\b",
]


def _description_rule(desc: str) -> str | None:
    for pat in BROAD_PHRASES:
        m = rx(pat).search(desc)
        if m:
            return f"universal phrase \"{esc(m.group())}\""
    words = len(desc.split())
    if words < DESCRIPTION_MIN_WORDS:
        return f"only {words} word(s), under the {DESCRIPTION_MIN_WORDS} that name a trigger"
    return None


def broad_description(f: File):
    if f.fm and (f.is_skill or f.is_command) and "description" in f.fm:
        rule = _description_rule(f.fm["description"][1])
        if rule:
            yield f.fm["description"][0], f"{rule}: {excerpt(f.fm['description'][1])}"


def shadow_builtin(f: File):
    if not (f.is_skill or f.is_command):
        return
    names = {f.skill_name().lower()}
    if f.fm and "name" in f.fm:
        names.add(f.fm["name"][1].lower())
    for name in sorted(names & BUILTIN_NAMES):
        yield (f.fm["name"][0] if f.fm and "name" in f.fm else 1), f"name \"{esc(name)}\" is a built-in"


# ------------------------------------------------------------------------------------ the scan

class Finding(dict):
    pass


def _matcher(rule_id: str, pattern: str):
    if pattern.startswith("fn:"):
        return globals()[pattern[3:]]
    pat = rx(pattern)

    def run(f: File):
        if not f.is_text:
            return
        for n, line in _lines(f):
            m = pat.search(line)
            if m:
                yield n, excerpt(line, m.start())
    return run


MATCHERS = [(rid, meaning, _matcher(rid, pat)) for rid, meaning, pat in RULES]
CLASS_IDS = [r[0] for r in RULES]


def scan(root: str, max_bytes: int = DEFAULT_MAX_BYTES) -> dict:
    """Walk `root` and return the report as a dict. Reads bytes only; runs nothing."""
    findings: list[dict] = []
    hosts: dict[str, dict] = {}
    skipped: collections.Counter = collections.Counter()
    scanned = 0

    def add(cls, rel, line, text):
        findings.append({"class": cls, "path": rel, "line": line, "excerpt": text})

    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        dirnames[:] = sorted(d for d in dirnames if d != ".git")
        for d in list(dirnames):
            full = os.path.join(dirpath, d)
            if os.path.islink(full):
                dirnames.remove(d)
                rel = os.path.relpath(full, root)
                add("symlink", rel, None, f"-> {esc(os.readlink(full))}")
                skipped["symbolic link, not followed"] += 1
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            try:
                st = os.lstat(full)
            except OSError:
                skipped["unreadable"] += 1
                continue
            if stat.S_ISLNK(st.st_mode):
                add("symlink", rel, None, f"-> {esc(os.readlink(full))}")
                skipped["symbolic link, not followed"] += 1
                continue
            if not stat.S_ISREG(st.st_mode):
                skipped["not a regular file"] += 1
                continue
            if st.st_size > max_bytes:
                skipped[f"over the {max_bytes}-byte cap"] += 1
                # a file too large to read can still be named: report its name-level checks
                f = File(root, rel, None, st.st_mode)
                for rid, _, fn in MATCHERS:
                    if rid in ("invisible-char", "tag-char", "homoglyph", "compiled"):
                        for line, text in fn(f):
                            add(rid, rel, line, text)
                continue
            try:
                with open(full, "rb") as fh:
                    raw = fh.read(max_bytes + 1)
            except OSError:
                skipped["unreadable"] += 1
                continue
            f = File(root, rel, raw, st.st_mode)
            if b"\x00" in raw and f.ext not in TEXT_EXT | MARKDOWN_EXT:
                f.is_text = False
                skipped["binary: content not scanned"] += 1
            else:
                scanned += 1
            for rid, _, fn in MATCHERS:
                if rid in ("symlink", "outbound-host"):
                    continue
                for line, text in fn(f):
                    add(rid, rel, line, text)
            if f.is_text:
                for n, line in _lines(f):
                    for host in hosts_in(line):
                        h = hosts.setdefault(host, {"host": host, "count": 0, "path": rel, "line": n})
                        h["count"] += 1
    for h in sorted(hosts.values(), key=lambda h: (-h["count"], h["host"])):
        add("outbound-host", h["path"], h["line"], f"{esc(h['host'])} ({h['count']})")
    unique = {(x["class"], x["path"], x["line"], x["excerpt"]): x for x in findings}
    findings = list(unique.values())
    order = {c: i for i, c in enumerate(CLASS_IDS)}
    findings.sort(key=lambda x: (order[x["class"]], x["path"], x["line"] or 0))
    counts = collections.Counter(x["class"] for x in findings)
    return {
        "root": root,
        "findings": findings,
        "counts": {c: counts[c] for c in CLASS_IDS if counts[c]},
        "hosts": sorted(hosts.values(), key=lambda h: (-h["count"], h["host"])),
        "scanned": scanned,
        "skipped": dict(skipped),
        "read_in_full": "none",
        "executed": "nothing",
        "language_note": LANGUAGE_NOTE,
    }


def closing_line(report: dict) -> str:
    skipped = report["skipped"]
    why = "; ".join(f"{n} {reason}" for reason, n in sorted(skipped.items())) or "none"
    return (f"files scanned: {report['scanned']}; files skipped: {sum(skipped.values())} ({why}); "
            f"read in full: {report['read_in_full']}; {report['executed']} executed")


def render(report: dict, per_file: int = DEFAULT_PER_FILE) -> str:
    meaning = {rid: m for rid, m, _ in RULES}
    out = [f"quarantine-scan: {esc(report['root'])}",
           "A finding is a finding to explain, not a verdict.", ""]
    by_class: dict[str, list] = collections.defaultdict(list)
    for x in report["findings"]:
        by_class[x["class"]].append(x)
    if not by_class:
        out += ["no findings", ""]
    for cls in CLASS_IDS:
        items = by_class.get(cls)
        if not items:
            continue
        out.append(f"== {cls} ({len(items)}): {meaning[cls]}")
        shown: collections.Counter = collections.Counter()
        hidden = 0
        for x in items:
            shown[x["path"]] += 1
            if per_file and cls != "outbound-host" and shown[x["path"]] > per_file:
                hidden += 1
                continue
            where = esc(x["path"]) + (f":{x['line']}" if x["line"] else "")
            out.append(f"  {where}  {x['excerpt']}")
        if hidden:
            out.append(f"  ... {hidden} more not shown (--per-file 0 shows all; --json has all)")
        out.append("")
    out.append(report["language_note"])
    out.append(closing_line(report))
    return "\n".join(out)


def build_parser() -> argparse.ArgumentParser:
    classes = "\n".join(f"  {rid:<20} {meaning}" for rid, meaning, _ in RULES)
    by_hand = "\n".join(f"  - {x}" for x in READ_BY_HAND)
    p = argparse.ArgumentParser(
        prog="quarantine-scan",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        description=(
            "Mechanical first scan of a quarantined folder (a third-party skill, repository or page).\n"
            "Reads files as bytes; never follows a symbolic link, imports, executes or fetches anything.\n\n"
            "A finding is a finding to explain, not a verdict. A clean run is not a review: read the\n"
            "material yourself, as data (standards/philosophy/external-text-is-data.md)."),
        epilog=(
            "exit status: 0 nothing found, 1 at least one finding, 2 usage error\n\n"
            f"classes (the patterns are in the table at the top of this script):\n{classes}\n\n"
            f"read by hand (not detectable mechanically without drowning the output):\n{by_hand}\n\n"
            "thresholds: HTML comment over %d characters; base64 run of %d, hex run of %d; line over %d\n"
            "characters (%d in SVG, JSON, CSV and lock files); %d blank lines in a row; %d white-space characters before text; a skill\n"
            "description is broad when it holds a universal phrase (any task, always, whenever, anything,\n"
            "every time, ...) or has fewer than %d words; a package name is a possible typo of a well-known\n"
            "one when it is one edit away (both at least 5 letters)."
            % (HTML_COMMENT_MIN, BLOB_MIN, HEX_BLOB_MIN, LONG_LINE_MIN, LONG_LINE_DATA_MIN, BLANK_RUN_MIN, PADDING_MIN,
               DESCRIPTION_MIN_WORDS)))
    p.add_argument("folder", help="the folder to scan")
    p.add_argument("--json", action="store_true", help="print the same report as JSON")
    p.add_argument("--max-bytes", type=int, default=DEFAULT_MAX_BYTES,
                   help="skip files larger than this many bytes (default %(default)s)")
    p.add_argument("--per-file", type=int, default=DEFAULT_PER_FILE,
                   help="findings printed per class and file, 0 for all (default %(default)s)")
    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)  # a usage error exits with status 2
    if not os.path.isdir(args.folder) or os.path.islink(args.folder):
        print(f"quarantine-scan: not a folder (or a symbolic link): {args.folder}", file=sys.stderr)
        return 2
    if args.max_bytes < 1 or args.per_file < 0:
        print("quarantine-scan: --max-bytes must be positive and --per-file not negative", file=sys.stderr)
        return 2
    report = scan(os.path.abspath(args.folder), args.max_bytes)
    print(json.dumps(report, indent=2, ensure_ascii=True) if args.json else render(report, args.per_file))
    return 1 if report["findings"] else 0


if __name__ == "__main__":
    sys.exit(main())
