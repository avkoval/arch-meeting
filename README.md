# arch-meeting

**New here? Start with [GUIDE.md](GUIDE.md)** — project setup, index, connecting code, running a meeting.

A live board for meetings with a customer or the team: architecture discussions, general meetings, dailies, feature
discussions, demos, estimations and incident reviews. The meeting type picks the board's sections and the agent's
instructions; the agent knows the project (documents, code, open tickets) from a short index and flags where what is
said contradicts them. For architecture discussions: Each architecture **variant** gets its own tab: AS-IS, TO-BE
per the requirements, our proposal, and alternatives. Diagrams in PlantUML, D2, Graphviz or draw.io are rendered locally
(the `diagrams.py` from [em-browser](https://github.com/avkoval/em-browser)). During the meeting, an AI agent
([Claude Code](https://claude.com/claude-code) headless) follows the conversation through
[voice-to-clip](https://github.com/avkoval/voice-to-clip) and the typed requests. It proposes new variants as separate folders and writes advice for the
discussion. Every change in the workspace appears on all open pages at once (Datastar SSE).

Event model of the tool: `model/event-model.yaml` (browse with `em-browser model/event-model.yaml --open`). The
[justfile](justfile) wraps the common commands: `just review --open` starts the em-browser live reviewer on the first
unfinished review, `just model`, `just model-check` and `just test`.

## Install

```sh
git clone https://github.com/avkoval/arch-meeting.git
cd arch-meeting
uv tool install --editable .
```

The tools needed on `PATH`:

- `plantuml`, `d2`, `dot` (Graphviz), `drawio` — diagram renderers, as for em-browser;
- `claude` — [Claude Code](https://claude.com/claude-code), for the agent (`--no-agent` starts the board without
  starting the agent process);
- `voice-to-clip` — for following a live meeting (typed requests and `arch-meeting hear` work without it);
- `xdotool` and ImageMagick (`import`) — for screenshots of the call window on Linux X11 (`capture.command` in the project
  settings names another tool, e.g. `maim -i {window} {file}`);
- the browser extension in `extension/` — only for sending items to the Google Meet chat ([GUIDE.md 2.6](GUIDE.md#26-optional-send-items-to-the-google-meet-chat)).

The board's interface and the agent's quick requests are in Ukrainian.

## Use

```sh
arch-meeting setup ~/dev/project [--agent]  # draft .arch-meeting-settings.yaml for a project (once)
arch-meeting setup ~/dev/project --check [--clone]   # prove folders and tracker; clone code missing here
arch-meeting index ~/dev/project            # PROJECT/.arch-meeting/index.md, given to every agent run
arch-meeting home  ~/meetings --tag architecture --tag lms   # once: the meetings home and its fixed tag list
arch-meeting new   ~/meetings/daily --type daily --project ~/dev/project   # a series per topic; a new dated meeting
arch-meeting new   ~/meetings/daily --serve --open   # the next meeting: settings from the previous one, clean board
arch-meeting new   ~/meetings/acme-arch --adopt      # a folder used for several meetings becomes a series
arch-meeting serve ~/meetings/daily                 # a series folder: its latest meeting
arch-meeting init  ~/meetings/arch          # empty workspace (if there is none yet)
arch-meeting init  WS --type daily --project ~/dev/project   # types: architecture generic daily feature demo estimate incident
arch-meeting check ~/meetings/arch          # render every diagram, list the errors
arch-meeting serve ~/meetings/arch --open   # http://127.0.0.1:8790/
arch-meeting serve WS --model opus                   # agent model (default sonnet, or ARCH_MEETING_MODEL)
arch-meeting serve WS --provider codex              # the agent for this meeting: claude (default) or codex
arch-meeting init WS --language en --solo          # an English meeting; solo: one person thinking aloud
arch-meeting prepare WS                             # before the call: draw the AS-IS from the project index
arch-meeting serve WS --source ~/docs/project --source ~/other/docs   # read-only folders for the agent
arch-meeting serve WS --project ~/dev/project       # default: board.yaml `project`, else the nearest parent with settings
arch-meeting ask WS "запропонуй варіант без брокера" --tab proposal  # request from the terminal
arch-meeting export WS -o review.html                # one static HTML page for the customer (see below)
arch-meeting export WS --skip as-is-live --include-rejected --sources
arch-meeting export WS --bundle                     # a ZIP: the page plus the editable diagram sources
```

## Export for the customer

`arch-meeting export` (or **⇩ Експорт HTML** on the board) writes one self-contained HTML file that works offline. It
contains the variants with their summaries, changes, diagrams (inline SVG, with the same zoom: W/H/P, arrows), pros, cons
and numbered questions (`5.2` = question 2 of variant 5). It leaves out everything from the meeting room: advice, the
log, the transcript, agent controls, diagram sources and (unless `--sources`) the source-document paths. Variants marked
rejected are left out unless `--include-rejected` or named in `--only`.

The reader writes remarks under each variant and in a general field. They are kept in that browser, and **⇩ Завантажити
зауваження** saves them as one Markdown file to send back. **Друк / PDF** prints one variant per page.

`board.yaml` may set `export_title`, `export_subtitle` and `export_intro` (a paragraph above the catalogue). Read the
file before sending it: the export shows exactly what the variants say.

On the page:

- **Tabs** are the variants; `#id` in the URL opens a specific one. The **Порівняння** button shows two variants side by
  side (TO-BE vs the open tab by default). A click on a diagram opens it full screen. The keys there follow Emacs
  pdf-view: `W` fit width, `H` fit height, `P` whole diagram, `2`/`3` ×2/×3, `+`/`-` zoom. Arrows and PageUp/PageDown
  scroll, Esc closes, the mouse drags.
- **Статус** of a variant (чернетка / обговорено / обрано / відхилено) is written to its `variant.yaml`.
- **Three processes.** The board (`serve`), the agent and listening run apart and talk only through the workspace
  files: listening appends to `transcript.md`, the board appends typed requests to `requests.jsonl`, the agent reads both
  from where it stopped (`processed_until` in `.arch-meeting/agent.yaml`). Restarting the board stops neither the agent
  nor listening; a new board finds them by their pid files in `.arch-meeting/`. `serve` starts the agent when none runs.
- **Слухати поточний запис** (`arch-meeting listen WS --attach`) follows the recording voice-to-clip already makes — from
  the line this workspace stopped at, or from the first line of a recording new to it. **Записувати і слухати**
  (`--record`) starts a new `voice-to-clip --meeting` recording. **Не слухати** (`--stop`) leaves the recording running;
  **Зупинити запис** (`--stop --stop-recording`) ends it too. `arch-meeting listen WS --status` shows the state.
- **Чат Meet** (off by default) sends an advice item, a section item or a diagram to the chat of the Google Meet call: «Надіслати в Meet»
  shows the exact text to edit first, then the item shows «у чаті 10:31». **Автоматично** sends new items of the kinds you
  choose, marked «[асистент]», after 10 seconds in which you can stop them. The browser extension in `extension/` types it in
  the host's own tab, in both of Meet's chats; it talks only to the board on this computer. Setup and rules:
  [GUIDE.md 2.6](GUIDE.md#26-optional-send-items-to-the-google-meet-chat).
- **Екран зустрічі** keeps screenshots of the call window, where shared screens and drawings show up. **Вибрати вікно**
  (`arch-meeting capture WS --choose`), then a click on the Meet / Slack / Teams / Zoom window, kept in
  `.arch-meeting/capture.yaml`. **Знімок** (`--shot`) takes one frame; **Стежити за вікном** (`--start [--every 5]`)
  starts the capture process, which takes a shot every 5 s (`capture.every_s` in the settings) and keeps it only when the
  window changed; while someone draws, the last frame is replaced until the window has been still for 6 s. **Не
  стежити** (`--stop`) ends it; a closed window ends it too. Frames: `screens/` and `screens.jsonl` of the workspace,
  private like the transcript: never on the stage, in the export or in the source bundle. The panel shows the latest
  ones as thumbnails; ✕ deletes a frame (its references then read «s-6 (видалено)»).
- **The agent sees the screen.** Each run gets the new stable frames once: the newest two as images scaled to 1600 px
  (Claude reads `.arch-meeting/frames/s-N.png`, Codex gets them with `--image`), older ones by name. A new frame starts
  a run even when nobody speaks; the agent draws what it sees and cites the frame (`s-6`) in `sources`.
- **The agent** works with or without listening: without it, it answers the typed requests only. **Запустити агента** /
  **Зупинити агента** (`arch-meeting agent WS --start | --stop`) start and stop its process; a run in progress is
  stopped and its items stay in the inbox. **Пауза** (`--pause` / `--resume`) keeps the process but starts no runs; the
  pause holds across a restart. An agent started later catches up on the lines heard meanwhile. Logs:
  `.arch-meeting/agent.log`, `.arch-meeting/listen.log`.
- New lines go to the agent in batches: after a pause in the talk or after a number of lines (**Авто**), or right away
  with **Обробити розмову зараз**. The pause (1–60 s, default 12) and the line count (1–30, default 10) are set under the
  agent's buttons and kept in `.arch-meeting/agent.yaml`.
- **☰ Агент** or the `A` key (outside text fields) hides and shows the agent panel, e.g. before sharing the screen. The
  browser remembers the choice, so a reload keeps the panel hidden.
- Several followers can read one recording: `voice-to-clip meeting tail --since N` only reads, and each board keeps its
  own cursor in `.arch-meeting/listen.yaml`. Two boards on different ports (`--port`) can follow the same call.
- **Запит агенту** (Ctrl+Enter) takes the open tab, or both compared variants, as context. The quick buttons insert
  typical requests.
- **When the customer explains their architecture**, the agent draws it as they talk into the `as-is-live` tab
  (AS-IS — зі слів Замовника): each fact goes into `changes` with its transcript time, unclear parts are drawn dashed
  with «?» and added to the questions. `arch-meeting hear "[10:02] Them: …"` feeds lines by hand (a test, or the
  fallback when voice-to-clip fails).
- The agent keeps one Claude session for the meeting (in `.arch-meeting/agent.yaml`), so it remembers what was said.
  **Нова сесія** resets it; past `agent.max_context_k` (300k tokens) the runner starts a new session itself, to keep
  the cost of each run down.
- **Claude Code or Codex.** The panel switch «Claude | Codex», `serve --provider` or `agent.provider` in the project
  settings choose the agent; the runner never switches by itself when one fails. Each keeps its own session. Codex
  runs in its `workspace-write` sandbox (writes only in the workspace, no network, so no tracker), with its own
  configured model (`agent.codex_model` to override); its runs are counted in tokens, not dollars.
- **Project rules for the agent.** `agent.instructions: meetings/AGENTS.md` in the project settings gives that file to
  every agent call of the project's meetings, after the built-in instructions (both providers, both lanes, the second
  opinion, `prepare`); `agent.forbidden_terms: [Acme Delivery, Northwind]` makes `arch-meeting check` warn where such a
  name stands on the board. `arch-meeting setup PROJECT --check` reports a missing file.
- **Codex-only projects.** `agent.provider: codex` in the project settings keeps Claude away from the project
  entirely, for closed-source code where Claude is not allowed: the panel offers no switch to Claude, the second
  opinion comes from Codex, `arch-meeting index` summarises with Codex, and `arch-meeting setup --provider codex`
  asks Codex and skips `claude mcp list`. An MCP tracker needs Claude, so such a project reads its tickets with
  `gh` / `glab` / `jira` (`access: cli`); otherwise the index is built without tickets and says so.
- **Meeting language.** «Мова зустрічі uk | en» on the panel (or `init --language en`): new recordings, everything
  the agent writes, and the export, the confirmed-decisions page and `/stage` follow it; the board's own interface
  stays Ukrainian. Attaching to a recording keeps the recording's own language.
- **Solo («Один, вголос»).** An architecture meeting for one person thinking aloud: «Думати вголос» records the
  microphone only, decisions the speaker states are labelled «рішення автора», the agent asks questions in the advice.
- **Prepared baseline.** `arch-meeting prepare WS` asks the agent once, before the call, to draw the AS-IS (C1, C2)
  from the project index as the variant `as-is-prepared`, with a source on every element; a repeat adds
  `as-is-prepared-2`. The customer's corrections during the meeting go to `as-is-live`.
- **Source bundle.** `export --bundle` lists every file and every comment or local path in the diagram sources:
  review them before sending.
- **Two lanes (a trial, off by default).** «Лінії — одна | дві» on the panel: a fast model (haiku, 30 s deadline)
  draws `as-is-live` and section items, a deeper one (opus) writes advice and proposals; each works in its own copy
  of the workspace and one writer moves finished edits in, never over a file someone changed meanwhile. «подумати»
  sends a request to the deeper lane. Measured on the grading fixture it was slower and dearer than one lane, so one
  lane stays the default; `arch-meeting grade FIXTURE --lanes two` measures it again.
- **Друга думка** next to «Надіслати» asks the other agent (or, without it, Claude with a stronger model —
  `agent.second_opinion`) to read the open variant once; up to five findings appear in the advice.

- **Your own session instead of the headless agent:** `claude mcp add --transport http arch-meeting
  http://127.0.0.1:8790/mcp`, then ask Claude Code to follow the board (`inbox_next` → act → `mark_handled`). While it is
  attached the headless agent waits; **Відключити** in the panel gives the inbox back. Details in [GUIDE.md](GUIDE.md).

The agent's instructions are in [AGENTS.md](AGENTS.md) (common) and [agents/](agents/) (one file per meeting type). The service files are in
`WS/.arch-meeting/`: `last-prompt.txt` and `last-run.json` hold the last run, for diagnostics.

## Workspace

```
board.yaml                    # title, subtitle, type, project, order: [ids]
sections/<id>.yaml            # board sections of the meeting type, oldest first
advice.yaml                   # advice, newest first
variants/<id>/variant.yaml    # title, kind (as-is|to-be|proposal|alternative), status, summary, changes, pros, cons, questions, sources
variants/<id>/NN-*.puml|.d2|.dot|.drawio   # diagrams; the first line is a "title: …" comment
transcript.md                 # written by the listening process
requests.jsonl log.jsonl      # written by the board
```

You can edit the files by hand (Emacs) during the meeting; the page updates by itself.

## License

MIT — see [LICENSE](LICENSE). `arch_meeting_ui/static/datastar.js` is [Datastar](https://data-star.dev), MIT, see
`arch_meeting_ui/static/datastar.LICENSE.md`.
