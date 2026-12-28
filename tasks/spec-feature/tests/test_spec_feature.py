import copy
import os
import sys
import unittest
from datetime import date, datetime

sys.path.insert(0, os.environ["WORKDIR"])
from taskflow import (
    Scheduler,
    Task,
    expand_recurrence,
    import_tasks,
    migrate_v1_to_v2,
    next_occurrence,
)
from taskflow.storage import dumps, loads


def d(text):
    return date.fromisoformat(text)


def make_scheduler():
    s = Scheduler()
    s.create_task("a", "Alpha", priority=3, due_date="2026-01-10",
                  tags=["Work"], created_on="2026-01-01")
    s.create_task("b", "Beta", priority=5, due_date="2026-01-05",
                  created_on="2026-01-01")
    s.create_task("c", "Gamma", priority=1, created_on="2026-01-01")
    return s


class TestRecurrence(unittest.TestCase):
    def test_daily_interval_count(self):
        got = expand_recurrence(
            {"freq": "daily", "interval": 3, "count": 3},
            "2026-01-30", "2026-01-01", "2026-12-31")
        self.assertEqual(got, [d("2026-01-30"), d("2026-02-02"), d("2026-02-05")])

    def test_daily_until_inclusive_and_window(self):
        got = expand_recurrence(
            {"freq": "daily", "until": "2026-01-05"},
            "2026-01-01", "2026-01-03", "2026-01-05")
        self.assertEqual(got, [d("2026-01-03"), d("2026-01-04"), d("2026-01-05")])

    def test_count_not_extended_by_exceptions_or_window(self):
        got = expand_recurrence(
            {"freq": "daily", "count": 4},
            "2026-01-01", "2026-01-03", "2026-12-31",
            exceptions=["2026-01-03", "2026-01-03", "2026-06-01"])
        self.assertEqual(got, [d("2026-01-04")])

    def test_count_and_until_earliest_wins(self):
        got = expand_recurrence(
            {"freq": "daily", "count": 100, "until": "2026-01-03"},
            "2026-01-01", "2026-01-01", "2026-12-31")
        self.assertEqual(len(got), 3)
        got = expand_recurrence(
            {"freq": "daily", "count": 2, "until": "2026-12-31"},
            "2026-01-01", "2026-01-01", "2026-12-31")
        self.assertEqual(len(got), 2)

    def test_weekly_interval_and_before_start_weekday(self):
        got = expand_recurrence(
            {"freq": "weekly", "interval": 2, "by_weekday": [2, 0, 0],
             "count": 3},
            "2026-01-07", "2026-01-01", "2026-12-31")
        self.assertEqual(got, [d("2026-01-07"), d("2026-01-19"), d("2026-01-21")])

    def test_weekly_default_weekday(self):
        got = expand_recurrence(
            {"freq": "weekly", "count": 3},
            "2026-01-07", "2026-01-01", "2026-12-31")
        self.assertEqual(got, [d("2026-01-07"), d("2026-01-14"), d("2026-01-21")])

    def test_monthly_clamp_no_drift_leap(self):
        got = expand_recurrence(
            {"freq": "monthly", "count": 5},
            "2024-01-31", "2024-01-01", "2024-12-31")
        self.assertEqual(got, [d("2024-01-31"), d("2024-02-29"), d("2024-03-31"),
                               d("2024-04-30"), d("2024-05-31")])

    def test_monthly_by_month_day_before_start_and_last_day(self):
        got = expand_recurrence(
            {"freq": "monthly", "by_month_day": 10, "count": 2},
            "2026-01-15", "2026-01-01", "2026-12-31")
        self.assertEqual(got, [d("2026-02-10"), d("2026-03-10")])
        got = expand_recurrence(
            {"freq": "monthly", "by_month_day": -1, "interval": 2, "count": 3},
            "2026-01-15", "2026-01-01", "2026-12-31")
        self.assertEqual(got, [d("2026-01-31"), d("2026-03-31"), d("2026-05-31")])

    def test_window_before_start_empty_but_rule_validated(self):
        self.assertEqual(
            expand_recurrence({"freq": "daily"}, "2026-02-01",
                              "2026-01-01", "2026-01-31"), [])
        with self.assertRaises(ValueError):
            expand_recurrence({"freq": "daily", "interval": 0}, "2026-02-01",
                              "2026-01-01", "2026-01-31")

    def test_next_occurrence_strict_and_exceptions(self):
        rule = {"freq": "weekly", "by_weekday": [0, 2]}
        self.assertEqual(next_occurrence(rule, "2026-01-07", "2026-01-01"),
                         d("2026-01-07"))
        self.assertEqual(next_occurrence(rule, "2026-01-07", "2026-01-07"),
                         d("2026-01-12"))
        self.assertEqual(
            next_occurrence(rule, "2026-01-07", "2026-01-07",
                            exceptions=["2026-01-12"]),
            d("2026-01-14"))

    def test_next_occurrence_exhausted_and_far_future(self):
        self.assertIsNone(next_occurrence(
            {"freq": "daily", "count": 2}, "2026-01-01", "2026-01-02"))
        self.assertIsNone(next_occurrence(
            {"freq": "daily", "count": 2}, "2026-01-01", "2025-12-31",
            exceptions=["2026-01-01", "2026-01-02"]))
        self.assertEqual(
            next_occurrence({"freq": "monthly"}, "2026-01-31", "2035-02-01"),
            d("2035-02-28"))

    def test_recurrence_validation(self):
        bad_rules = [
            {"freq": "yearly"},
            {"interval": 2},
            {"freq": "daily", "interval": True},
            {"freq": "daily", "count": 0},
            {"freq": "daily", "until": "2025-12-31"},
            {"freq": "daily", "by_weekday": [1]},
            {"freq": "weekly", "by_month_day": 3},
            {"freq": "weekly", "by_weekday": []},
            {"freq": "weekly", "by_weekday": [7]},
            {"freq": "weekly", "by_weekday": [True]},
            {"freq": "monthly", "by_month_day": 0},
            {"freq": "monthly", "by_month_day": -2},
            {"freq": "monthly", "by_month_day": 32},
            {"freq": "daily", "bogus": 1},
            "daily",
        ]
        for rule in bad_rules:
            with self.subTest(rule=rule):
                with self.assertRaises(ValueError):
                    expand_recurrence(rule, "2026-01-01",
                                      "2026-01-01", "2026-02-01")
        with self.assertRaises(ValueError):  # window reversed
            expand_recurrence({"freq": "daily"}, "2026-01-01",
                              "2026-02-01", "2026-01-01")
        with self.assertRaises(ValueError):  # exceptions as one string
            expand_recurrence({"freq": "daily"}, "2026-01-01",
                              "2026-01-01", "2026-02-01",
                              exceptions="2026-01-02")
        with self.assertRaises(ValueError):  # invalid exception outside window
            expand_recurrence({"freq": "daily", "count": 1}, "2026-01-01",
                              "2026-01-01", "2026-01-01",
                              exceptions=["2026-02-30"])
        with self.assertRaises(ValueError):  # datetime rejected
            expand_recurrence({"freq": "daily"}, datetime(2026, 1, 1),
                              "2026-01-01", "2026-02-01")

    def test_rule_not_mutated(self):
        rule = {"freq": "weekly", "by_weekday": [2, 0], "count": 3}
        snapshot = copy.deepcopy(rule)
        expand_recurrence(rule, "2026-01-07", "2026-01-01", "2026-12-31")
        self.assertEqual(rule, snapshot)


class TestDependencies(unittest.TestCase):
    def test_add_duplicate_remove_and_views(self):
        s = make_scheduler()
        self.assertTrue(s.add_dependency("a", "b"))
        self.assertFalse(s.add_dependency("a", "b"))
        self.assertEqual(s.dependencies("a"), ("b",))
        self.assertEqual(s.dependents("b"), ("a",))
        self.assertEqual(s.blocked_by("a"), ("b",))
        s.complete_task("b")
        self.assertEqual(s.blocked_by("a"), ())
        self.assertTrue(s.remove_dependency("a", "b"))
        self.assertFalse(s.remove_dependency("a", "b"))
        self.assertEqual(s.dependencies("a"), ())

    def test_cycle_direct_indirect_atomic(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        s.add_dependency("b", "c")
        with self.assertRaises(ValueError):
            s.add_dependency("c", "a")
        with self.assertRaises(ValueError):
            s.add_dependency("a", "a")
        self.assertEqual(s.dependencies("c"), ())
        self.assertEqual(s.dependencies("a"), ("b",))

    def test_missing_task_keyerror(self):
        s = make_scheduler()
        for call in (lambda: s.add_dependency("a", "zzz"),
                     lambda: s.add_dependency("zzz", "a"),
                     lambda: s.remove_dependency("zzz", "a"),
                     lambda: s.dependencies("zzz"),
                     lambda: s.dependents("zzz"),
                     lambda: s.blocked_by("zzz"),
                     lambda: s.effective_priority("zzz", "2026-01-01")):
            with self.assertRaises(KeyError):
                call()

    def test_blocked_by_cancelled_and_sorted(self):
        s = make_scheduler()
        s.create_task("z", "Zed", created_on="2026-01-01")
        s.add_dependency("a", "z")
        s.add_dependency("a", "b")
        s.cancel_task("b")
        self.assertEqual(s.blocked_by("a"), ("b", "z"))
        self.assertEqual(s.dependencies("a"), ("b", "z"))

    def test_topological_order_tiebreak(self):
        s = Scheduler()
        s.create_task("low", "Low", priority=1, due_date="2026-01-01",
                      created_on="2026-01-01")
        s.create_task("high-late", "HL", priority=5, due_date="2026-02-01",
                      created_on="2026-01-01")
        s.create_task("high-early", "HE", priority=5, due_date="2026-01-15",
                      created_on="2026-01-01")
        s.create_task("no-due", "ND", priority=5, created_on="2026-01-01")
        s.create_task("top", "Top", priority=5, due_date="2026-01-01",
                      created_on="2026-01-01")
        s.add_dependency("top", "low")
        # low must precede top; among initially-free: priority, due, seq.
        self.assertEqual(
            s.topological_order(),
            ["high-early", "high-late", "no-due", "low", "top"])
        self.assertEqual(Scheduler().topological_order(), [])

    def test_delete_removes_edges(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        s.delete_task("b")
        self.assertEqual(s.dependencies("a"), ())


class TestAgingReady(unittest.TestCase):
    def test_effective_priority_formula_and_cap(self):
        s = Scheduler()
        s.create_task("old", "Old", priority=3, created_on="2026-01-01")
        s.create_task("maxed", "Maxed", priority=5, created_on="2026-01-01")
        self.assertEqual(s.effective_priority("old", "2026-01-31"), 7)
        self.assertEqual(s.effective_priority("old", "2026-01-07"), 3)
        self.assertEqual(s.effective_priority("old", "2026-01-08"), 4)
        self.assertEqual(s.effective_priority("maxed", "2026-04-11"), 8)
        self.assertEqual(s.effective_priority("old", "2025-12-01"), 3)
        self.assertEqual(
            s.effective_priority("old", "2026-01-31", aging_days=10), 6)
        for bad in (0, -1, True, 1.5):
            with self.assertRaises(ValueError):
                s.effective_priority("old", "2026-01-31", aging_days=bad)

    def test_ready_tasks_filter_and_order(self):
        s = Scheduler()
        s.create_task("aged", "Aged", priority=3, due_date="2026-01-20",
                      created_on="2026-01-01")
        s.create_task("fresh", "Fresh", priority=5, due_date="2026-01-31",
                      created_on="2026-01-31")
        s.create_task("blocked", "Blocked", priority=5, due_date="2026-01-01",
                      created_on="2026-01-01")
        s.create_task("blocker", "Blocker", priority=1, due_date="2026-03-01",
                      created_on="2026-01-01")
        s.create_task("future", "Future", priority=5, due_date="2026-02-15",
                      created_on="2026-01-01")
        s.create_task("nodue", "NoDue", priority=5, created_on="2026-01-31")
        s.create_task("done", "Done", priority=5, due_date="2026-01-01",
                      created_on="2026-01-01")
        s.add_dependency("blocked", "blocker")
        s.complete_task("done")
        ready = [t.id for t in s.ready_tasks("2026-01-31")]
        # aged eff 7 first; fresh/nodue eff 5, due before no-due.
        self.assertEqual(ready, ["aged", "fresh", "nodue"])
        s.complete_task("blocker")
        ready = [t.id for t in s.ready_tasks("2026-01-31")]
        self.assertIn("blocked", ready)

    def test_ready_direct_dependency_only(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        s.add_dependency("b", "c")
        s.complete_task("b")  # allowed despite c pending
        ready = [t.id for t in s.ready_tasks("2026-01-10")]
        self.assertIn("a", ready)
        self.assertIn("c", ready)  # no due date, pending, unblocked

    def test_ready_validates_aging_even_when_empty(self):
        with self.assertRaises(ValueError):
            Scheduler().ready_tasks("2026-01-01", aging_days=0)


class TestAddRecurring(unittest.TestCase):
    def test_create_and_idempotent_rerun(self):
        s = Scheduler()
        created = s.add_recurring(
            "rent", "家賃", "2026-01-31", {"freq": "monthly", "count": 3},
            "2026-01-01", "2026-12-31", priority=4, tags=["Money"])
        self.assertEqual([t.id for t in created],
                         ["rent#2026-01-31", "rent#2026-02-28",
                          "rent#2026-03-31"])
        first = created[0]
        self.assertEqual(first.due_date, d("2026-01-31"))
        self.assertEqual(first.occurrence_date, d("2026-01-31"))
        self.assertEqual(first.series_id, "rent")
        self.assertEqual(first.created_on, d("2026-01-31"))
        self.assertEqual(first.tags, ("money",))
        again = s.add_recurring(
            "rent", "別の題名", "2026-01-31", {"freq": "monthly", "count": 3},
            "2026-01-01", "2026-12-31", priority=1)
        self.assertEqual(again, [])
        self.assertEqual(s.get_task("rent#2026-01-31").title, "家賃")
        self.assertEqual(len(s), 3)

    def test_partial_existing_and_exceptions(self):
        s = Scheduler()
        s.create_task("gym#2026-01-05", "既存", created_on="2026-01-01")
        created = s.add_recurring(
            "gym", "ジム", "2026-01-05",
            {"freq": "weekly", "count": 3},
            "2026-01-01", "2026-12-31", exceptions=["2026-01-12"],
            created_on="2026-01-02")
        self.assertEqual([t.id for t in created], ["gym#2026-01-19"])
        self.assertEqual(created[0].created_on, d("2026-01-02"))

    def test_invalid_creates_nothing(self):
        s = Scheduler()
        for kwargs in ({"priority": 9}, {"tags": "money"}, {"title": "  "}):
            call = dict(series_id="x", title="X", start="2026-01-01",
                        rule={"freq": "daily", "count": 2},
                        window_start="2026-01-01", window_end="2026-12-31")
            call.update(kwargs)
            with self.assertRaises(ValueError):
                s.add_recurring(**call)
        with self.assertRaises(ValueError):
            s.add_recurring("x", "X", "2026-01-01", {"freq": "nope"},
                            "2026-01-01", "2026-12-31")
        self.assertEqual(len(s), 0)


class TestStorageV2(unittest.TestCase):
    def test_to_dict_v2_and_roundtrip(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        s.add_recurring("rent", "家賃", "2026-01-31",
                        {"freq": "monthly", "count": 1},
                        "2026-01-01", "2026-12-31")
        doc = s.to_dict()
        self.assertEqual(doc["version"], 2)
        by_id = {t["id"]: t for t in doc["tasks"]}
        self.assertEqual(by_id["a"]["depends_on"], ["b"])
        self.assertEqual(by_id["rent#2026-01-31"]["series_id"], "rent")
        self.assertEqual(by_id["rent#2026-01-31"]["occurrence_date"],
                         "2026-01-31")
        restored = Scheduler.from_dict(copy.deepcopy(doc))
        self.assertEqual(restored.to_dict(), doc)
        self.assertEqual(restored.task_ids(), s.task_ids())
        self.assertEqual(loads(dumps(s)).to_dict(), doc)

    def test_from_dict_v1_defaults_and_unknown_ignored(self):
        doc = {"version": 1, "extra": 1, "tasks": [
            {"id": " legacy ", "title": " 旧 ", "depends_on": ["ghost"],
             "unknown": True},
            {"id": "dated", "title": "D", "due_date": "2026-03-01"},
        ]}
        s = Scheduler.from_dict(doc)
        legacy = s.get_task("legacy")
        self.assertEqual((legacy.priority, legacy.tags, legacy.status),
                         (3, (), "pending"))
        self.assertEqual(legacy.created_on, d("1970-01-01"))
        self.assertEqual(s.get_task("dated").created_on, d("2026-03-01"))
        self.assertEqual(s.dependencies("legacy"), ())
        self.assertEqual(s.to_dict()["version"], 2)

    def test_from_dict_v2_validation(self):
        base = {"version": 2, "tasks": [
            {"id": "a", "title": "A", "depends_on": ["b", "b"]},
            {"id": "b", "title": "B"},
        ]}
        s = Scheduler.from_dict(copy.deepcopy(base))
        self.assertEqual(s.dependencies("a"), ("b",))
        bad_docs = [
            {"version": 3, "tasks": []},
            {"version": "2", "tasks": []},
            {"version": True, "tasks": []},
            {"version": 2},
            {"version": 2, "tasks": {}},
            {"version": 2, "tasks": [{"id": "a"}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A"},
                                     {"id": "a", "title": "A2"}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A",
                                      "depends_on": ["ghost"]}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A",
                                      "depends_on": ["a"]}]},
            {"version": 2, "tasks": [
                {"id": "a", "title": "A", "depends_on": ["b"]},
                {"id": "b", "title": "B", "depends_on": ["a"]}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A",
                                      "depends_on": "b"}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A",
                                      "series_id": "  "}]},
            {"version": 2, "tasks": [{"id": "a", "title": "A",
                                      "occurrence_date": "2026-02-30"}]},
            ["not", "a", "dict"],
        ]
        for doc in bad_docs:
            with self.subTest(doc=doc):
                with self.assertRaises(ValueError):
                    Scheduler.from_dict(doc)

    def test_migrate_v1_to_v2_pure_and_normalized(self):
        doc = {"version": 1, "extra": "drop", "tasks": [
            {"id": " a ", "title": " A ", "tags": ["Work", "work", " Home "],
             "junk": 1},
            {"id": "b", "title": "B", "due_date": "2026-03-01",
             "priority": 5, "status": "completed",
             "created_on": "2026-02-01"},
        ]}
        snapshot = copy.deepcopy(doc)
        out = migrate_v1_to_v2(doc)
        self.assertEqual(doc, snapshot)
        self.assertEqual(out, {"version": 2, "tasks": [
            {"id": "a", "title": "A", "priority": 3, "due_date": None,
             "tags": ["work", "home"], "status": "pending",
             "created_on": "1970-01-01", "depends_on": [],
             "series_id": None, "occurrence_date": None},
            {"id": "b", "title": "B", "priority": 5,
             "due_date": "2026-03-01", "tags": [], "status": "completed",
             "created_on": "2026-02-01", "depends_on": [],
             "series_id": None, "occurrence_date": None},
        ]})
        with self.assertRaises(ValueError):
            migrate_v1_to_v2(out)
        with self.assertRaises(ValueError):
            migrate_v1_to_v2({"version": 1, "tasks": [
                {"id": "a", "title": "A"}, {"id": "a", "title": "B"}]})


class TestImport(unittest.TestCase):
    PAYLOAD = {"version": 2, "tasks": [
        {"id": "child", "title": "Child", "priority": 4,
         "due_date": "2026-02-01", "tags": ["x"], "status": "pending",
         "created_on": "2026-01-01", "depends_on": ["parent", "parent"]},
        {"id": "parent", "title": "Parent", "priority": 2,
         "due_date": None, "tags": [], "status": "pending",
         "created_on": "2026-01-01", "depends_on": []},
    ]}

    def test_import_forward_dependency_and_idempotent(self):
        s = Scheduler()
        payload = copy.deepcopy(self.PAYLOAD)
        report = import_tasks(s, payload)
        self.assertEqual(report, {"created": 2, "updated": 0, "skipped": 0,
                                  "dependencies_added": 1})
        self.assertEqual(s.dependencies("child"), ("parent",))
        self.assertEqual(payload, self.PAYLOAD)
        for mode in ("skip", "update"):
            report = import_tasks(s, copy.deepcopy(self.PAYLOAD), mode=mode)
            self.assertEqual(report, {"created": 0, "updated": 0,
                                      "skipped": 2, "dependencies_added": 0})

    def test_import_skip_vs_update_counts(self):
        s = Scheduler()
        import_tasks(s, copy.deepcopy(self.PAYLOAD))
        changed = copy.deepcopy(self.PAYLOAD)
        changed["tasks"][0]["title"] = "Child v2"
        changed["tasks"][0]["tags"] = ["X"]  # same after normalization
        report = import_tasks(s, copy.deepcopy(changed), mode="skip")
        self.assertEqual(report, {"created": 0, "updated": 0, "skipped": 2,
                                  "dependencies_added": 0})
        self.assertEqual(s.get_task("child").title, "Child")
        seq_before = s.get_task("child").seq
        report = import_tasks(s, copy.deepcopy(changed), mode="update")
        self.assertEqual(report, {"created": 0, "updated": 1, "skipped": 1,
                                  "dependencies_added": 0})
        self.assertEqual(s.get_task("child").title, "Child v2")
        self.assertEqual(s.get_task("child").seq, seq_before)

    def test_import_dependency_on_existing_and_union(self):
        s = make_scheduler()
        s.add_dependency("a", "c")
        payload = {"version": 2, "tasks": [
            {"id": "a", "title": "Alpha", "depends_on": ["b"]}]}
        report = import_tasks(s, payload)
        self.assertEqual(report["dependencies_added"], 1)
        self.assertEqual(s.dependencies("a"), ("b", "c"))  # never removed
        report = import_tasks(s, copy.deepcopy(payload))
        self.assertEqual(report["dependencies_added"], 0)

    def test_import_v1_payload(self):
        s = Scheduler()
        report = import_tasks(s, {"version": 1, "tasks": [
            {"id": "legacy", "title": "旧"}]})
        self.assertEqual(report["created"], 1)
        self.assertEqual(s.get_task("legacy").created_on, d("1970-01-01"))

    def test_import_atomic_on_cycle_and_unknown(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        before = s.to_dict()
        cyclic = {"version": 2, "tasks": [
            {"id": "new", "title": "New", "depends_on": ["a"]},
            {"id": "b", "title": "Beta", "depends_on": ["new"]},
        ]}
        with self.assertRaises(ValueError):
            import_tasks(s, cyclic)
        self.assertEqual(s.to_dict(), before)
        self.assertNotIn("new", s)
        with self.assertRaises(ValueError):
            import_tasks(s, {"version": 2, "tasks": [
                {"id": "new2", "title": "N", "depends_on": ["ghost"]}]})
        self.assertEqual(s.to_dict(), before)
        # Failed imports must not consume seq numbers.
        task = s.create_task("after", "After", created_on="2026-01-01")
        self.assertEqual(task.seq, 4)

    def test_import_validation_and_empty(self):
        s = make_scheduler()
        self.assertEqual(
            import_tasks(s, {"version": 2, "tasks": []}),
            {"created": 0, "updated": 0, "skipped": 0,
             "dependencies_added": 0})
        with self.assertRaises(ValueError):
            import_tasks(s, {"version": 2, "tasks": []}, mode="merge")
        with self.assertRaises(ValueError):
            import_tasks(s, {"version": 2, "tasks": [
                {"id": "x", "title": "X"}, {"id": "x", "title": "Y"}]})
        with self.assertRaises(ValueError):
            import_tasks(s, {"version": 2, "tasks": [
                {"id": "x", "title": "X", "depends_on": ["x"]}]})
        with self.assertRaises(ValueError):
            import_tasks(s, {"version": 9, "tasks": []})


class TestExistingRegression(unittest.TestCase):
    def test_task_validation_and_tags(self):
        task = Task(id=" x ", title=" Title ", tags=["Work", "work", " Home "],
                    created_on="2026-01-01")
        self.assertEqual((task.id, task.title, task.tags),
                         ("x", "Title", ("work", "home")))
        for kwargs in ({"id": " ", "title": "T"},
                       {"id": "x", "title": "T", "priority": True},
                       {"id": "x", "title": "T", "priority": 6},
                       {"id": "x", "title": "T", "tags": "work"},
                       {"id": "x", "title": "T", "status": "doing"},
                       {"id": "x", "title": "T",
                        "due_date": datetime(2026, 1, 1)}):
            with self.assertRaises(ValueError):
                Task(created_on="2026-01-01", **kwargs)

    def test_status_transitions(self):
        s = make_scheduler()
        s.complete_task("a")
        s.complete_task("a")
        with self.assertRaises(ValueError):
            s.cancel_task("a")
        s.cancel_task("b")
        s.cancel_task("b")
        with self.assertRaises(ValueError):
            s.complete_task("b")
        s.reopen_task("b")
        self.assertEqual(s.get_task("b").status, "pending")
        with self.assertRaises(ValueError):
            s.add_task(Task(id="a", title="dup", created_on="2026-01-01"))
        with self.assertRaises(KeyError):
            s.get_task("zzz")
        self.assertIsNone(s.find_task("zzz"))

    def test_postpone_and_queries(self):
        s = make_scheduler()
        s.create_task("m", "MonthEnd", due_date="2026-01-31",
                      created_on="2026-01-01")
        s.postpone_months("m", 1)
        self.assertEqual(s.get_task("m").due_date, d("2026-02-28"))
        s.postpone("a", 2)
        self.assertEqual(s.get_task("a").due_date, d("2026-01-12"))
        with self.assertRaises(ValueError):
            s.postpone("c", 1)  # no due date
        self.assertEqual(
            [t.id for t in s.due_between("2026-01-01", "2026-01-31")],
            ["b", "a"])
        s.complete_task("b")
        self.assertEqual(
            [t.id for t in s.due_between("2026-01-01", "2026-01-31",
                                         include_completed=True)],
            ["b", "a"])
        self.assertEqual([t.id for t in s.overdue("2026-01-13")], ["a"])
        self.assertEqual([t.id for t in s.search("ALP")], ["a"])
        self.assertEqual([t.id for t in s.search("work")], ["a"])
        stats = s.stats()
        self.assertEqual((stats["total"], stats["completed"]), (4, 1))
        self.assertEqual(Scheduler().stats()["completion_rate"], 0.0)

    def test_clone_is_independent(self):
        s = make_scheduler()
        s.add_dependency("a", "b")
        clone = s.clone()
        clone.complete_task("b")
        clone.remove_dependency("a", "b")
        self.assertEqual(s.get_task("b").status, "pending")
        self.assertEqual(s.dependencies("a"), ("b",))
        self.assertEqual(clone.task_ids(), s.task_ids())


if __name__ == "__main__":
    unittest.main()
