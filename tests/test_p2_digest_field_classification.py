"""Every task-spec field must state whether it enters the spec digest.

The digest is only as good as its field list. A governing field added to the
model and forgotten in specdigest would let a spec change between approval and
execution go undetected, which is the exact failure the digest exists to stop.
These tests read the field list off the model itself (TaskSpec.__slots__) rather
than repeating it, so the check cannot drift away from the model.
"""
import unittest

from orchestrator import models, specdigest


def _spec(**over):
    """A minimal valid spec, with the fields of one case overridden."""
    return models.TaskSpec({"prompt": "sum 1 and 2"}, **over)


# One valid, different value per governing field.
GOVERNING_CHANGES = {
    "acceptance": {"status": "ok"},
    "requires": ["cap-x"],
    "depends_on": ["task-1"],
    "deadline": 100.0,
    "attempt_timeout": 30.0,
    "heartbeat_timeout": 5.0,
    "progress_timeout": 20.0,
    "max_attempts": 4,
    "on_verification_failure": "fail",
    "max_verification_failures": 2,
}

# One valid, different value per non-governing field.
NON_GOVERNING_CHANGES = {
    "task_id": "task-abc",
    "priority": 7,
    "created_at": 1234.0,
    "idem_key": "idem-1",
    "meta": {"note": "x"},
    "spec_digest": "deadbeef",
}


class FieldClassificationTests(unittest.TestCase):
    def test_every_task_spec_slot_is_classified(self):
        self.assertEqual(specdigest.unclassified(models.TaskSpec.__slots__), ())

    def test_an_unclassified_field_is_reported(self):
        # The guard has to fire for a field nobody classified: that failure is the
        # whole point of this file.
        self.assertEqual(specdigest.unclassified(("brand_new_field",)), ("brand_new_field",))

    def test_classification_answers_for_every_slot(self):
        roles = specdigest.classification()
        for name in models.TaskSpec.__slots__:
            self.assertIn(name, roles, name)
        for name, (role, reason) in roles.items():
            self.assertIn(role, ("payload", "governing", "non_governing"), name)
            self.assertTrue(reason.strip(), name)

    def test_the_change_tables_cover_every_field(self):
        # A field classified but missing from a table below would be silently
        # untested, so the tables are checked against the classification itself.
        roles = specdigest.classification()
        self.assertEqual(sorted(GOVERNING_CHANGES),
                         sorted(n for n, (r, _) in roles.items() if r == "governing"))
        self.assertEqual(sorted(NON_GOVERNING_CHANGES),
                         sorted(n for n, (r, _) in roles.items() if r == "non_governing"))


class DigestCoversGoverningFieldsTests(unittest.TestCase):
    def test_each_governing_field_changes_the_digest(self):
        base = specdigest.digest(_spec(), {"prompt": "sum 1 and 2"})
        for name, value in GOVERNING_CHANGES.items():
            with self.subTest(field=name):
                changed = specdigest.digest(_spec(**{name: value}), {"prompt": "sum 1 and 2"})
                self.assertNotEqual(changed, base, name)

    def test_each_non_governing_field_leaves_the_digest_alone(self):
        base = specdigest.digest(_spec(), {"prompt": "sum 1 and 2"})
        for name, value in NON_GOVERNING_CHANGES.items():
            with self.subTest(field=name):
                same = specdigest.digest(_spec(**{name: value}), {"prompt": "sum 1 and 2"})
                self.assertEqual(same, base, name)

    def test_the_payload_is_part_of_the_digest(self):
        base = specdigest.digest(_spec(), {"prompt": "sum 1 and 2"})
        other = specdigest.digest(_spec(), {"prompt": "sum 1 and 3"})
        self.assertNotEqual(base, other)

    def test_the_canonical_view_names_every_governing_field(self):
        doc = specdigest.canonical(_spec(), {"prompt": "p"})
        self.assertEqual(sorted(doc), sorted(("payload",) + specdigest.GOVERNING))
        for name in specdigest.NON_GOVERNING:
            self.assertNotIn(name, doc)


def _overlaps(groups):
    """Problems with a set of field groups: a repeat inside one, or a field in two.

    Kept in the test file on purpose: it is the checker the assertions below use,
    and it is exercised on a crafted overlap so a broken checker cannot pass by
    finding nothing.
    """
    seen, problems = {}, []
    for name, fields in groups.items():
        if len(fields) != len(set(fields)):
            problems.append("repeat inside %s" % name)
        for field in fields:
            if field in seen:
                problems.append("%s in %s and %s" % (field, seen[field], name))
            seen[field] = name
    return problems


class PartitionTests(unittest.TestCase):
    """The three groups must be a partition of the model's fields, not three lists."""

    def groups(self):
        return {"payload": specdigest.PAYLOAD, "governing": specdigest.GOVERNING,
                "non_governing": specdigest.NON_GOVERNING}

    def test_no_field_sits_in_two_groups_or_twice_in_one(self):
        self.assertEqual(_overlaps(self.groups()), [])

    def test_the_overlap_check_fires_on_a_crafted_overlap(self):
        self.assertTrue(_overlaps({"a": ("x",), "b": ("x",)}))
        self.assertTrue(_overlaps({"a": ("x", "x")}))

    def test_the_three_groups_are_exactly_the_model_fields(self):
        union = set(specdigest.PAYLOAD) | set(specdigest.GOVERNING) | set(specdigest.NON_GOVERNING)
        self.assertEqual(union, set(models.TaskSpec.__slots__))
        self.assertEqual(len(union), len(models.TaskSpec.__slots__))

    def test_every_role_carries_a_written_reason(self):
        self.assertTrue(specdigest.GOVERNING_REASON.strip())
        for name in specdigest.NON_GOVERNING:
            self.assertTrue(specdigest.NON_GOVERNING_REASONS.get(name, "").strip(), name)
        for name, (role, reason) in specdigest.classification().items():
            self.assertTrue(role.strip() and reason.strip(), name)


class PayloadContentTests(unittest.TestCase):
    """The payload is hashed by value: every shape of change must move the digest."""

    def test_changing_a_value_changes_the_digest(self):
        self.assertNotEqual(specdigest.digest(_spec(), {"prompt": "sum 1 and 2"}),
                            specdigest.digest(_spec(), {"prompt": "sum 1 and 4"}))

    def test_adding_a_key_changes_the_digest(self):
        self.assertNotEqual(specdigest.digest(_spec(), {"prompt": "sum 1 and 2"}),
                            specdigest.digest(_spec(), {"prompt": "sum 1 and 2", "lang": "py"}))

    def test_removing_a_key_changes_the_digest(self):
        self.assertNotEqual(specdigest.digest(_spec(), {"prompt": "sum 1 and 2", "lang": "py"}),
                            specdigest.digest(_spec(), {"prompt": "sum 1 and 2"}))

    def test_changing_a_nested_value_changes_the_digest(self):
        self.assertNotEqual(specdigest.digest(_spec(), {"prompt": "p", "opts": {"n": 1}}),
                            specdigest.digest(_spec(), {"prompt": "p", "opts": {"n": 2}}))

    def test_changing_a_nested_key_changes_the_digest(self):
        self.assertNotEqual(specdigest.digest(_spec(), {"prompt": "p", "opts": {"n": 1}}),
                            specdigest.digest(_spec(), {"prompt": "p", "opts": {"n": 1, "m": 2}}))


if __name__ == "__main__":
    unittest.main()
