#!/usr/bin/env python3
"""PostToolUse hook: run a tool's output through the confidential leak filter before the model sees it.

Contract (Claude Code hooks): the event arrives as JSON on stdin with `tool_name`, `tool_input` and
`tool_response` (the tool's structured output). Printing
`{"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": ...}}` replaces what the
model sees; exit 0 with no output leaves the output as it is; exit 2 shows stderr to the model.
`updatedToolOutput` must have the tool's own output shape, or Claude Code ignores it and uses the
original. So the replacement is the original structure with only the text fields rewritten: whatever
the tool's schema is (Bash `stdout`/`stderr`, Read `file.content`, Grep `content`, MCP content blocks),
the other fields stay as they were.

Behaviour, with the same checks as `confidential.py filter` (stored values, deterministic detectors, the
layer's own detectors, `visible_kinds`):

- layer not enabled, or nothing in the output matches: no output, exit 0, the tool result is untouched;
- a text field matches: that field becomes `BLOCKED: n matches (kinds: ...)` plus a one-line hint (any
  other matching field becomes empty); fields that do not match stay;
- the output could not be checked (broken config, unreadable store, any error of this hook): every text
  field is withheld and the first one says `BLOCKED: output not checked (ErrorName)`. Only the
  exception's class name is printed, never its message and never any part of the output;
- the event itself is unreadable, so the shape of the output is unknown: nothing can be replaced; the
  hook says so on stderr and exits 2 (any other failing exit would be a silent, non-blocking error).

The tool has already run, and telemetry sees the original. This catches accidents, not a hostile agent.
"""

import json
import os
import sys

SCRIPTS = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "scripts")
sys.path.insert(0, SCRIPTS)

import confidential  # noqa: E402

#: Fields that carry a tool's output type or mode, not its content. A schema pins them to fixed words
#: (`"type": "text"`), so rewriting one would make Claude Code drop the whole replacement.
STRUCTURAL = frozenset({"type", "kind", "mode", "status", "role", "mimeType", "media_type", "format",
                        "hookEventName"})
HINT = "Run it again printing only non-secret fields, or pipe the output through confidential.py filter."


def text_leaves(node, key=None, path=()):
    """(path, text) of every non-blank string in NODE that is not a structural field."""
    if isinstance(node, str):
        if key not in STRUCTURAL and node.strip():
            yield path, node
    elif isinstance(node, dict):
        for k, v in node.items():
            yield from text_leaves(v, k, path + (k,))
    elif isinstance(node, list):
        for i, v in enumerate(node):
            yield from text_leaves(v, key, path + (i,))


def rewrite(node, replacements, path=()):
    """A copy of NODE with the strings at the paths in REPLACEMENTS replaced; everything else as it was."""
    if path in replacements:
        return replacements[path]
    if isinstance(node, dict):
        return {k: rewrite(v, replacements, path + (k,)) for k, v in node.items()}
    if isinstance(node, list):
        return [rewrite(v, replacements, path + (i,)) for i, v in enumerate(node)]
    return node


def replacements_for(paths, message):
    """The message in the first of PATHS, an empty string in the others."""
    return {p: (message if i == 0 else "") for i, p in enumerate(paths)}


def emit(updated):
    json.dump({"hookSpecificOutput": {"hookEventName": "PostToolUse", "updatedToolOutput": updated}}, sys.stdout)
    sys.stdout.write("\n")


def check(leaves):
    """(count, kinds, paths of the matching leaves) for LEAVES; None when the layer is not enabled."""
    cfg = confidential.load_config()
    if not cfg.get("enabled"):
        return None
    entries = confidential.load_entries(cfg, warn=False)
    count, kinds, hit = 0, set(), []
    for path, text in leaves:
        n, k = confidential.check_text(text, entries, cfg["_detectors"], cfg["visible_kinds"])
        if n:
            count, hit = count + n, hit + [path]
            kinds.update(k)
    return count, sorted(kinds), hit


def main():
    try:
        event = json.load(sys.stdin)
        response = event["tool_response"] if event.get("hook_event_name", "PostToolUse") == "PostToolUse" else None
        leaves = list(text_leaves(response))
    except Exception:  # no event, or none we understand: the shape of the output is unknown
        print("confidential output filter could not read the tool event; this output was NOT checked",
              file=sys.stderr)
        return 2
    if not leaves:
        return 0  # nothing textual to check (this also skips loading the store for an empty result)
    try:
        result = check(leaves)
        if result is None:
            return 0
        count, kinds, hit = result
        if not count:
            return 0
        emit(rewrite(response, replacements_for(
            hit, f"BLOCKED: {count} matches (kinds: {', '.join(kinds)}). {HINT}")))
        return 0
    except Exception as err:  # fail closed: withhold every text field; never name the content
        try:
            emit(rewrite(response, replacements_for(
                [p for p, _ in leaves], f"BLOCKED: output not checked ({type(err).__name__}). {HINT}")))
            return 0
        except Exception:
            print("confidential output filter failed; this output was NOT checked", file=sys.stderr)
            return 2


if __name__ == "__main__":
    sys.exit(main())
