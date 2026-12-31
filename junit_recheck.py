"""Check a fresh JUnit run against Git inputs and an optional case roster."""
import argparse
import hashlib
import json
import math
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
from xml.etree import ElementTree as ET
from xml.parsers import expat


def digest(value):
    return hashlib.sha256(json.dumps(value, separators=(",", ":"),
                                     sort_keys=True).encode()).hexdigest()


def regular(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
        raise ValueError("Expected a regular file")
    return info


def contents(path):
    info = regular(path)
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(262144), b""):
            h.update(chunk)
    return info.st_mode, h.hexdigest()


def git(*args):
    return subprocess.check_output(["git", *args], stderr=subprocess.PIPE)


def checkout():
    if any(k in os.environ for k in ("GIT_DIR", "GIT_INDEX_FILE", "GIT_WORK_TREE",
                                     "GIT_COMMON_DIR", "GIT_OBJECT_DIRECTORY")):
        raise ValueError("Use a normal Git environment")
    if git("rev-parse", "--show-prefix").strip(b"\r\n"):
        raise ValueError("Run from the checkout root")
    head = git("rev-parse", "--verify", "HEAD").strip().decode("ascii")
    index = git("ls-files", "--stage", "-v", "-z")
    paths = set()
    for entry in index.split(b"\0")[:-1]:
        meta, name = entry.split(b"\t", 1)
        flag, mode, _, stage = meta.split()
        if flag != b"H" or mode not in (b"100644", b"100755") or stage != b"0":
            raise ValueError("Unsupported index flags, conflict, link or submodule")
        paths.add(name)
    paths.update(git("ls-files", "--others", "--exclude-standard", "-z").split(b"\0")[:-1])
    files = []
    for raw in sorted(paths):
        name = raw.decode("utf8") if os.name == "nt" else os.fsdecode(raw)
        path = Path(name)
        if path.anchor or ".." in path.parts or not path.parts:
            raise ValueError("Unexpected Git path")
        try:
            for parent in reversed(path.parents):
                info = parent.lstat()
                if not stat.S_ISDIR(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
                    raise ValueError("Unsupported directory link or non-directory")
            item = contents(path)
        except FileNotFoundError:
            item = None
        files.append((name, item))
    return dict(location=digest(str(Path.cwd())), head=digest(head),
                index=hashlib.sha256(index).hexdigest(), files=digest(files))


def suite_root(path):
    regular(path)
    with path.open("rb") as stream:
        data = stream.read(16777217)
    if len(data) > 16777216 or b"\0" in data or b"<!DOCTYPE" in data:
        raise ValueError("Expected DTD-free UTF-8 XML up to 16 MiB")
    root = ET.fromstring(data.decode("utf-8-sig"))
    if root.tag not in ("testsuite", "testsuites"):
        raise ValueError("Expected a JUnit suite")
    return root, data


def xml_report(path, require_pass, attempts=None, *, skips=None):
    root, data = suite_root(path)
    cases = set()
    pending = [(root, None, 0)]
    counters = ("errors", "failures", "disabled")
    if skips is None:
        counters += ("skipped", "skips")
    while pending:
        suite, start, previous = pending.pop()
        if start is not None:
            if "tests" in suite.attrib and int(suite.get("tests")) != len(cases) - start:
                raise ValueError("JUnit suite count mismatch")
            if skips is not None:
                for attr in ("skipped", "skips"):
                    if attr in suite.attrib and int(suite.get(attr)) != len(skips) - previous:
                        raise ValueError("JUnit skip count mismatch")
            continue
        pending.append((suite, len(cases), len(skips) if skips is not None else 0))
        if require_pass and any(int(suite.get(k, "0")) != 0 for k in counters):
            raise ValueError("Nonzero JUnit failures, errors or skips")
        for node in suite:
            if node.tag in ("testsuite", "testsuites"):
                pending.append((node, None, 0))
            elif node.tag == "testcase":
                key = node.get("classname", ""), node.get("name", "")
                if not key[1].strip() or key in cases:
                    raise ValueError("Unnamed or duplicate testcase")
                allowed = ("properties", "system-out", "system-err")
                if skips is not None:
                    entries = node.findall("skipped")
                    if len(entries) > 1:
                        raise ValueError("Multiple skip markers")
                    if entries:
                        kind = entries[0].get("type")
                        if kind not in ("pytest.skip", "pytest.xfail"):
                            raise ValueError("Expected pytest.skip or pytest.xfail")
                        skips[key] = kind
                    allowed += ("skipped",)
                markers = ("flakyFailure", "flakyError")
                count = sum(c.tag in markers for c in node)
                if attempts is not None:
                    attempts[key] = count
                    allowed += markers
                elif count and require_pass:
                    raise ValueError("Recovered failures found. Inspect with retries")
                if require_pass and (node.get("status", "passed") not in ("passed", "run", "success")
                                     or node.get("result", "completed") != "completed"
                                     or any(c.tag not in allowed
                                            for c in node)):
                    raise ValueError("Nonpassing or unsupported testcase")
                cases.add(key)
            elif node.tag not in ("properties", "system-out", "system-err"):
                raise ValueError("Unsupported JUnit element")
    if not cases:
        raise ValueError("No testcases")
    return cases, hashlib.sha256(data).hexdigest()


def snapshot(args, cmd):
    state = checkout()
    state["command"] = digest(cmd)
    state["variant"] = digest(args.variant)
    state["inputs"] = digest([(str(p.absolute()), contents(p)) for p in args.input])
    expected = xml_report(args.expect, False)[0] if args.expect else None
    state["expect"] = digest(sorted(expected) if expected else None)
    state["report_path"] = digest(str(args.report.absolute()))
    return state, expected


def outside(path):
    if Path.cwd() in path.resolve().parents or path.resolve() == Path.cwd():
        raise ValueError("Keep report and receipt outside the checkout")


def execute(args, cmd):
    outside(args.report)
    outside(args.receipt)
    if args.report.resolve() == args.receipt.resolve():
        raise ValueError("Use distinct output paths")
    before, expected = snapshot(args, cmd)
    if args.mode == "run":
        if any(os.path.lexists(p) for p in (args.report, args.receipt)):
            raise ValueError("Use new report and receipt paths for each run")
        result = subprocess.run(cmd)
        if result.returncode:
            print("failed", result.returncode)
            return 1
        after, _ = snapshot(args, cmd)
        if before != after:
            print("stale: inputs changed during run")
            return 1
    cases, report_hash = xml_report(args.report, True)
    if expected is not None and cases != expected:
        print("stale: missing", len(expected - cases), "extra", len(cases - expected))
        return 1
    record = dict(version=1, count=len(cases), report=report_hash, **before)
    if args.mode == "run":
        with args.receipt.open("x", encoding="ascii") as stream:
            json.dump(record, stream, sort_keys=True, indent=2)
            stream.write("\n")
        print("recorded", len(cases), "passing cases")
        return 0
    regular(args.receipt)
    with args.receipt.open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("Invalid receipt size")
    old = json.loads(raw.decode("ascii"))
    if (not isinstance(old, dict) or old.keys() != record.keys() or type(old["version"]) is not int or old["version"] != 1
            or type(old["count"]) is not int or old["count"] <= 0
            or any(not isinstance(old[k], str) or len(old[k]) != 64
                   or any(x not in "0123456789abcdef" for x in old[k])
                   for k in record if k not in ("count", "version"))):
        raise ValueError("Invalid receipt")
    changed = sorted(k for k in record if old[k] != record[k])
    if changed:
        print("stale:", ", ".join(changed))
        return 1
    print("current", len(cases), "passing cases")
    return 0


def inventory(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py inventory", allow_abbrev=False,
                                     description="Compare disjoint JUnit shards with a reference.")
    parser.add_argument("--expect", required=True, type=Path)
    parser.add_argument("--total", type=int, required=True)
    parser.add_argument("--shard", nargs=2, metavar=("N/M", "XML"), action="append", default=[])
    args = parser.parse_args(argv)
    if not 1 <= args.total <= 10000:
        parser.error("expected --total in 1..10000")
    reports = {}
    for label, path in args.shard:
        number, _, total = label.partition("/")
        if not all(x.isascii() and x.isdecimal() and 1 <= len(x) <= 5 for x in (number, total)):
            parser.error("expected --shard N/M FILE")
        i = int(number)
        if int(total) != args.total:
            print("inconsistent shard total", label)
            return 1
        if not 1 <= i <= args.total:
            print("out of range shard", label)
            return 1
        if i in reports:
            print("duplicate shard", i)
            return 1
        reports[i] = Path(path)
    missing = sorted(set(range(1, args.total + 1)) - reports.keys())
    if missing:
        print("missing shards", len(missing), "first", missing[0])
        return 1
    expected = xml_report(args.expect, False)[0]
    seen = set()
    for i in sorted(reports):
        try:
            if reports[i].samefile(args.expect):
                raise ValueError("Use a separate reference")
            part = xml_report(reports[i], True)[0]
        except (OSError, ValueError, ET.ParseError, LookupError) as exc:
            raise ValueError("Cannot verify shard %d: %s" % (i, exc)) from exc
        overlap = len(seen & part)
        if overlap:
            print("overlapping cases", overlap, "in shard", i)
            return 1
        seen.update(part)
    if seen != expected:
        print("roster mismatch: missing", len(expected - seen), "extra", len(seen - expected))
        return 1
    print("complete", args.total, "shards", len(seen), "passing cases")
    return 0


def retries(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py retries", allow_abbrev=False,
                                     description="Find recovered failures in passing JUnit cases.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--show-cases", action="store_true")
    args = parser.parse_args(argv)

    def read(path, label):
        attempts = {}
        try:
            xml_report(path, True, attempts)
        except (ValueError, OSError, ET.ParseError, LookupError):
            print(label, "partial: retry markers seen", sum(attempts.values()))
            raise
        print(label, "cases", len(attempts), "recovered", sum(n > 0 for n in attempts.values()),
              "retry markers", sum(attempts.values()))
        return attempts

    current = read(args.report, "current")
    if args.baseline:
        if args.report.samefile(args.baseline):
            raise ValueError("Use a separate baseline")
        base = read(args.baseline, "baseline")
        if base.keys() != current.keys():
            print("roster mismatch: missing", len(base.keys() - current.keys()),
                  "extra", len(current.keys() - base.keys()))
            return 1
    else:
        base = dict.fromkeys(current, 0)
    increases = 0
    decreases = 0
    for key in sorted(current):
        old, new = base[key], current[key]
        increases += new > old
        decreases += new < old
        if args.show_cases and (old or new):
            print(json.dumps({"class": key[0], "name": key[1], "before": old, "after": new}))
    print("increased", increases, "decreased", decreases)
    return int(increases > 0)


def skips(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py skips", allow_abbrev=False,
                                     description="Compare pytest skip and xfail markers by case.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--show-cases", action="store_true")
    args = parser.parse_args(argv)
    current, base = {}, {}
    cases, _ = xml_report(args.report, True, skips=current)
    if args.baseline:
        if args.report.samefile(args.baseline):
            raise ValueError("Use a separate baseline")
        expected, _ = xml_report(args.baseline, True, skips=base)
        if cases != expected:
            print("roster mismatch: missing", len(expected - cases), "extra", len(cases - expected))
            return 1
    added = current.keys() - base.keys()
    changed = {key for key in current.keys() & base.keys() if current[key] != base[key]}
    cleared = base.keys() - current.keys()
    xfails = sum(kind == "pytest.xfail" for kind in current.values())
    print("cases", len(cases), "skip", len(current) - xfails, "xfail", xfails)
    print("new", len(added), "changed", len(changed), "cleared", len(cleared))
    if args.show_cases:
        for key in sorted(added | changed | cleared):
            print(json.dumps(dict(classname=key[0], name=key[1], before=base.get(key),
                                  after=current.get(key))))
    return int(bool(added or changed))


class SuiteCounts:
    """Compare each suite with the change in global counts over its subtree."""
    fields = {"tests": "tests", "errors": "errors", "failures": "failures",
              "skipped": "skipped", "skips": "skipped"}
    outcomes = {"error": "errors", "failure": "failures", "skipped": "skipped"}

    def __init__(self):
        self.stack = []
        self.totals = dict.fromkeys(self.fields.values(), 0)
        self.results = set()
        self.checked = self.issues = self.suites = 0
        self.examples = []

    def start(self, tag, attrs, parent, line):
        if tag in ("testsuite", "testsuites"):
            if parent not in (None, "testsuite", "testsuites"):
                raise ValueError
            self.suites += 1
            declared = {k: attrs[k] for k in self.fields if k in attrs}
            self.stack.append((self.suites, line, declared, self.totals.copy()))
        elif tag == "testcase":
            if parent != "testsuite":
                raise ValueError
            self.totals["tests"] += 1
            self.results.clear()
        elif parent == "testcase" and tag in self.outcomes and tag not in self.results:
            self.results.add(tag)
            self.totals[self.outcomes[tag]] += 1

    def end(self, tag):
        if tag not in ("testsuite", "testsuites"):
            return
        suite, line, declared, before = self.stack.pop()
        for field, raw in declared.items():
            self.checked += 1
            key = self.fields[field]
            observed = self.totals[key] - before[key]
            value = int(raw) if re.fullmatch("[0-9]{1,18}", raw) else None
            if value != observed:
                self.issues += 1
                if len(self.examples) < 50:
                    self.examples.append(dict(suite=suite, line=line, field=field,
                                              declared=value, observed=observed))


def counts(argv):
    parser = argparse.ArgumentParser(description="Compare declared JUnit counts with case elements.",
                                     allow_abbrev=False)
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    audit = SuiteCounts()
    try:
        measure_report(args.report, audit=audit)
    except (OSError, ValueError, RuntimeError, LookupError, expat.ExpatError):
        print("Cannot inspect report. Check XML and suite structure.", file=sys.stderr)
        return 2
    print(json.dumps(dict(suites=audit.suites, totals=audit.totals, checked=audit.checked,
                          issues=audit.issues, examples=audit.examples)))
    return int(bool(audit.issues))


def repeated_output(argv):
    parser = argparse.ArgumentParser(description="Find repeated output blocks within each test.",
                                     allow_abbrev=False)
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    seen = {}
    examples = []
    current = checked = repeats = redundant = 0

    def visit(case, stream, line, size, fingerprint):
        nonlocal current, checked, repeats, redundant
        if case != current:
            current = case
            seen.clear()
        checked += 1
        key = stream, size, fingerprint
        if key not in seen:
            seen[key] = line
            return
        repeats += 1
        redundant += size
        if len(examples) < 50:
            examples.append(dict(case=case, stream=stream, first_line=seen[key],
                                 line=line, bytes=size))

    try:
        report = measure_report(args.report, visit_output=visit)
    except (OSError, ValueError, RuntimeError, LookupError, expat.ExpatError):
        print("Cannot inspect report. Check XML and output structure.", file=sys.stderr)
        return 2
    print(json.dumps(dict(cases=report["cases"], checked=checked, repeats=repeats,
                          redundant_bytes=redundant, examples=examples)))
    return int(bool(repeats))


def measure_report(path, visit_case=None, *, visit_timing=None, visit_output=None, audit=None):
    """Stream a diagnostic report, optionally visiting testcase start tags."""
    limit = 128 * 1024 * 1024
    if regular(path).st_size > limit:
        raise ValueError
    labels = {"failure", "error", "system-out", "system-err", "skipped", "property",
              "testsuites", "testsuite", "testcase"}
    stack = []
    peaks = {}
    cases = 0

    capture = None

    def record(label, case, size):
        if label not in peaks or size > peaks[label]["bytes"]:
            peaks[label] = {"case": case, "bytes": size}

    def reject(*args):
        raise ValueError

    def declaration(version, encoding, standalone):
        if encoding and encoding.lower() not in ("utf-8", "utf8"):
            raise ValueError

    def start(tag, attrs):
        nonlocal cases, capture
        if capture is not None:
            raise ValueError
        if not stack and tag not in ("testsuite", "testsuites"):
            raise ValueError
        if len(stack) >= 256 or ":" in tag or any(":" in k or k == "xmlns" for k in attrs):
            raise ValueError
        if audit is not None:
            audit.start(tag, attrs, stack[-1][0] if stack else None, parser.CurrentLineNumber)
        case = stack[-1][1] if stack else None
        suite_file = stack[-1][3] if stack else ""
        if tag == "testsuite":
            suite_file = attrs.get("file", "")
        if tag == "testcase":
            if (visit_timing or visit_output) and (not stack or stack[-1][0] != "testsuite"):
                raise ValueError
            if visit_output and case is not None:
                raise ValueError
            cases += 1
            case = cases
            if visit_timing is not None:
                visit_timing(attrs, case, parser.CurrentLineNumber, suite_file)
            if visit_case is not None:
                visit_case(attrs, case, parser.CurrentLineNumber)
        label = tag if tag in labels else "other"
        if visit_output and stack and stack[-1][0] == "testcase" and tag in ("system-out", "system-err"):
            capture = [hashlib.sha256(), False, parser.CurrentLineNumber]
        stack.append([label, case, 0, suite_file])
        for key, value in attrs.items():
            field = key if key in ("message", "value", "name", "classname") else "other"
            record(label + "@" + field, case, len(value.encode()))

    def data(text):
        if stack:
            chunk = text.encode()
            stack[-1][2] += len(chunk)
            if capture is not None:
                capture[0].update(chunk)
                capture[1] |= bool(text.strip())

    def end(tag):
        nonlocal capture
        if audit is not None:
            audit.end(tag)
        label, case, count, _ = stack.pop()
        if capture is not None:
            hasher, nonblank, line = capture
            if nonblank:
                visit_output(case, label, line, count, hasher.digest())
            capture = None
        if count:
            record(label + ".text", case, count)

    parser = expat.ParserCreate("UTF-8")
    parser.XmlDeclHandler = declaration
    parser.StartDoctypeDeclHandler = reject
    parser.StartElementHandler = start
    parser.CharacterDataHandler = data
    parser.EndElementHandler = end
    total = 0
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(262144), b""):
            total += len(chunk)
            if total > limit or b"\x00" in chunk:
                raise ValueError
            parser.Parse(chunk, False)
    parser.Parse(b"", True)
    if not cases:
        raise ValueError
    return dict(report_bytes=total, cases=cases, peaks=peaks)


def timings(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py timings", allow_abbrev=False,
                                     description="Check JUnit timing data against split input files.")
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--files", type=Path, help="UTF-8 manifest, one exact path per line")
    args = parser.parse_args(argv)
    expected = {}
    if args.files is not None:
        try:
            limit = 16 * 1024 * 1024
            if regular(args.files).st_size > limit:
                raise ValueError
            with args.files.open("rb") as stream:
                data = stream.read(limit + 1)
            if len(data) > limit or b"\0" in data:
                raise ValueError
            lines = data.decode("utf-8-sig").replace("\r\n", "\n").removesuffix("\n").split("\n")
            for number, name in enumerate(lines, 1):
                if not name.strip() or "\r" in name or name in expected:
                    raise ValueError
                expected[name] = number
        except (ValueError, OSError):
            print("Cannot read file list. Check size, encoding, blanks and duplicates.", file=sys.stderr)
            return 2

    seen = set()
    samples = []
    counts = dict(missing_file=0, unexpected_file=0, missing_time=0, invalid_time=0)
    cases = usable = 0

    def visit(attrs, case, line, suite_file):
        nonlocal cases, usable
        cases += 1
        issues = []
        name = attrs.get("file", suite_file)
        if not name.strip():
            issues.append("missing_file")
        elif expected and name not in expected:
            issues.append("unexpected_file")
        elif expected:
            seen.add(name)
        duration = attrs.get("time", "").strip()
        if not duration:
            issues.append("missing_time")
        elif (not re.fullmatch(r"[+]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[Ee][+-]?[0-9]+)?", duration)
              or not math.isfinite(float(duration))):
            issues.append("invalid_time")
        if not issues:
            usable += 1
        else:
            for key in issues:
                counts[key] += 1
            if len(samples) < 50:
                samples.append(dict(report=index, case=case, line=line, issues=issues))

    for index, path in enumerate(args.reports, 1):
        try:
            measure_report(path, visit_timing=visit)
        except (OSError, ValueError, expat.ExpatError, LookupError, OverflowError):
            print(f"Cannot inspect report {index}. Check XML and size.", file=sys.stderr)
            return 2
    absent = [number for name, number in expected.items() if name not in seen]
    print(json.dumps(dict(cases=cases, usable=usable, counts=counts, samples=samples,
                          expected_files=len(expected), absent_files=len(absent),
                          absent_lines=absent[:50])))
    return int(usable != cases or bool(absent))


def duplicates(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py duplicates", allow_abbrev=False,
                                     description="Locate repeated test identities across XML reports.")
    parser.add_argument("reports", nargs="+", type=Path)
    parser.add_argument("--name-only", action="store_true", help="ignore classname")
    args = parser.parse_args(argv)
    seen = {}
    repeats = []

    def visit(attrs, case, line):
        name = attrs.get("name", "")
        if not name.strip():
            raise ValueError
        key = name if args.name_only else (attrs.get("classname", ""), name)
        here = dict(report=index, case=case, line=line)
        if key in seen:
            repeats.append(dict(first=seen[key], repeat=here))
        else:
            seen[key] = here

    for index, path in enumerate(args.reports, 1):
        try:
            measure_report(path, visit)
        except (OSError, ValueError, expat.ExpatError, LookupError, OverflowError):
            print(f"Cannot inspect report {index}. Check XML, size and case names.", file=sys.stderr)
            return 2
    print(json.dumps(dict(key="name" if args.name_only else "classname+name",
                          cases=len(seen) + len(repeats), unique=len(seen), duplicates=repeats)))
    return int(bool(repeats))


def attachment_issue(root, base, name):
    parts = list(base.parts)
    name = name.replace("\\", "/")
    if not name or name.startswith("/") or ":" in name or name.endswith("/"):
        return "unsupported-path"
    target = root / base
    for part in name.split("/"):
        if not target.is_dir():
            return "not-directory"
        if part in ("", "."):
            continue
        if part == "..":
            if not parts:
                return "outside-root"
            parts.pop()
            target = target.parent
            continue
        if part.endswith((" ", ".")) or re.fullmatch(
                r"(?i)(con|prn|aux|nul|com[0-9¹²³]|lpt[0-9¹²³])(?:\..*)?", part):
            return "unsupported-path"
        target = target / part
        parts.append(part)
        try:
            info = target.lstat()
        except (FileNotFoundError, NotADirectoryError):
            return "missing"
        except OSError:
            return "unreadable"
        if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 1024:
            return "link"
    if not target.is_file():
        return "not-file"
    return None


def marker_paths(text):
    prefix = "[[ATTACHMENT|"
    for line in text.split("\n"):
        start = 0
        while True:
            pos = line.find(prefix, start)
            if pos < 0:
                break
            pos += len(prefix)
            end = line.find("]]", pos)
            if end < 0:
                break
            yield line[pos:end]
            start = end + 2


def attachments(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py attachments", allow_abbrev=False,
                                     description="Check relative JUnit attachment markers in a staged tree.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--root", type=Path, help="staging root (default: report directory)")
    parser.add_argument("--require", action="store_true", help="fail if no markers are present")
    args = parser.parse_args(argv)
    try:
        root = (args.root or args.report.parent).resolve(strict=True)
        base = args.report.parent.resolve(strict=True).relative_to(root)
        suite = suite_root(args.report)[0]
        findings = []
        checked = 0
        cases = 0
        for cases, case in enumerate(suite.iter("testcase"), 1):
            marker = 0
            for out in case.findall("system-out"):
                for name in marker_paths(out.text or ""):
                    marker += 1
                    checked += 1
                    issue = attachment_issue(root, base, name)
                    if issue:
                        findings.append(dict(case=cases, marker=marker, issue=issue))
        if not cases:
            raise ValueError
    except (OSError, ValueError, RuntimeError, LookupError, ET.ParseError):
        print("Cannot inspect report. Check XML and staging root.", file=sys.stderr)
        return 2
    if args.require and not checked:
        findings.append(dict(issue="no-markers"))
    print(json.dumps(dict(cases=cases, checked=checked, findings=findings)))
    return int(bool(findings))


def scan_characters(path):
    """Count literal XML 1.0 exclusions before an XML parser can stop at the first."""
    import codecs
    from collections import Counter

    limit = 128 * 1024 * 1024
    if regular(path).st_size > limit:
        raise ValueError
    forbidden = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]")
    decoder = codecs.getincrementaldecoder("utf-8")()
    counts = Counter()
    examples = []
    total = 0
    with path.open("rb") as stream:
        while True:
            data = stream.read(65536)
            start = total - len(decoder.getstate()[0])
            total += len(data)
            if total > limit:
                raise ValueError
            text = decoder.decode(data, final=not data)
            if not data:
                break
            counts.update(forbidden.findall(text))
            if len(examples) < 20:
                for match in forbidden.finditer(text):
                    offset = start + len(text[:match.start()].encode("utf-8"))
                    examples.append(dict(offset=offset, code=f"U+{ord(match[0]):04X}"))
                    if len(examples) == 20:
                        break
    return dict(report_bytes=total, examples=examples,
                counts={f"U+{ord(key):04X}": n for key, n in counts.items()})


def characters(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py characters", allow_abbrev=False,
                                     description="Locate forbidden literal XML 1.0 characters")
    parser.add_argument("report", type=Path)
    args = parser.parse_args(argv)
    try:
        result = scan_characters(args.report)
        if not result["counts"]:
            measure_report(args.report)
    except (OSError, ValueError, expat.ExpatError, LookupError, OverflowError):
        print("Cannot check input. Check UTF-8, JUnit structure and limits.", file=sys.stderr)
        return 2
    print(json.dumps(result, sort_keys=True))
    return int(bool(result["counts"]))



def sizes(argv):
    parser = argparse.ArgumentParser(prog="junit_recheck.py sizes", allow_abbrev=False,
                                     description="Measure JUnit payloads without showing values.")
    parser.add_argument("report", type=Path)
    parser.add_argument("--max-report-bytes", type=int)
    parser.add_argument("--max-field-bytes", type=int)
    args = parser.parse_args(argv)
    if any(n is not None and n < 0 for n in (args.max_report_bytes, args.max_field_bytes)):
        parser.error("byte limits must be nonnegative")
    try:
        result = measure_report(args.report)
    except (OSError, ValueError, expat.ExpatError, LookupError, OverflowError):
        print("Cannot measure report. Check format and size.", file=sys.stderr)
        return 2
    exceeded = []
    if args.max_report_bytes is not None and result["report_bytes"] > args.max_report_bytes:
        exceeded.append("report_bytes")
    if args.max_field_bytes is not None:
        exceeded.extend(sorted(k for k, v in result["peaks"].items()
                               if v["bytes"] > args.max_field_bytes))
    print(json.dumps(dict(result, exceeded=exceeded), sort_keys=True))
    return int(bool(exceeded))


def main(argv):
    commands = {"inventory": inventory, "retries": retries, "skips": skips, "sizes": sizes,
                "duplicates": duplicates, "timings": timings, "attachments": attachments,
                "counts": counts, "characters": characters, "repeated-output": repeated_output}
    if argv and argv[0] in commands:
        try:
            return commands[argv[0]](argv[1:])
        except (OSError, ValueError, ET.ParseError, LookupError) as exc:
            print("unknown:", ascii(str(exc)), file=sys.stderr)
            return 2
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False,
                                     epilog="Append -- and the exact test command in both modes. "
                                            "See inventory, retries, skips, duplicates, timings, attachments, counts, characters, repeated-output or sizes with --help")
    parser.add_argument("mode", choices=["run", "check"])
    parser.add_argument("receipt", type=Path)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--expect", type=Path, help="reference JUnit XML for exact case selection")
    parser.add_argument("--variant", default="")
    parser.add_argument("--input", action="append", default=[], type=Path)
    pos = argv.index("--") if "--" in argv else len(argv)
    args = parser.parse_args(argv[:pos])
    cmd = argv[pos + 1:]
    if not cmd or not cmd[0]:
        parser.error("Append -- COMMAND [ARGS...]")
    try:
        return execute(args, cmd)
    except (OSError, ValueError, subprocess.SubprocessError, ET.ParseError, LookupError, RecursionError) as exc:
        print("unknown:", ascii(str(exc)), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
