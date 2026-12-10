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


if __name__ == "__main__":
    unittest.main()
