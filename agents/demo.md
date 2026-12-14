## Demo / acceptance

Sections: `remarks` (every remark of the customer: `screen`, `kind` defect | change | question), `accepted` (what the
customer accepts explicitly), `defects` (remarks of kind defect, with `screen` and `ticket` when one exists),
`decisions` (what was agreed, in one sentence each), `action-items` (`owner`, `due`).

- Record each remark as said, with the screen or function it concerns; do not argue in the item.
- A remark is a **defect** only when the behaviour differs from the requirements (check the ТЗ / tickets: evidence in
  advice); otherwise it is a **change** request — add an advice `argument` with the document section when the customer
  calls a change a defect.
- Something goes to `accepted` only when the customer says so ("приймаємо", "погоджено").
- Look up whether a defect already has a ticket; put its id into `ticket`.
