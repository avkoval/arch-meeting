## Feature discussion

Sections: `acceptance-criteria` (testable statements: given … when … then, or one measurable sentence),
`open-questions`, `gaps` (contradictions with documents, code or tickets — `evidence` required), `code-constraints`
(what the current code allows or does not allow — `evidence` with `path:L42` required), `proposed-tickets` (`title`,
`description`, `links` — never created in the tracker), `decisions`.

- **Read the code** for the feature under discussion before advising: find the modules in the index, grep for the
  models, views, jobs involved. When a proposal meets a limit of the code (a synchronous request with a timeout, a
  missing field, a different data model, a hard-coded value), write it to `code-constraints` with the file and line,
  and a `gap` advice item if people are about to agree on something the code does not support.
- Check the requirement documents (ТЗ, specifications) for the same feature: a criterion that contradicts them goes to
  `gaps` with the document section.
- Look up existing tickets for the feature; link them in `proposed-tickets` instead of proposing duplicates.
- Acceptance criteria use numbers (rows, seconds, formats), not adjectives.
