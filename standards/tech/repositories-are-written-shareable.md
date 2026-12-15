---
title: "Every project repository is written shareable from its first commit"
type: "principle"
category: "tech"
---

A project repository is written so that it could be handed to a stranger today: from the first
commit, never as a cleaning pass before a share. **Writing it shareable is not publishing it.**
Whether a repository ever gets a remote, and whether that remote is ever public, stays its own
later decision (`workflows/repo-workflow/repos-start-private.md`). This rule is about the working
style, and it holds for repositories that will never leave the machine.

## Why

A repository outlives the conversation that produced it. The day a reviewer, a collaborator or a
second machine needs it, the cheap path is to hand it over as it is. If that needs a cleaning pass,
the pass is skipped under time pressure or done by memory, and history keeps what the pass missed.
A repository that is clean on every commit makes sharing with one reviewer a non-event.

## The split

What a project repository holds: code, tests, public-facing docs, and decisions cited by ID and
date. What it never holds is the owner's confidential material:

- security audit findings, legal questions, finances;
- partner and negotiation notes;
- anything that names private people, or attributes a decision to one.

That material lives in the owner's private layer, under `vault/projects/<project>/`. The project
repository **links to nothing there**: no path, no filename, no "see the private note". A pointer to
a private location is itself a leak of its existence and layout.

A decision is cited by its ID and date ("decision D-12, 2026-03-02"), never by the person who made
it. Who decided is a fact about people and belongs in the private layer.

## The gate

`gwk clean` (`just clean`) scans every git-tracked text file and fails on:

- secrets: private keys and common token shapes, plus `gitleaks` when it is installed;
- private paths (a home directory, `~/Documents`, a Windows user folder);
- e-mail addresses, except `example.com/.org/.net`, GitHub `noreply` addresses and the role
  addresses listed in `[clean] allow_emails`;
- public IPv4 addresses and German registration identifiers;
- any match of the deny-list;
- a decision attributed to a person: a deny-list name close to *decided, decision, ruling, said,
  wants, approved*, or the shape `(Name, 2026-03-02`.

Exempt are `LICENSE`, `NOTICE`, `CONTRIBUTORS*`, `.groundwork/contributors`,
`.groundwork/allowed-signers`, authorship lines in `CHANGELOG*`, and the paths in `[clean] exempt`.
Git authorship is not scanned.

A single line can be exempted by carrying the marker `gwk:clean-allow`, in whatever comment syntax
the file allows (`<!-- gwk:clean-allow -->` in Markdown, `# gwk:clean-allow` in a script). The gate
skips that line for all of its own rules: secret shapes, paths, e-mails, addresses, identifiers, the
deny-list names and attributed decisions. Use it for a false positive, such as a section number read
as an address or a "(Source, date)" citation read as an attributed decision, instead of exempting
the whole file. The marker does **not** silence `gitleaks`, which keeps its own `gitleaks:allow`;
use that for a secret finding. The next line is scanned as usual.

A repository opts in with `[clean] enabled = true` in its `groundwork-layer.toml`. Once it has,
`just doctor` runs the gate and `just install-hooks` installs a `pre-commit` hook that scans the
staged content. Layers that hold private data by design do not enable it.

## The deny-list

One case-insensitive regular expression per line, in `${GROUNDWORK_DENY:-$HOME/.config/groundwork/deny.txt}`:
names of people, private host names, company names, customer numbers. It lives **outside every
repository**, because a list of the words to hide is exactly what must not be committed. A missing
file is a visible notice, not a failure. A finding prints `file:line` and the rule's line number in
the deny-list, never the matched text, so the output may safely land in a log.

## Limits

The gate matches shapes and listed words. It cannot see a prose leak that contains neither, so the
split above is the real control and the gate is the backstop.
