from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest

from junit_recheck import xml_report

TOOL = Path(__file__).resolve().with_name("junit_recheck.py")
PY = [sys.executable, "-I", "-B"]
XML = '<testsuite tests="1"><testcase classname="x" name="one"/></testsuite>'


class CountTests(unittest.TestCase):
    def check(self, data, status):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.xml"
            path.write_bytes(data)
            p = subprocess.run(PY + [TOOL, "counts", path], capture_output=True)
            self.assertEqual(p.returncode, status, p.stderr)
            self.assertNotIn(b"PRIVATE", p.stdout + p.stderr)
            self.assertEqual(path.read_bytes(), data)
            if status != 2:
                return json.loads(p.stdout)

    def test_nested(self):
        data = b"""<testsuites tests="3" errors="1" failures="1" skipped="1">
<testsuite tests="2" skips="1">
<testcase><skipped/></testcase>
<testsuite failures="1"><testcase><failure/><failure/><rerunError/></testcase></testsuite>
</testsuite>
<testsuite tests="1" errors="1"><testcase><error/></testcase></testsuite>
</testsuites>"""
        result = self.check(data, 0)
        self.assertEqual(result, dict(suites=4, checked=9, issues=0, examples=[],
                                      totals=dict(tests=3, errors=1, failures=1, skipped=1)))

    def test_teardown_and_invalid(self):
        result = self.check(b'<testsuites>\n<testsuite tests="2" errors="PRIVATE" skipped="1">'
                            b'<testcase><skipped/></testcase></testsuite></testsuites>', 1)
        self.assertEqual(result["examples"], [
            dict(suite=2, line=2, field="tests", declared=2, observed=1),
            dict(suite=2, line=2, field="errors", declared=None, observed=0)])

    def test_cap(self):
        suite = b'<testsuite tests="-1"><testcase/></testsuite>'
        result = self.check(b'<testsuites>' + suite * 52 + b'</testsuites>', 1)
        self.assertEqual((result["issues"], len(result["examples"])), (52, 50))

    def test_no_attributes(self):
        data = b'<testsuite><testcase><error/><failure/></testcase></testsuite>'
        result = self.check(data, 0)
        self.assertEqual(result["checked"], 0)
        self.assertEqual(result["totals"], dict(tests=1, errors=1, failures=1, skipped=0))

    def test_invalid(self):
        for data in (b'<testsuites><testcase/></testsuites>', b'<testsuite/>',
                     b'<testsuite><testcase><testsuite/></testcase></testsuite>',
                     b'<!DOCTYPE testsuite>' + XML.encode(), XML.encode() + b'PRIVATE'):
            self.check(data, 2)


class RepeatedOutputTests(unittest.TestCase):
    def check(self, data, status):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.xml"
            path.write_bytes(data)
            p = subprocess.run(PY + [TOOL, "repeated-output", path], capture_output=True)
            self.assertEqual(p.returncode, status, p.stderr)
            self.assertNotIn(b"PRIVATE", p.stdout + p.stderr)
            self.assertEqual(path.read_bytes(), data)
            if status != 2:
                return json.loads(p.stdout)

    def test_scope(self):
        block = "<system-out>PRIVATE</system-out>"
        case = "<testcase>" + block + "<system-err>PRIVATE</system-err><system-out> PRIVATE</system-out></testcase>"
        result = self.check(("<testsuite>" + block * 2 + case * 2 + "</testsuite>").encode(), 0)
        self.assertEqual(result, dict(cases=2, checked=6, repeats=0, redundant_bytes=0, examples=[]))

    def test_parsed_text(self):
        result = self.check(("<testsuite><testcase>\n<system-err>\u00e9&amp;</system-err>\n"
                             "<system-err>other</system-err>\n<system-err><![CDATA[\u00e9&]]></system-err>"
                             "<system-out> </system-out>" "<system-out> </system-out>"
                             "</testcase></testsuite>").encode(), 1)
        self.assertEqual(result["checked"], 3)
        self.assertEqual(result["examples"], [dict(case=1, stream="system-err", first_line=2,
                                                   line=4, bytes=3)])

    def test_cap_and_chunking(self):
        block = b"<system-out>" + b"PRIVATE" * 40000 + b"</system-out>"
        result = self.check(b"<testsuite><testcase>" + block * 52 + b"</testcase></testsuite>", 1)
        self.assertEqual(len(result["examples"]), 50)
        self.assertEqual(result["repeats"], 51)
        self.assertEqual(result["redundant_bytes"], 51 * 280000)

    def test_invalid(self):
        for data in (b"<testsuite><testcase><testsuite><testcase/></testsuite></testcase></testsuite>",
                     b"<testsuite/>", b"PRIVATE", b"<!DOCTYPE testsuite>" + XML.encode(),
                     b"<testsuite><testcase><system-out><x/></system-out></testcase></testsuite>",
                     b"<testsuite><testcase><system-out>x</system-out><system-out>x</system-out>"):
            self.check(data, 2)


class CharacterTests(unittest.TestCase):
    def check(self, data, status):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.xml"
            path.write_bytes(data)
            p = subprocess.run(PY + [TOOL, "characters", path], capture_output=True)
            self.assertEqual(p.returncode, status, p.stderr)
            self.assertNotIn(b"PRIVATE", p.stdout + p.stderr)
            self.assertEqual(path.read_bytes(), data)
            if status != 2:
                return json.loads(p.stdout)

    def test_valid(self):
        xml = XML.replace("one", "PRIVATE\t\r\n\u007f\ufffd\U0001f600")
        data = xml.encode("utf-8-sig")
        self.assertEqual(self.check(data, 0), dict(report_bytes=len(data), counts={}, examples=[]))

    def test_counts(self):
        data = b"PRIVATE\r\n\x1b[31m\x00" + b"\x0b" * 23
        result = self.check(data, 1)
        self.assertEqual(result["counts"], {"U+001B": 1, "U+0000": 1, "U+000B": 23})
        self.assertEqual(len(result["examples"]), 20)
        self.assertEqual(result["examples"][0], {"offset": 9, "code": "U+001B"})

    def test_split(self):
        data = b"x" * 65535 + "\uffff\ufffeé\x08".encode()
        result = self.check(data, 1)
        self.assertEqual([x["offset"] for x in result["examples"]], [65535, 65538, 65543])
        self.assertEqual(result["counts"], {"U+FFFE": 1, "U+FFFF": 1, "U+0008": 1})

    def test_invalid_input(self):
        for data in [b"", b"PRIVATE", b"\x00\xe2", b"\xff", b"<a/>",
                     XML.replace("one", "&#27;").encode()]:
            self.check(data, 2)


class AttachmentTests(unittest.TestCase):
    def check(self, code, body, *flags):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            report = root / "reports" / "PRIVATE.xml"
            report.parent.mkdir()
            (root / "PRIVATE file.txt").write_text("PRIVATE")
            report.write_text(body, encoding="utf8")
            result = subprocess.run(PY + [TOOL, "attachments", report, *flags],
                                    cwd=root, capture_output=True)
            self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)
            self.assertEqual(result.returncode, code)
            if code != 2:
                return json.loads(result.stdout)

    def test_staging(self):
        body = XML.replace("/>", r"""><system-out><![CDATA[PRIVATE
[[ATTACHMENT|..\PRIVATE file.txt]][[ATTACHMENT|../PRIVATE file.txt]]
]]></system-out></testcase>""")
        self.assertEqual(self.check(0, body, "--root", ".", "--require")["checked"], 2)
        self.assertEqual(self.check(1, body)["findings"][0]["issue"], "outside-root")

    def test_paths(self):
        paths = ["PRIVATE", "/PRIVATE", "D:PRIVATE", "..", "../../PRIVATE", "NUL", "", "../PRIVATE file.txt/../PRIVATE file.txt"]
        markers = "".join("[[ATTACHMENT|" + p + "]]" for p in paths)
        body = XML.replace("/>", "><system-out>" + markers + "</system-out></testcase>")
        rows = self.check(1, body, "--root", ".")["findings"]
        self.assertEqual([r["issue"] for r in rows], ["missing", "unsupported-path",
                         "unsupported-path", "not-file", "outside-root", "unsupported-path",
                         "unsupported-path", "not-directory"])
        self.assertEqual(rows[-1]["marker"], 8)

    def test_require(self):
        body = XML.replace("</testsuite>", "<system-out>[[ATTACHMENT|PRIVATE]]</system-out></testsuite>")
        self.assertEqual(self.check(0, body)["checked"], 0)
        self.assertEqual(self.check(1, body, "--require")["findings"], [dict(issue="no-markers")])
        self.check(2, "<!DOCTYPE testsuite>" + XML)
        self.check(2, "<testsuite/>")
        self.check(2, XML, "--root", "PRIVATE")


class TimingTests(unittest.TestCase):
    def inspect(self, code, *docs, files=None):
        with tempfile.TemporaryDirectory() as folder:
            args = PY + [str(TOOL), "timings"]
            if files is not None:
                manifest = Path(folder) / "PRIVATE.txt"
                manifest.write_bytes(files)
                args.extend(["--files", str(manifest)])
            for index, text in enumerate(docs):
                path = Path(folder) / f"PRIVATE-{index}.xml"
                path.write_bytes(text.encode())
                args.append(str(path))
            proc = subprocess.run(args, capture_output=True)
            self.assertEqual(proc.returncode, code, proc.stderr)
            self.assertNotIn(b"PRIVATE", proc.stdout + proc.stderr)
            if code == 2:
                self.assertFalse(proc.stdout)
            else:
                return json.loads(proc.stdout)

    def test_suite_and_overrides(self):
        doc = ('<testsuite file="PRIVATE"><testcase time="0"/>'
               '<testsuite file="b"><testcase time=".2"/></testsuite>'
               '<testcase time="1e-4"/><testcase file="c &amp; d" time="12.5"/></testsuite>')
        result = self.inspect(0, doc, files=b"\xef\xbb\xbfPRIVATE\r\nb\r\nc & d\r\n")
        self.assertEqual(result["usable"], 4)
        self.assertEqual(result["samples"], [])

    def test_missing_and_different_paths(self):
        doc = '<testsuite>\n<testcase file="./PRIVATE" time="NaN"/></testsuite>'
        result = self.inspect(1, XML, doc, files=b"PRIVATE")
        self.assertEqual(result["absent_lines"], [1])
        self.assertEqual(result["samples"][1], dict(report=2, case=1, line=2,
                                                    issues=["unexpected_file", "invalid_time"]))
        self.assertEqual(result["samples"][0]["issues"], ["missing_file", "missing_time"])

    def test_no_inheritance_across_nested_suites(self):
        doc = ('<testsuite file="a"><testsuite><testcase time="0"/></testsuite>'
               '<testcase file=" " time="0"/></testsuite>')
        self.assertEqual(self.inspect(1, doc)["counts"]["missing_file"], 2)

    def test_bad_numbers_and_limits(self):
        values = ["-1", "inf", "1e999", "1_0", "1s", "1:00"] * 10
        doc = '<testsuite file="a">' + ''.join(f'<testcase time="{v}"/>' for v in values) + '</testsuite>'
        result = self.inspect(1, doc, files=b"a\n" + b"".join(f"{i}\n".encode() for i in range(55)))
        self.assertEqual(result["counts"]["invalid_time"], 60)
        self.assertEqual(result["absent_files"], 55)
        self.assertEqual(len(result["absent_lines"]), 50)
        self.assertEqual(len(result["samples"]), 50)

    def test_invalid_inputs(self):
        for manifest in (b"", b"a\na", b"a\n\n", b"\xff", b"a\0b"):
            self.inspect(2, XML, files=manifest)
        for doc in ("<testsuites><testcase/></testsuites>", "<testsuite/>", "<PRIVATE"):
            self.inspect(2, XML, doc)


class DuplicateTests(unittest.TestCase):
    def check_reports(self, code, *reports, options=()):
        with tempfile.TemporaryDirectory() as folder:
            args = PY + [str(TOOL), "duplicates", *options]
            for i, body in enumerate(reports):
                path = Path(folder) / f"PRIVATE{i}.xml"
                if body is not None:
                    path.write_bytes(body.encode())
                args.append(str(path))
            result = subprocess.run(args, capture_output=True)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)
            if code == 2:
                self.assertFalse(result.stdout)
                self.assertIn(b"report 3", result.stderr)
            else:
                return json.loads(result.stdout)

    def test_multiple_occurrences(self):
        entry = '<testcase name="PRIVATE&amp;汉"><failure>PRIVATE</failure></testcase>'
        first = '<testsuite>\n' + entry + '\n' + entry + '</testsuite>'
        last = '<testsuites><testsuite><testcase name="PRIVATE&#38;汉" classname="">' \
               '<skipped/></testcase></testsuite></testsuites>'
        result = self.check_reports(1, first, last)
        start = dict(report=1, line=2, case=1)
        self.assertEqual(result, dict(key="classname+name", cases=3, unique=1, duplicates=[
            dict(first=start, repeat=dict(report=1, line=3, case=2)),
            dict(first=start, repeat=dict(report=2, line=1, case=1))]))

    def test_name_only(self):
        pair = XML, XML.replace('"x"', '"PRIVATE"')
        self.assertEqual(self.check_reports(0, *pair)["unique"], 2)
        self.assertEqual(self.check_reports(1, *pair, options=("--name-only",))["unique"], 1)

    def test_no_partial_result(self):
        for bad in (None, XML[:-2], XML.replace("one", " "), "<!DOCTYPE testsuite>" + XML):
            self.check_reports(2, XML, XML, bad)


class SizeTests(unittest.TestCase):
    def measure(self, body, *args, code=0):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "PRIVATE.xml"
            path.write_bytes(body.encode())
            result = subprocess.run(PY + [str(TOOL), "sizes", str(path), *args],
                                    capture_output=True)
            self.assertEqual(result.returncode, code, result.stderr)
            self.assertNotIn(b"PRIVATE", result.stdout + result.stderr)
            if code == 2:
                self.assertEqual(result.stdout, b"")
                return
            output = json.loads(result.stdout)
            self.assertEqual(output["report_bytes"], len(body.encode()))
            return output

    def test_decoded_bytes_and_numbering(self):
        body = ('<testsuites><testsuite><testcase name="a"/><testcase name="b">'
                '<failure message="&amp;&#x1f680;">x<![CDATA[ab]]>c</failure>'
                '</testcase></testsuite></testsuites>')
        stats = self.measure(body, "--max-field-bytes", "4", code=1)
        self.assertEqual(stats["cases"], 2)
        self.assertEqual(stats["peaks"]["failure@message"], dict(case=2, bytes=5))
        self.assertEqual(stats["peaks"]["failure.text"]["bytes"], 4)
        self.assertEqual(stats["exceeded"], ["failure@message"])

    def test_report_limit(self):
        self.measure(XML, "--max-report-bytes", str(len(XML)))
        stats = self.measure(XML, "--max-report-bytes", "0", code=1)
        self.assertEqual(stats["exceeded"], ["report_bytes"])
        self.measure(XML, "--max-field-bytes", "-1", code=2)

    def test_chunks_and_repeated_output(self):
        body = ('<testsuite><testcase><system-out>' + 'x' * 600000
                + '</system-out><system-out>more</system-out></testcase></testsuite>')
        result = self.measure(body, "--max-field-bytes", "600000")
        self.assertEqual(result["peaks"]["system-out.text"]["bytes"], 600000)

    def test_redaction(self):
        result = self.measure('<testsuite><PRIVATE PRIVATE="PRIVATE">PRIVATE</PRIVATE>'
                              '<testcase name="PRIVATE"/></testsuite>')
        self.assertEqual(result["peaks"]["other@other"], dict(case=None, bytes=7))

    def test_invalid(self):
        for body in ("<PRIVATE/>", "<testsuite/>", XML[:-1], "<!DOCTYPE testsuite>" + XML,
                     '<?xml version="1.0" encoding="latin1"?>' + XML,
                     XML.replace("testcase", 'testcase xmlns="PRIVATE"'),
                     "<testsuite>" * 257 + XML + "</testsuite>" * 257):
            self.measure(body, code=2)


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


class Inventory(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)
        self.one = self.base / "one.xml"
        self.two = self.base / "two.xml"
        self.ref = self.base / "all.xml"
        self.one.write_text(XML)
        self.two.write_text(XML.replace("one", "two"))
        self.ref.write_text("<testsuites>" + XML + self.two.read_text() + "</testsuites>")

    def verify(self, code, message, *pairs):
        cmd = [*PY, TOOL, "inventory", "--expect", self.ref, "--total", "2"]
        for label, path in pairs:
            cmd.extend(["--shard", label, path])
        result = subprocess.run(cmd, cwd=self.base, capture_output=True)
        self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
        self.assertIn(message, result.stdout + result.stderr)

    def test_reverse(self):
        self.verify(0, b"2 passing", ("2/2", self.two), ("1/2", self.one))

    def test_missing(self):
        self.verify(1, b"missing shards 1 first 2", ("1/2", self.one))

    def test_empty(self):
        self.verify(1, b"missing shards 2")

    def test_duplicate(self):
        self.verify(1, b"duplicate shard", ("1/2", self.one), ("01/2", self.two))

    def test_inconsistent(self):
        self.verify(1, b"inconsistent", ("1/3", self.one))

    def test_range(self):
        self.verify(1, b"out of range", ("0/2", self.one))

    def test_overlap(self):
        self.verify(1, b"overlapping cases", ("1/2", self.one), ("2/2", self.one))

    def test_wrong_roster(self):
        self.two.write_text(XML.replace("one", "three"))
        self.verify(1, b"missing 1 extra 1", ("1/2", self.one), ("2/2", self.two))

    def test_bad_xml(self):
        self.two.write_text("<broken")
        self.verify(2, b"Cannot verify shard 2", ("1/2", self.one), ("2/2", self.two))

    def test_self(self):
        self.verify(2, b"separate reference", ("1/2", self.ref), ("2/2", self.two))

    def test_malformed_id(self):
        self.verify(2, b"expected --shard", ("1", self.one))


class Comparison(unittest.TestCase):
    def compare(self, code, message, current, baseline=None, show=False):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "current.xml"
            path.write_text(current)
            cmd = [*PY, TOOL, self.command, path]
            if baseline:
                base = path.with_name("base.xml")
                base.write_text(baseline)
                cmd.extend(["--baseline", base])
            if show:
                cmd.append("--show-cases")
            result = subprocess.run(cmd, capture_output=True)
            self.assertEqual(result.returncode, code, (result.stdout, result.stderr))
            self.assertIn(message, result.stdout + result.stderr)
            return result.stdout


class Skips(Comparison):
    command = "skips"
    skip = XML.replace("/>", '><skipped type="pytest.skip" message="private"/></testcase>')
    xfail = skip.replace("pytest.skip", "pytest.xfail")

    def test_new(self):
        out = self.compare(1, b"skip 0 xfail 1", self.xfail)
        self.assertNotIn(b"one", out)
        self.assertNotIn(b"private", out)

    def test_known(self):
        self.compare(0, b"new 0 changed 0", self.skip, self.skip)

    def test_swapped(self):
        before = '<testsuites skipped="2">' + self.skip + self.xfail.replace("one", "two") + "</testsuites>"
        after = '<testsuites skipped="2">' + self.xfail + self.skip.replace("one", "two") + "</testsuites>"
        out = self.compare(1, b"changed 2", after, before, True)
        self.assertIn(b'"name": "one"', out)
        self.assertNotIn(b"private", out)

    def test_cleared(self):
        self.compare(0, b"cleared 1", XML, self.skip)

    def test_roster(self):
        self.compare(1, b"roster mismatch", XML, self.skip.replace("one", "two"))

    def test_unknown(self):
        self.compare(2, b"Expected pytest", self.skip.replace("pytest.skip", "unknown"))

    def test_duplicate(self):
        self.compare(2, b"Multiple skip", self.skip.replace("<skipped ", "<skipped/><skipped "))

    def test_counts(self):
        for key in ("skips", "skipped"):
            self.compare(2, b"skip count mismatch", self.skip.replace("tests=", key + '="0" tests='))

    def test_not_clean(self):
        for tag in ("failure", "flakyError", "error"):
            self.compare(2, b"unknown:", self.skip.replace("</testcase>", f"<{tag}/></testcase>"))

    def test_legacy_skips_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.xml"
            path.write_text(XML.replace("tests=", 'skips="1" tests='))
            with self.assertRaisesRegex(ValueError, "Nonzero"):
                xml_report(path, True)


class Retries(Comparison):
    command = "retries"
    flaky = XML.replace("/>", "><flakyFailure/><flakyError/></testcase>")

    def test_clean(self):
        self.compare(0, b"recovered 0", XML)

    def test_recovered(self):
        out = self.compare(1, b"recovered 1 retry markers 2", self.flaky)
        self.assertNotIn(b"one", out)

    def test_known(self):
        self.compare(0, b'"name": "one"', self.flaky, self.flaky, True)

    def test_reduced(self):
        self.compare(0, b"decreased 1", XML, self.flaky)

    def test_increased(self):
        self.compare(1, b"increased 1", self.flaky, self.flaky.replace("<flakyError/>", ""))

    def test_swapped(self):
        before = "<testsuites>" + XML + self.flaky.replace("one", "two") + "</testsuites>"
        after = "<testsuites>" + self.flaky + XML.replace("one", "two") + "</testsuites>"
        self.compare(1, b"increased 1 decreased 1", after, before)

    def test_drift(self):
        self.compare(1, b"roster mismatch", XML, XML.replace("one", "two"))

    def test_unresolved(self):
        for tag in ("failure", "error", "rerunError", "rerunFailure", "skipped"):
            self.compare(2, b"Nonpassing", self.flaky.replace("flakyFailure", tag))

    def test_partial(self):
        self.compare(2, b"partial: retry markers seen 2", self.flaky.replace('tests="1"', 'tests="2"'))

    def test_receipt_still_strict(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "report.xml"
            path.write_text(self.flaky)
            with self.assertRaisesRegex(ValueError, "Recovered failures"):
                xml_report(path, True)
