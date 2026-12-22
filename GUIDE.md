# arch-meeting — getting started

This guide takes you from nothing to a running meeting: set up a project once, then start a board for each meeting.
The command reference is in [README.md](README.md); the agent's own instructions are in [AGENTS.md](AGENTS.md) and
[agents/](agents/).

## What it does, in short

You run a small local web server (the **board**) and open it in the browser. While you talk, voice-to-clip transcribes
the call; the board hands new lines to an AI agent (Claude Code, running headless in the background). The agent knows
your project — documents, code, open tickets — from a short **index**, and writes into the board as people speak:

- **sections** (tabs) for the meeting type: decisions, action items, blockers, acceptance criteria, defects, …;
  these are fine to show the customer;
- **advice** in the right-hand **agent panel**: risks, arguments, questions to ask now, and **gaps** — where what is
  said contradicts the documents, the code or the tickets, always with the file/line or ticket as evidence. The panel
  is for your side only; press `A` to hide it before you share the screen.

Architecture meetings also get **variants**: one tab per architecture option with diagrams (as in earlier versions).

## 0. Install (once per computer)

```sh
git clone https://github.com/avkoval/arch-meeting.git
cd arch-meeting
uv tool install --editable .
```

On `PATH` you need:

| Tool | For | Needed when |
|---|---|---|
| `claude` ([Claude Code](https://claude.com/claude-code)), logged in | the agent, document summaries in the index | always (without it the board works, the agent does not) |
| [`voice-to-clip`](https://github.com/avkoval/voice-to-clip) | transcribing the call | following a live call |
| `xdotool`, ImageMagick (`import`) | screenshots of the call window | capturing shared screens on Linux X11 |
| `glab` / `gh` / `jira`, logged in | reading tickets | the project's tracker is GitLab / GitHub / Jira and you use the CLI |
| `plantuml`, `d2`, `dot`, `drawio` | diagrams | architecture meetings |
| `pandoc` | reading `.docx` documents into the index | the project has `.docx` |

Check the tracker login once: `glab auth status`, `gh auth status`, or `jira me`. For YouTrack (or a tracker without a
CLI) the agent uses an MCP server instead; see `claude mcp list` for the names of the servers you have.

## 1. Set up a project (once per project)

A **project** is the repository the meetings are about. Its settings live in the repository root as
`.arch-meeting-settings.yaml` and are committed, so the whole team shares them. They never contain tokens or passwords:
the tracker is reached through the tool's own login.

### 1.1 Draft the settings

```sh
arch-meeting setup ~/dev/my-project            # scan only (10–20 s)
arch-meeting setup ~/dev/my-project --agent    # plus a headless agent that reads README/CLAUDE.md (1–3 min)
```

The setup looks at the git remote (GitLab / GitHub), ticket ids in commit messages (`ACP-41` → YouTrack or Jira), which
CLIs are installed and logged in, which MCP servers you have, and which folders hold documents. It writes a draft with
comments: `# ПЕРЕВІРТЕ` marks a guess to confirm, `# ? …` a question it could not answer. An existing settings file is
never overwritten; the new draft goes next to it as `.arch-meeting-settings.yaml.new`. It also adds
`.arch-meeting-settings.local.yaml` to the project's `.gitignore`.

### 1.2 Review the file

```yaml
project: acme-portal
default_type: feature          # architecture | generic | daily | feature | demo | estimate | incident
docs: [docs, plan]             # folders with requirements (ТЗ), estimates, decisions: .org .md .txt .rst .adoc .docx
code:
  - {name: portal, path: .}                                              # this repository
  - {name: backend, path: ../acme-backend, repo: "git@gitlab.example.org:acme/backend.git"}   # code elsewhere
tracker:
  kind: gitlab                 # youtrack | gitlab | github | jira
  project: acme/portal           # GitLab/GitHub path, or the YouTrack/Jira project key
  access: cli                  # cli (glab, gh, jira) or mcp
  cli: glab
  # access: mcp
  # mcp_server: claude.ai YouTrack      # exactly as `claude mcp list` prints it
  # mcp_read_tools: [get_issue, search_issues]   # optional: which tools of the server the agent may use
index:
  max_kb: 30                   # the index goes into every agent run; keep it short
  exclude: ["**/node_modules", "*.pdf"]
agent:                         # optional
  provider: codex              # claude (default) or codex; codex: Claude is never called for this project
                               # (also in .arch-meeting-settings.local.yaml, for one computer only)
  max_context_k: 300           # a meeting session past 300k tokens is replaced by a new one (cost; default 300)
  instructions: meetings/AGENTS.md   # project rules for every agent run, e.g. how the parties are named on the board
  forbidden_terms: [Acme Delivery, Northwind]   # arch-meeting check warns where these stand on the board
```

Things to decide here:

- **`agent.instructions`** — a file inside the project with rules for the agent that hold for every meeting of this
  project, such as «for the customer the delivery side is one team: never name the companies». Every agent call gets
  it after the built-in instructions: Claude and Codex, both lanes, the second opinion, `prepare`, and an attached
  session on its first `inbox_next`. It is read for every run, so an edit counts at once; if the file goes missing, the runs stop until it is back. **`agent.forbidden_terms`** makes `arch-meeting check` (which the agent also runs after
  its edits) print `WARN advice.yaml:99: Northwind — not for the customer's screen` for sections, variants and advice;
  a warning, not an error.

- **`docs`** — every folder the agent should know. Root files such as `README.md` are not picked up unless you list
  `.` (that indexes every document in the repository, which may be too much). A folder can be a plain name or a
  **labelled group** that tells the agent how much weight its documents carry:

  ```yaml
  docs:
    - {path: customer-requirements, label: "Вимоги Замовника", priority: 1}   # 1 = most authoritative
    - {path: other-docs,            label: "Наші документи",   priority: 3}
    - meetings                     # plain name: label = folder name, after every labelled group
  ```

  The index gets one section per label, most authoritative first. When it is over `index.max_kb`, the lowest-priority
  groups are cut to titles and headings first, so the customer's requirements stay in full.
- **`index.exclude`** — gitignore-like patterns: `*` stays inside one folder name, `**/` spans any number of folders,
  a pattern without `/` matches a name anywhere (`*.pdf`, `node_modules`). `setup --check` fails when a pattern would
  leave nothing to index.
- **`default_type`** — the type a new meeting of this project starts with.
- **`tracker`** — when both a CLI and an MCP server are possible, prefer the one that already works without a login.

### 1.3 Where the code is ("connect the code")

The agent reads code to find what a decision would break. Three cases:

1. **The code is in this repository** — `{name: portal, path: .}`. Nothing else to do.
2. **The code is in another folder on your computer** — add an entry with a `name` and a relative or absolute `path`.
   Paths differ between colleagues, so put *your* path into the git-ignored local file instead of changing the shared
   settings:

   ```yaml
   # .arch-meeting-settings.local.yaml (next to the settings, not committed)
   code:
     backend: ~/work/acme/backend
   ```

3. **The code is not on your computer** — give the entry a `repo` address and let the tool clone it for the meetings:

   ```sh
   arch-meeting setup ~/dev/my-project --check --clone
   ```

   The clone goes to `PROJECT/.arch-meeting/repos/<name>` (shallow, read-only use). `arch-meeting index` pulls it before
   each build. Your own working checkouts are never pulled or changed: the agent sees them exactly as they are, including
   your branch and uncommitted work.

The agent can **read** everything listed in `docs` and `code`, and **cannot edit** any of it: its only writes are in the
meeting workspace.

### 1.4 Check the settings

```sh
arch-meeting setup ~/dev/my-project --check
```

It reports every code folder and where its path came from, reads the open tickets through the configured access, and
fails with the reason when something is wrong (a missing folder, `glab: not authenticated (glab auth login)`, a token
in the file). Fix and run again until it prints `ok`.

### 1.5 Build the index

```sh
arch-meeting index ~/dev/my-project
```

This writes `PROJECT/.arch-meeting/index.md` (git-ignored, it may contain ticket text): one line per document
(summarised by a small model), its headings, the code modules, and the open tickets. The first build takes about 10 s
per 10 documents; later builds summarise only the documents that changed. `--no-summaries` skips the model and uses
titles and headings only.

Rebuild it before a meeting when documents or tickets changed — from the command line, or with **Оновити індекс** in the
agent panel. The panel shows the age of the index and warns when it is older than a day.

## 2. Run a meeting

### 2.1 Before the meeting (2 minutes)

```sh
arch-meeting home ~/meetings --tag architecture --tag lms        # once: the meetings home and its tag list
arch-meeting new  ~/meetings/daily --type daily --project ~/dev/my-project   # the first meeting of a topic
arch-meeting new  ~/meetings/daily --serve --open                # every next meeting of that topic
arch-meeting serve ~/meetings/daily                              # the latest meeting of the series
```

- **One series per topic, one workspace per meeting.** A series is a folder for one topic or direction (`daily`,
  `lms`, `dashboards`); `new` creates `~/meetings/daily/2026-12-16_10.00/` with a clean board. The first meeting needs
  `--type`; the next ones take the type, project, language, solo and participants from the previous meeting, and an
  option you give (`--language en`) becomes the series' default (`series.yaml`). `serve`, `export`, `agent` and the
  other commands accept the series folder and use its latest meeting.
- **A folder you already used for several meetings** (`~/meetings/acme-arch` with one board for everything) becomes a
  series with `arch-meeting new ~/meetings/acme-arch --adopt`: its content moves into its first dated meeting after
  you confirm the list of files; stop its agent and listening first.
- **The meetings home** (`arch-meeting home DIR --tag …`) keeps the fixed tag list; `--tag` on `new` must come from it.
  A series outside a home works without tags. The shared list of open items across series comes in the next release.
- A plain workspace still works: `arch-meeting init WS --type daily` and `serve WS`. Inside the project it finds the
  project by itself; anywhere else, add `--project ~/dev/my-project`.
- `--type` picks the board sections and the agent's instructions (table below). You can switch the type later in the
  drop-down at the top of the board; items already written stay.
- `serve` prints the project, the tracker tools the agent may use, and the MCP address for attaching your own session.
  Options: `--model opus` (default `sonnet`), `--port 8791`, `--no-agent` (do not start the agent process), `--source DIR` (extra read-only
  folders).

In the agent panel, check the **Проєкт** card: the tracker without an error and a fresh index.

### 2.2 Meeting types

| Type | Sections on the board | The agent pays attention to |
|---|---|---|
| architecture | variants, decisions, action items | drawing what the customer describes, alternatives, contradictions with the code |
| generic | agenda, decisions, action items, risks, open questions | settled decisions, owners and dates |
| daily | people, blockers, tickets, action items | every ticket named is checked against the tracker; "said closed, tracker in review" is flagged |
| feature | acceptance criteria, open questions, gaps, code constraints, proposed tickets, decisions | what the current code allows, contradictions with the ТЗ, existing tickets |
| demo | remarks, accepted, defects, action items | defect vs change request (against the requirements) |
| estimate | scope, assumptions, out of scope, risks, open questions | every scope item traced to a requirement; no money |
| incident | timeline, impact, causes, actions | facts in order; causes checked against code and configuration |

### 2.3 During the meeting

- **Start listening.** **Записувати і слухати** starts `voice-to-clip --meeting` and follows it; if you already started
  the recording yourself, use **Слухати поточний запис**. "Me" is your microphone, "Them" is the call's audio. The same
  from a terminal: `arch-meeting listen WS --record | --attach | --stop | --status`.
- **Capture the call window.** In **Екран зустрічі**, **Вибрати вікно** and click the call's window once. **Знімок**
  takes one screenshot; **Стежити за вікном** takes one every 5 s and keeps only those where the window changed;
  **Не стежити** stops. The same from a terminal: `arch-meeting capture WS --choose | --shot | --start | --stop |
  --status`. Frames stay in `screens/` of the workspace; they are not on the customer stage or in the export. The
  latest ones show as thumbnails under the buttons; ✕ deletes one. The agent gets each new stable frame once (the
  newest two as images), draws what it shows and cites it as `s-N` in the item's sources («екран 10:03:12»).
- **Send an item to the Meet chat.** Optional and off by default: **Надіслати в Meet** on an advice or section item puts
  it into the chat of the Google Meet call. Setup and rules: [2.6](#26-optional-send-items-to-the-google-meet-chat).
- **The agent and listening are separate processes.** Restarting the board (Ctrl-C, `serve` again) does not stop them;
  the panel shows them again. The agent can run without listening (typed requests only), and listening without the
  agent (lines wait in `transcript.md`; the agent catches up when started). `arch-meeting agent WS --start | --stop |
  --pause | --resume | --status`.
- **How fast the agent reacts.** Lines go to the agent after a pause in the talk or after a number of lines, whichever
  comes first (**Пауза** slider and **або рядків** under the agent's buttons). Each type has a default (daily 4 s / 3
  lines, architecture 12 s / 10); once you move the slider, your value stays. A run itself takes 20–60 s; lines that
  arrive meanwhile wait for the next run. **Обробити розмову зараз** sends the waiting lines at once.
- **Ask the agent.** Type into **Запит агенту** (Ctrl+Enter); the open tab is the context. The buttons under it insert
  typical requests for the meeting type. Answers appear in the advice list.
- **Sections.** Items appear at the end of each tab with the transcript time. Mark them **виконано** or **знято**
  (dropped: struck through, left out of the export). Only you mark items; the agent only adds them. You can also edit
  `sections/*.yaml` by hand; the board reloads.
- **Gaps** (розбіжність, red) in the advice list are the reason the agent is there: the evidence link opens the file at
  the line.
- **Screen sharing.** Press `A` (or **☰ Агент**) to hide the panel before you share; the browser remembers it. The tabs
  and sections are safe to show; advice, the log and the transcript are not.
- **Pause / stop.** **Пауза** stops the agent from starting new runs, **Перервати** stops the current run, **Нова сесія**
  makes the next run forget the earlier conversation.
- **Cost.** Every run resends the whole session, so a long meeting gets more expensive with every run. When the session
  passes `agent.max_context_k` (300k tokens by default) the runner closes it after the run; the next run starts a new
  session that reads the transcript and the board files when it needs the earlier part. The log says when this
  happens. A session that has filled the model's context window ("Prompt is too long") is replaced the same way, and
  after any other failed run the next try waits 10 s, 20 s, … up to 5 minutes.

### 2.4 Two purposes, one call

One recording can feed several boards: each keeps its own place in the transcript. Start a second workspace on another
port — for example an architecture board and a feature board for the same call:

```sh
arch-meeting serve ~/dev/my-project/meetings/2026-12-08-arch    --port 8790
arch-meeting serve ~/dev/my-project/meetings/2026-12-08-feature --port 8791
```

Press **Слухати поточний запис** on each.

### 2.5 Optional: use your own Claude Code session instead of the headless agent

When you want to steer the agent yourself (ask follow-ups, look at its reasoning), attach an interactive session. Once:

```sh
claude mcp add --transport http arch-meeting http://127.0.0.1:8790/mcp
```

Then, in Claude Code started in the meeting workspace (or anywhere), ask it to follow the board, for example: *"Follow
the arch-meeting board: read board_state and the instruction files it names, then loop: inbox_next with wait 30, act on
the lines and requests, give advice and add section items, mark handled requests."*

While a session is attached, the headless agent does not start; the panel shows **Підключена сесія … Відключити**. When
the session calls `detach`, or after 10 minutes without calls, the headless agent takes over again and gets back the
requests the session did not handle. **If attaching is refused** ("session … is attached") — for example after Claude
Code was restarted — press **Відключити** in the panel and connect again.

### 2.6 Optional: send items to the Google Meet chat

A question the agent raised, a decision or an action item can go into the chat of the call with one button, so everyone
has it in writing. Google offers no way for a program to write there, so a small browser extension from this repository
types the message in your own Meet tab, under your name.

**Set up once per browser** (Vivaldi, Chrome, Chromium or another Chromium browser):

1. Open `vivaldi://extensions` (or `chrome://extensions`), turn on developer mode, choose **Load unpacked** and pick the
   folder `extension/` of this repository. Keep the folder: the browser runs the extension from it.
2. Start a board, tick **Надсилання увімкнено** in the card **Чат Meet** of the agent panel, open **Код для розширення** and
   copy the code. One code serves every board on this computer.
3. Click the extension's icon, paste the code, set the board's port if it is not 8790, and press **Зберегти**.
4. Reload the Meet tab if it was already open.

**In every meeting:**

1. Tick **Надсилання увімкнено**; every new meeting starts with it off. Join the call. The card then shows the call's code,
   and the extension's popup says «Підключено».
2. Press **Надіслати в Meet** on an advice item, a decision, an action item or any other section item. A window shows
   exactly what will be sent. You can edit it; the item on the board does not change.
3. Press **Надіслати**. The item shows «у чаті 10:31», or the reason it was not sent.

**What is sent, and what is not:**

- The kind and the text: «Питання: …», «Рішення: …», «Доручення: … — Денис, до 29.12.2026». A decision you have not
  confirmed goes as «Пропозиція рішення». In an English meeting the labels are English.
- Never the evidence, the sources, file paths, the transcript or the author.
- A message with a term from `agent.forbidden_terms` ([1.2](#12-review-the-file)) is refused until you change the text.
  So is one longer than 4000 characters.
- Nothing goes by itself unless you switch that on (below), and nothing is sent twice by itself. An item already in the
  chat asks before it goes again.
  When the result is unclear, the item says «unknown: check the chat before sending again».
- Text you have started typing in the chat box is left alone; the message is not sent and the item says why.

**Automatic sending** is a second switch in the same card, **Автоматично**, also off in every new meeting. Tick it and choose
the kinds: start with questions («питання») and confirmed decisions («погоджені рішення»). Risks and gaps are written for
your side, so think twice before choosing them.

- Only items that appear after the switch, while the call is linked, are sent; what already stood on the board is not, and
  neither is an item the agent only rewrites. A decision goes once you press **Погоджено**.
- A message waits 10 seconds in the corner of the board, «Піде в чат Meet», with **Не надсилати** beside it. The corner is on
  the board's page, so keep that page in sight: a message you do not stop is sent.
- It starts with «[асистент]» («[assistant]» in an English meeting), so people know that you have not read it word for word.
- An item with a forbidden term, or a too long one, is held: the item says «затримано: …», and you can reword and send it
  with the button.
- Changing the kinds starts anew: everything on the board at that moment counts as old.

**Diagrams and screen frames** have the same button. The window shows the picture; a diagram goes as a PNG (2000 px on the
longer side) with its title, which you can edit.

- Only continuous chat takes pictures (see the table). In Meet's own chat the board says so and sends nothing.
- Google warns that people outside the organiser's organisation may not see a picture in the chat. For the customer, **На екран**
  with the shared `/stage` page is the sure way.
- A term from `agent.forbidden_terms` anywhere in the diagram's source stops it, not only in the title.
- A screen frame can show more than you meant (notifications, other windows): look at it before you press **Надіслати**.
- Pictures never go automatically.

**Two kinds of chat.** Meet uses one or the other, and the extension works with both:

| | In-call messages | Continuous chat |
|---|---|---|
| Usual for | a call started on the spot | a call from a Google Calendar event |
| How to tell | the panel is called «In-call messages» | «Meeting messages are synced with a Google Chat conversation» |
| Pictures | no | yes |
| After the call | the messages are gone | they **stay** in Google Chat for the internal guests of the invite |

**What the extension may do.** It talks only to the board on this computer (`127.0.0.1`), and only with the pairing code. The
browser lists access to `meet.google.com` and `chat.google.com`; on the second it works only where Google Chat stands inside
a Meet call, never in a Google Chat tab. It does not read out the chat: it only checks that your message appeared. The board
accepts messages for the chat only from its own page on this computer; the agent cannot send. What was sent is kept in
`.arch-meeting/meet.jsonl` of the workspace and is never on the stage or in the export.

**After an update of arch-meeting** (`git pull`), press the reload arrow of the extension on the extensions page and reload the
Meet tab. The files in `extension/chat.js` know Google's page by its labels in English and Ukrainian; when Google changes the
page, or Meet runs in another language, sending may stop with «chat box not found», and copying the text by hand still works.

Not there yet: a tested Firefox version.

## 3. After the meeting

```sh
arch-meeting export ~/dev/my-project/meetings/2026-12-08-daily -o daily-2026-12-08.html
arch-meeting export WS --skip code-constraints        # leave a section (or variant) out
```

Or **⇩ Експорт HTML** on the board. The page has the sections (dropped items left out) and, for architecture meetings,
the variants and diagrams. Advice, the log and the transcript are never exported. Read the page before you send it.

The workspace folder is the record of the meeting: `transcript.md`, `sections/`, `advice.yaml`, `log.jsonl`. Commit it
with the project if the team wants it there.

## Troubleshooting

| Symptom | What to do |
|---|---|
| Agent card shows an error | `.arch-meeting/last-prompt.txt` and `last-run.json` in the workspace hold the last run |
| Tracker line in the panel is red | `arch-meeting setup PROJECT --check` says why; usually a CLI login |
| Index "ще немає" / old | `arch-meeting index PROJECT` or **Оновити індекс** |
| No project card | the workspace is outside the project: `serve WS --project PROJECT` |
| `voice-to-clip не знайдено` | install voice-to-clip, or feed lines by hand: `arch-meeting hear "[10:02] Them: …"` |
| Attaching a session is refused | **Відключити** in the agent panel, then reconnect |
| **Чат Meet**: «Дзвінок не підключено» | click the extension's icon, it says why: «Невірний код», «Дошка не відповідає на порту …», «Надсилання на дошці вимкнено». No change after joining: reload the Meet tab |
| **Чат Meet**: «поле чату не знайдено» | open the chat panel in Meet; if it stays, reload the extension and the tab. The organiser may have closed the chat |
| **Чат Meet**: «розширення застаріле» | press the reload arrow of the extension on the extensions page, then reload the Meet tab |
| **Чат Meet**: the popup names another call | one board serves one call at a time: leave the other call, or close its tab and wait 15 s |
| A diagram shows as source text | `arch-meeting check WS` lists the errors |
