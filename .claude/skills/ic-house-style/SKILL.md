---
name: ic-house-style
description: How code reads in india_compliance, from plain words and short comments to honest functions and code that mirrors the source it carries out. Load before writing or changing any code, comment or name in this app.
---

# House style

**Code reads like the work it does: plain words, in the order the work
happens.**

## Rules

1. **Plain words, one word per thing.** A non-programmer could guess every name,
   and a thing has the same name everywhere. Booleans read as a question:
   `is_amended`.
2. **A function exists when 2 places call it, or its body is a job of its own.**
   Its name says the job. Otherwise, inline it.
3. **A file reads in the order the work happens**: data first, then the entry
   point, then its helpers in the order it calls them.
4. **Mirror the source.** Code that carries out a template, schema or API
   follows its order, uses its names and matches on them, never on positions.
   List every case, and name each gap with its reason.
5. **One home for each rule.** Outside keys live in `gst_returns/fields/`, and a
   report uses the same resolver as the code it reports on.
6. **Data over branches.** A new case is a row in a table that a shared step
   reads, not another `if`.

## Comments and docstrings

These are fixed:

- One line, only where the code can't say it: why, not what. Never restate the
  name, the line below or the error it raises.
- A function or test over about 12 lines marks its steps in 1 to 3 words, in
  order: `# validate`, `# queue`, `# write`.
- Law or spec behind the code, above the function or constant:
  `# Law: <provision>; Notfn <no>/<year>-CT dt DD.MM.YYYY, w.e.f. DD.MM.YYYY`.
  Circ for a circular, Adv for a GSTN advisory, and for an API the portal and
  version: `NIC e-invoice API v1.03`.
- A deliberate shortcut: `# ponytail: <the ceiling>, <the upgrade path>`.
- Docstrings: none by default, tests included. Write 1 line when the name can't
  carry a limit, a unit or a side effect.

## Words

Fixed too. Domain shorthand is fine (gstin, itc, b2b, cdnr, row, col); spell
everything else out: record, not rec.

| Say                         | Not       |
| --------------------------- | --------- |
| raw data, the portal's data | payload   |
| our row, the sync's row     | canonical |
| as it is                    | verbatim  |
| formatter                   | presenter |
| special case                | quirk     |
| totals                      | headline  |
| top-left cell               | anchor    |

## Check

Read the diff as a newcomer: each name says its job, each comment says a why,
and nothing it replaced is left.
