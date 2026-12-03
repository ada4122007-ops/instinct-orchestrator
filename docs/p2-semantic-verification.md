# Per-type semantic verification

A structural check answers "is this the right shape". A semantic check answers "is
this the right value". Until now every verifier in the engine was structural or
external: schema, an operator command, a reviewer's verdict. An answer could be
well-formed, plausibly worded and wrong, and still reach `completed`.

This adds one verifier, `semantic`, whose kind is part of the task type. It is
deterministic, standard library only, and makes no model calls: it recomputes or
re-derives the value from the task payload and the reference facts the acceptance
criteria carry, so it costs nothing and gives the same answer twice.

## Kinds

| kind | what it checks | catches |
|---|---|---|
| `arithmetic` | every arithmetic expression in the payload (or an `expression` the acceptance names) is recomputed; the answer must state one of those results, and any equation the answer states must be true | an arithmetic error |
| `reference` | for each reference fact `{"Berlin Wall fell": "1989"}`, a value the answer gives for that name must be the reference value | a historical or factual error |
| `claims` | every number or date the answer asserts must appear in the payload or in the reference facts | an unsupported claim |
| `none` | nothing is checked, and the record says so | a task type that does not need a deep check pretending it had one |

Values are compared as values, never as text: `391`, `391.0`, `1,000` against
`1000`, and Arabic-Indic digits (`٣٩١`) all agree with the same number.

## Using it

```json
{"acceptance": {"verifier": "semantic", "kind": "arithmetic"}}
{"acceptance": {"verifier": "semantic", "kind": "arithmetic", "expression": "20% of 250"}}
{"acceptance": {"verifier": "semantic", "kind": "reference", "facts": {"Berlin Wall fell": "1989"}}}
```

The kind and the facts come from the spec the same way `required` keys do. That is
safe here because the verifier executes nothing and reads nothing outside its
context, unlike `command`, whose argv a spec may not name.

An unknown kind is refused. It fails the verification; it never passes as if
something had checked the answer.

## Limits, stated plainly

- Arithmetic chains are read left to right: `2 + 3 * 4` is 20, not 14. Use an
  `expression` when precedence matters.
- `claims` is strict: an answer that derives a number not in the payload fails it.
  That is the point for an extraction task and the wrong kind for a computation.
- Only numbers and dates are checked. A wrong word, a misattributed quote or a
  plausible-sounding falsehood with no number in it is not caught here.
- The check is against what the spec says the truth is. If the reference facts are
  wrong, the verifier enforces the wrong answer.

## What is proven

`tests/test_p2_semantic_verification.py`, 12 tests: the five cases the review asked
for (correct answer, arithmetic error, historical error, unsupported claim, no deep
check needed), plus values-not-spellings, Arabic-Indic digits, an expression from
the acceptance criteria, an unknown kind refused, an unreadable answer failing
rather than raising, and the end-to-end property that a wrong answer never reaches
`completed` while the right one does through the same path.

Ten of the twelve fail on 716606b, where the verifier does not exist.
