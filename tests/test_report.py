import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import report


class Report(unittest.TestCase):
    def render(self, native, bazel, **kw):
        d = Path(tempfile.mkdtemp())
        for f in kw.get("files", []):
            (d / f).write_text("x")
        s = dict(native=native, bazel=bazel, lang="Python", runtime="Python 3.12", broken_files=[], covered=[], files=[], files_total=0, canary=True, stable=True,
                 lock="x", bazel_bad_targets={}, nested=[], unparsable={}, cycles=[], fixtures=[],
                 ignored={}, generated=[], build_errors=[])
        s.update(kw)
        s["bad_modules"] = {t: t.lstrip("/").replace("/", ".").replace(":", ".") for t in s["bazel_bad_targets"]}
        return report.render(s, d, d, d)

    def test_every_failing_test_is_named(self):
        native = {f"tests.test_a::t{i}": ["passed", ""] for i in range(3)}
        bazel = {k: ["failed", f"E  boom {k}"] for k in native}
        text = self.render(native, bazel)
        for k in native:
            self.assertIn(k, text)

    def test_large_group_is_summarised_with_full_list_elsewhere(self):
        native = {f"tests.test_a::t{i}": ["passed", ""] for i in range(200)}
        text = self.render(native, {})
        self.assertIn("all 200 tests in `tests.test_a`", text)
        self.assertIn("FAILED_TESTS.txt", text)
        self.assertNotIn("t199", text)

    def test_build_errors_come_before_failing_tests(self):
        text = self.render({"a::b": ["passed", ""]}, {}, build_errors=["no such target X"])
        self.assertLess(text.index("no such target X"), text.index("## Failing tests"))

    def test_invalid_python_is_not_counted_as_converted(self):
        text = self.render({}, {}, files=["a.py", "b.py"], covered=["a.py", "b.py"], files_total=2, unparsable={"b.py": "bad"})
        self.assertIn("converted:** 1 of 2", text)

    def test_skipped_tests_do_not_look_like_failures(self):
        cases = {"a::1": ["passed", ""], "a::2": ["skipped", ""], "a::3": ["failed", "x"]}
        self.assertIn("natively:** 1 passed, 1 failed, 1 skipped or expected to fail", self.render(cases, cases))

    def test_a_timed_out_target_is_reported_once_with_its_tests(self):
        native = {"tests.test_api::a": ["passed", ""], "tests.test_api.TestX::b": ["passed", ""]}
        text = self.render(native, {}, bazel_bad_targets={"//tests:test_api": "TIMEOUT"})
        self.assertIn("`//tests:test_api` ended with TIMEOUT", text)
        self.assertNotIn("failed without test results", text)
        self.assertEqual(text.count(report.FILL), 2)
        self.assertIn("fixed port", text)

    def test_subtests_of_a_skipped_test_share_its_reason(self):
        native = {"m::T": ["passed", ""], "m::T/a": ["passed", ""]}
        text = self.render(native, {"m::T": ["skipped", "no certs"]})
        self.assertNotIn("no result from Bazel", text)
        self.assertEqual(text.count("skipped: no certs"), 1)

    def test_hand_edited_files_are_listed(self):
        self.assertIn("**Edited by hand:** `tests/BUILD.bazel`", self.render({}, {}, hand_edited=["tests/BUILD.bazel"]))

    def test_broken_canary_is_loud(self):
        self.assertIn("cannot be trusted", self.render({}, {}, canary=False))


if __name__ == "__main__":
    unittest.main()
