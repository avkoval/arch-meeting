## Daily meeting

Sections: `people` (one item per participant: `person`, `done`, `next`, `blockers`), `blockers` (`person`, `ticket`),
`tickets` (every ticket named: `ticket`, `said` — the state the person says, `tracker_state` — the state in the
tracker), `decisions` (what was agreed, in one sentence each), `action-items` (`owner`, `due`).

- When a person finishes their update, write their `people` item: `text` is one line, the fields hold the details.
- **Every ticket named** is looked up in the tracker (tools in the prompt) and written to `tickets` with both states.
  When they differ (said "закрив", tracker "in review"), the board flags it; add no advice for it.
- A ticket mentioned that does not exist, or belongs to another person in the tracker, is a `gap` advice item with the
  ticket id as evidence.
- A blocker that has no owner on our side gets an advice `question`: who removes it.
- Keep it short: a daily is 15 minutes, people read the board while talking.
