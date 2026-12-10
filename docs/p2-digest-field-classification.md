# Task-spec fields and their role in the spec digest

This report answers one question for every field of a task spec: does it enter
the digest that pins a spec at approval, or is it deliberately outside it and why?
The list of fields is read from `models.TaskSpec.__slots__`, not repeated here, so
the table below cannot drift from the model: `specdigest.unclassified()` returns any
slot that has no stated role, and `tests/test_p2_digest_field_classification.py`
fails when that tuple is not empty.

## The table

| field | role | reason |
| --- | --- | --- |
| `task_id` | non_governing | names the row, not the work; the same spec submitted twice is the same spec |
| `payload` | payload | the task body, hashed as the 'payload' key |
| `priority` | non_governing | orders the queue only; a different priority must not invalidate a result |
| `requires` | governing | decides what the worker must do or what counts as acceptable |
| `depends_on` | governing | decides what the worker must do or what counts as acceptable |
| `acceptance` | governing | decides what the worker must do or what counts as acceptable |
| `deadline` | governing | decides what the worker must do or what counts as acceptable |
| `attempt_timeout` | governing | decides what the worker must do or what counts as acceptable |
| `heartbeat_timeout` | governing | decides what the worker must do or what counts as acceptable |
| `progress_timeout` | governing | decides what the worker must do or what counts as acceptable |
| `max_attempts` | governing | decides what the worker must do or what counts as acceptable |
| `on_verification_failure` | governing | decides what the worker must do or what counts as acceptable |
| `max_verification_failures` | governing | decides what the worker must do or what counts as acceptable |
| `idem_key` | non_governing | deduplication handle, not a rule the worker runs under |
| `created_at` | non_governing | submission bookkeeping, and the trusted clock for the legacy window |
| `meta` | non_governing | bookkeeping that must not reach the worker or any decision |
| `spec_digest` | non_governing | the recorded digest itself; hashing it would be self-referential |

Roles: **payload** is hashed as its own `payload` key; **governing** fields are
hashed alongside it and decide what the worker must do or what counts as
acceptable; **non_governing** fields are outside the digest and changing one must
not invalidate a result.

## What the tests prove

- `test_every_task_spec_slot_is_classified` - no field of the model is unclassified.
- `test_an_unclassified_field_is_reported` - the guard fires for a field nobody classified.
- `test_classification_answers_for_every_slot` - every slot has a role and a written reason.
- `test_the_change_tables_cover_every_field` - the mutation tables cover every classified field, so no field escapes being tested.
- `test_each_governing_field_changes_the_digest` - one changed governing field, one changed digest, for all ten governing fields.
- `test_each_non_governing_field_leaves_the_digest_alone` - changing any non-governing field leaves the digest byte-identical.
- `test_the_payload_is_part_of_the_digest` - the task body itself is inside the digest.
- `test_the_canonical_view_names_every_governing_field` - the hashed view contains exactly the payload and the governing fields.

Run: `python3 -m unittest tests.test_p2_digest_field_classification` - 8 tests, all passing.
