from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

from junit_recheck import xml_report

TOOL = Path(__file__).resolve().with_name("junit_recheck.py")
PY = [sys.executable, "-I", "-B"]
XML = '<testsuite tests="1"><testcase classname="x" name="one"/></testsuite>'


class Tests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name).resolve()
        self.repo = self.base / "repo"
        self.repo.mkdir()
        self.git("init", "--template=", "-q")
        self.src = self.repo / "tracked.txt"
        self.src.write_bytes(b"hello")
        (self.repo / ".gitignore").write_bytes(b"ignored\n")
        self.git("add", ".")
        self.git("-c", "user.name=test", "-c", "user.email=test@example.invalid",
                 "-c", "commit.gpgsign=false", "commit", "-qm", "init")
        self.report = self.base / "report.xml"
        self.receipt = self.base / "receipt.json"
        self.code = "from pathlib import Path; Path(%r).write_text(%r)" % (str(self.report), XML)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo)

    def invoke(self, mode="run", status=0, *opts):
        existing = self.receipt.exists()
        result = subprocess.run([*PY, TOOL, mode, self.receipt, "--report", self.report,
                                 *opts, "--", *PY, "-c", self.code],
                                cwd=self.repo, capture_output=True)
        self.assertEqual(result.returncode, status, (result.stdout, result.stderr))
        if status and mode == "run" and not existing:
            self.assertFalse(self.receipt.exists())
        return result.stdout

    def test_no_replay(self):
        self.code += "; Path(%r).open('x').close()" % str(self.base / "marker")
        self.invoke()
        self.invoke("check")
        for word in ("marker", "tracked.txt", "one", "hello"):
            self.assertNotIn(word, self.receipt.read_text())

    def test_dirty(self):
        self.src.write_bytes(b"new")
        status = self.git("status", "--porcelain")
        self.invoke()
        self.src.write_bytes(b"two")
        self.assertEqual(status, self.git("status", "--porcelain"))
        self.assertIn(b"files", self.invoke("check", 1))

    def test_index_only(self):
        self.src.write_bytes(b"edit")
        self.invoke()
        self.git("add", ".")
        self.assertIn(b"index", self.invoke("check", 1))

    def test_deleted(self):
        self.src.unlink()
        self.invoke()
        self.invoke("check")
        self.src.write_bytes(b"hello")
        self.invoke("check", 1)

    def test_new_file(self):
        self.invoke()
        (self.repo / "new file").write_bytes(b"new")
        self.invoke("check", 1)

    def test_explicit(self):
        p = self.repo / "ignored"
        p.write_bytes(b"a")
        self.invoke("run", 0, "--input", p)
        p.write_bytes(b"b")
        self.assertIn(b"inputs", self.invoke("check", 1, "--input", p))

    def test_variant(self):
        self.invoke()
        self.assertIn(b"variant", self.invoke("check", 1, "--variant", "debug"))

    def test_command(self):
        self.invoke()
        self.code += " "
        self.assertIn(b"command", self.invoke("check", 1))

    def test_nonzero(self):
        self.code += "; raise SystemExit(5)"
        self.invoke("run", 1)

    def test_missing(self):
        self.code = "pass"
        self.invoke("run", 2)

    def test_changed_during_run(self):
        self.code += "; Path('tracked.txt').unlink()"
        self.invoke("run", 1)

    def test_previous_xml(self):
        self.report.write_text("old")
        self.invoke("run", 2)
        self.assertEqual(self.report.read_text(), "old")

    def test_previous_receipt(self):
        self.receipt.write_bytes(b"old")
        self.invoke("run", 2)
        self.assertEqual(self.receipt.read_bytes(), b"old")
        self.assertFalse(self.report.exists())

    def test_changed_report(self):
        self.invoke()
        self.report.write_text(XML + "\n")
        self.assertIn(b"report", self.invoke("check", 1))

    def test_bad_receipt(self):
        self.invoke()
        self.receipt.write_bytes(b"{}")
        self.invoke("check", 2)

    def test_inside(self):
        self.receipt = self.repo / "ignored"
        self.invoke("run", 2)

    def test_same_count(self):
        p = self.base / "expected"
        p.write_text(XML.replace("one", "two"))
        self.assertIn(b"missing 1 extra 1", self.invoke("run", 1, "--expect", p))

    def test_nested(self):
        self.report.write_text('<testsuites tests="2">' + XML + XML.replace("one", "two")
                               + "</testsuites>")
        self.assertEqual(len(xml_report(self.report, True)[0]), 2)

    def test_invalid(self):
        for xml in ("<testsuite/>", "<broken", "<!DOCTYPE testsuite>" + XML,
                    XML.replace('tests="1"', 'tests="2"'),
                    XML.replace("one", " "), XML.replace("tests=", 'errors="1" tests='),
                    "<testsuites>" + XML * 2 + "</testsuites>",
                    XML.replace("/>", ' status="notrun"/>'),
                    XML.replace("/>", ' result="suppressed"/>'),
                    *(XML.replace("/>", "><%s/></testcase>" % tag)
                      for tag in ("failure", "error", "skipped", "unknown"))):
            with self.subTest(xml=xml):
                self.report.write_text(xml)
                with self.assertRaises((ValueError, SyntaxError)):
                    xml_report(self.report, True)
