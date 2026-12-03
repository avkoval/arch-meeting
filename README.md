# arch-meeting

A live board for architecture discussions with a customer. Each architecture **variant** gets its own tab: AS-IS, TO-BE
per the requirements, our proposal, and alternatives. Diagrams in PlantUML, D2, Graphviz or draw.io are rendered locally
(the `diagrams.py` from [em-browser](https://github.com/avkoval/em-browser)). During the meeting, an AI agent
([Claude Code](https://claude.com/claude-code) headless) follows the conversation through
[voice-to-clip](https://github.com/avkoval/voice-to-clip) and the typed requests. It proposes new variants as separate folders and writes advice for the
discussion. Every change in the workspace appears on all open pages at once (Datastar SSE).

Event model of the tool: `model/event-model.yaml` (browse with `em-browser model/event-model.yaml --open`).

## Install

```sh
git clone https://github.com/avkoval/arch-meeting.git
cd arch-meeting
uv tool install --editable .
```

The tools needed on `PATH`:

- `plantuml`, `d2`, `dot` (Graphviz), `drawio` — diagram renderers, as for em-browser;
- `claude` — [Claude Code](https://claude.com/claude-code), for the agent (`--no-agent` starts the board with the agent
  paused);
- `voice-to-clip` — for following a live meeting (typed requests and `arch-meeting hear` work without it).

The board's interface and the agent's quick requests are in Ukrainian.

## Use

```sh
arch-meeting init  ~/meetings/arch          # empty workspace (if there is none yet)
arch-meeting check ~/meetings/arch          # render every diagram, list the errors
arch-meeting serve ~/meetings/arch --open   # http://127.0.0.1:8790/
arch-meeting serve WS --model opus                   # agent model (default sonnet, or ARCH_MEETING_MODEL)
arch-meeting serve WS --source ~/docs/project --source ~/other/docs   # read-only folders for the agent
arch-meeting ask WS "запропонуй варіант без брокера" --tab proposal  # request from the terminal
arch-meeting export WS -o review.html                # one static HTML page for the customer (see below)
arch-meeting export WS --skip as-is-live --include-rejected --sources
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
- **Слухати поточний запис** follows the meeting that voice-to-clip is already recording. **Записувати і слухати**
  starts `voice-to-clip --meeting` itself. The new lines go to the agent in batches: after 12 s of silence or after 10
  lines (**Авто**), or right away with **Обробити розмову зараз**.
- **Запит агенту** (Ctrl+Enter) takes the open tab, or both compared variants, as context. The quick buttons insert
  typical requests.
- **When the customer explains their architecture**, the agent draws it as they talk into the `as-is-live` tab
  (AS-IS — зі слів Замовника): each fact goes into `changes` with its transcript time, unclear parts are drawn dashed
  with «?» and added to the questions. `arch-meeting hear "[10:02] Them: …"` feeds lines by hand (a test, or the
  fallback when voice-to-clip fails).
- The agent keeps one Claude session for the whole server run, so it remembers the meeting. **Нова сесія** resets it.

The agent's instructions and the workspace format are in [AGENTS.md](AGENTS.md). The service files are in
`WS/.arch-meeting/`: `last-prompt.txt` and `last-run.json` hold the last run, for diagnostics.

## Workspace

```
board.yaml                    # title, subtitle, order: [ids]
advice.yaml                   # advice, newest first
variants/<id>/variant.yaml    # title, kind (as-is|to-be|proposal|alternative), status, summary, changes, pros, cons, questions, sources
variants/<id>/NN-*.puml|.d2|.dot|.drawio   # diagrams; the first line is a "title: …" comment
transcript.md requests.jsonl log.jsonl    # written by the board
```

You can edit the files by hand (Emacs) during the meeting; the page updates by itself.

## License

MIT — see [LICENSE](LICENSE). `arch_meeting_ui/static/datastar.js` is [Datastar](https://data-star.dev), MIT, see
`arch_meeting_ui/static/datastar.LICENSE.md`.
