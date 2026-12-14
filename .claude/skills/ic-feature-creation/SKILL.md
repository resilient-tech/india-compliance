---
name: ic-feature-creation
description: How a feature is built in india_compliance, from where a change goes to how the form reads and how it is tested. Use before you add or change behaviour, a custom field, a client script, a return section, or an e-invoice or e-waybill change.
---

# Building a feature

**Extend ERPNext, never fork it, and put each change where its kind already
lives.** `hooks.py` is the wiring index: read it first.

## Rules

1. **Extend, don't fork.** Change ERPNext or Frappe through a hook or an
   override in `gst_india/overrides/`. Never edit another app.
2. **Put a change where its kind already lives**, so every caller gets it. Read
   that code before you add to it, and reuse what's there.
3. **Work a rule out once.** Store it as a field, a property or a constant, read
   it everywhere, and delete what it replaces, in Python and JS.
4. **The server decides.** Every check the form makes, the server makes too.
5. **A schema change ships its patch.** A custom field or property setter bumps
   its numbered patch in `patches.txt`, or existing sites never get it.
6. **The form follows the user's work.** Fields go in fill order, and the first
   section holds only what the user acts on. Workflow unknown? Ask before you
   lay out the form.
7. **One test walks the user's workflow** end to end, and a later bug adds a
   case to it. Never hit a real API.
8. **A feature users see ships its docs** in india-compliance-docs.

## Check

Read your diff as the reviewer: each change sits where its kind lives, nothing
it replaced is left, and the test fails without it.
