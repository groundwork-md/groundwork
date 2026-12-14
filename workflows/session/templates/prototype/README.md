---
title: "Template: a clickable prototype with an assumption list for the owner to mark"
type: "template"
category: "session"
---

# Prototype template

The starting point for step 1c of `workflows/session/start-new-project.md`: one self-contained HTML
page with a phone frame on the left and a review panel on the right.

**What it already does.** A router with one stack per tab, a flow layer above the tabs and one sheet
above that; the tab bar only on screens of kind `tab` or `hub`; a panel that names the screen in view,
its kind and whether the tab bar shows; and an assumption list the owner marks fits, partly or wrong,
with a note, then copies back as a Markdown table. Marks are kept in the browser's local storage where
it allows that, and in memory where it does not (a page opened from a `data:` address).

**What to replace.** The token block with the project's generated token CSS; `TABS`, `SCREENS`,
`FLOWS` and `SHEETS` with the area's screens, keeping the IDs of `05-interface/navigation.json`; the
demo data, marked as demo in the copy; and `AS`, the list of every choice the spec, the references and
the owner's words left open. A conflict with a requirement names that requirement in the fourth field.

**Checks before showing it.** Open it in a browser and read the console: a script error leaves the
phone blank. Walk every path by hand or by script, including each flow to its end and back to the
screen that opened it. Avoid global names the browser already owns, such as `top`, `name` and `status`.
