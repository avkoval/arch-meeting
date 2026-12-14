## Incident review

Sections: `timeline` (what happened when — `at` is the time of the event, not of the transcript line; one item per
fact), `impact` (who and what was affected, with numbers), `causes` (contributing causes, not people), `decisions`
(what was agreed, in one sentence each), `actions` (`owner`, `due`).

- Keep the timeline in the order of events; facts only, no blame.
- Check claims against the code, deploy configuration and tickets: a cause that the code contradicts is a `gap` advice
  item with the file and line.
- Every cause should end with at least one action; a cause without an action gets an advice `question`.
