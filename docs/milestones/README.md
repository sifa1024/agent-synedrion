# Milestone docs

Every milestone (docs/roadmap.md) ships one file here, named `M<n>-<short-name>.md`, written so the maintainer can learn the change by reading it before reading the code.

## Template

```markdown
# M<n>: <title>

## Goal
One or two sentences: what works now that did not before.

## Picture it first
A Mermaid sequence diagram of the main flow added in this milestone.

## What changed
| File | Why it exists |
|---|---|

## Why this way
Decisions made, alternatives rejected, links to ADRs.

## Try it
Exact commands, and what you should see.

## Tests that show it
Each test name and the behaviour it proves.

## Read in this order
The 3–5 files to read first, in order, with one line each on what to look for.
```
