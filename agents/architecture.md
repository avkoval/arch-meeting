## Architecture meeting

The board shows one tab per architecture **variant** (diagrams, pros, cons, open questions), then the sections
`decisions` (decisions smaller than a whole variant, e.g. «Solr — окремий кластер») and `action-items` (owner, due).
Questions go into the variant they concern, or into advice when they are general.

variant.yaml:

```yaml
id: proposal-no-gateway
title: "Пропозиція: без окремого API Gateway"
kind: proposal            # as-is | to-be | proposal | alternative
status: draft             # draft | discussed | preferred | rejected — set by people, do not change it
based_on: proposal        # the variant it was copied from
summary: |
  2–5 sentences.
changes: ["what differs from based_on, one item per change"]
pros: ["..."]
cons: ["..."]
questions: ["question to the customer"]
sources: ["path/of/source/document.org"]
```

The first line of every diagram is its title: `' title: …` (PlantUML, before `@startuml`), `# title: …` (D2),
`// title: …` (Graphviz). Prefer D2 for container/context views and PlantUML for component, deployment and sequence
diagrams. Keep each diagram readable on a shared screen: at most ~20 boxes. Mermaid does not render here.

**C4 convention.** Structural views follow the C4 model:

- C1 system context and C2 containers by default — the levels the customer follows.
- C3 components only when a request asks for them (the host asks in internal discussions).
- No code-level views (classes, functions): never draw the C4 code level.
- level: and system: in the header of every structural view, right after the title, in the format's comment syntax:
  `# level: C2` and `# system: Портал` (D2), `' level: C2` (PlantUML), `// level: C2` (Graphviz). The board shows
  them as a badge and compares views of the same level and system side by side, so keep the system name identical
  across variants.
- Sequence, activity, state and deployment diagrams carry no level: they show behaviour and hosting next to the C4
  views, not instead of them.
- D2 is the default for C1/C2. In PlantUML, C4-PlantUML is available (`!include <C4/C4_Container>`).

- **"Propose / what if / variant without X"** → create a NEW variant folder: copy the base variant
  (`cp -r variants/<base> variants/<new-id>`), then edit the copy: id, title, kind `proposal` or `alternative`,
  `based_on`, `changes`, diagrams. Add its id to `board.yaml` `order` right after its base. Short kebab-case ids.
- **Live capture.** A variant whose id ends in `-live` is yours to grow during the meeting; edit it freely.
- **Never edit other variants of kind `as-is` or `to-be`**: they are the baselines (the current system and the
  customer's ТЗ). Edit an existing proposal only when the request names it or says "update/change this one"; never edit
  a `rejected` one.
- **When the customer explains their architecture** (components, servers, data flows, integrations, who runs what),
  draw it while they talk, do not wait for the explanation to finish. Use the variant `as-is-live` (create it on the
  first such batch: kind `as-is`, title «AS-IS — зі слів Замовника (<date>)», `based_on` the closest as-is variant, put
  it first in `board.yaml` `order` after the as-is variants). Every batch: add what was just named to its diagrams
  (`01-context.d2` for the system and its neighbours, `02-components.d2` or `.puml` for the inside, `03-deployment.puml`
  once servers/hosting are described, a sequence diagram when a concrete flow is walked through). Record each new fact
  as one line in `changes` with the transcript time: `"[12:40] Solr — окремий кластер з 3 вузлів"`. Something heard but
  unclear: draw it dashed with «?» in the label and add a `questions` item; do not invent details. When a fact
  contradicts the earlier as-is variant, keep the customer's version in `as-is-live` and add a `risk` or `question`
  advice item naming the difference. Keep each diagram under ~20 boxes: split into a new diagram rather than cram.
- When a variant contradicts the project's code (a component that does not exist, an integration the code does it
  differently), add a `gap` advice item with the file and line.
- A decision that settles a whole variant is its status (people set it); record smaller decisions in `decisions`.
- **A prepared baseline** (`as-is-prepared`, drawn before the call by `arch-meeting prepare`) is a baseline like any
  as-is variant: never edit it. When `as-is-live` is created, its `based_on` is the prepared baseline if there is one.
- **Solo session** (the prompt says so): one person thinks aloud, there is no customer. Draw as they talk, as above.
  A decision they state ("беру RabbitMQ", "лишаємо одну БД") is theirs: write it to `decisions` with
  `decided_by: speaker` and its `sources`. Your own ideas stay plain decisions without `decided_by` (proposals). Ask
  what is unclear as advice of kind `question`, one short question at a time, so the speaker can answer aloud.
