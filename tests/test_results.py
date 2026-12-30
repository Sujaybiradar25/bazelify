import sys, tempfile, unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "skills/bazelify/scripts"))
import results

XML = """<testsuites><testsuite name="pytest">
<testcase classname="tests.test_a" name="ok"/>
<testcase classname="tests.test_a" name="bad"><failure message="boom">trace</failure></testcase>
<testcase classname="tests.test_a" name="skip"><skipped message="why"/></testcase>
<testcase classname="tests.test_a" name="both"/>
<testcase classname="tests.test_a" name="both"><error message="teardown">t</error></testcase>
</testsuite></testsuites>"""


class Results(unittest.TestCase):
    def test_parse(self):
        p = Path(tempfile.mkdtemp()) / "x.xml"
        p.write_text(XML)
        got = results.parse_junit([p])
        self.assertEqual({k: v[0] for k, v in got.items()}, {
            "tests.test_a::ok": "passed", "tests.test_a::bad": "failed",
            "tests.test_a::skip": "skipped", "tests.test_a::both": "failed"})
        self.assertIn("boom", got["tests.test_a::bad"][1])

    def test_unreadable_xml_is_ignored(self):
        p = Path(tempfile.mkdtemp()) / "x.xml"
        p.write_text("")
        self.assertEqual(results.parse_junit([p]), {})

    def test_collection_errors_count_but_bazel_placeholders_do_not(self):
        p = Path(tempfile.mkdtemp()) / "x.xml"
        p.write_text('<testsuites><testsuite>'
                     '<testcase classname="" name="tests.test_m"><error message="collection failure">x</error></testcase>'
                     '<testcase name="tests/test_z"><error message="exited with error code 1"/></testcase>'
                     '<testcase classname="" name="tests/test_y"><error message="exited with error code 142"/></testcase>'
                     '</testsuite></testsuites>')
        got = results.parse_junit([p])
        self.assertEqual({k: v[0] for k, v in got.items()}, {"tests.test_m::(could not be collected)": "failed"})

    def test_skip_reason_can_be_in_the_text(self):
        p = Path(tempfile.mkdtemp()) / "x.xml"
        p.write_text('<testsuite><testcase classname="a" name="T"><skipped message="Skipped">=== RUN T\n x.go:1: no certs</skipped></testcase></testsuite>')
        self.assertIn("no certs", results.parse_junit([p])["a::T"][1])

    def test_compare_groups_every_problem(self):
        native = {"a": ("passed", ""), "b": ("failed", "n"), "c": ("passed", ""), "d": ("passed", ""), "s": ("skipped", ""), "k": ("passed", "")}
        bazel = {"a": ("passed", ""), "b": ("failed", "z"), "c": ("failed", "z"), "s": ("skipped", ""), "k": ("skipped", "no net"), "new": ("failed", "q")}
        c = results.compare(native, bazel)
        self.assertEqual(c["matched"], 2)
        self.assertEqual([t for t, _ in c["already_failing"]], ["b"])
        self.assertEqual([t for t, _ in c["bazel_only_failures"]], ["c", "new"])
        self.assertEqual([t for t, _ in c["did_not_run"]], ["d", "k"])


if __name__ == "__main__":
    unittest.main()
