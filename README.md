# JUnit Recheck

Can you still rely on a passing test run after resuming a coding session?
Two edits can both show up as ` M src/app.py`. Two different test
selections can both report 43 passes. JUnit Recheck fingerprints the
checkout around a test command and optionally compares the actual case
identities against a known JUnit report.

## Install and try

Copy `junit_recheck.py` outside the project. Requires Python 3.9+ and Git
on PATH. No runtime packages. Use a trusted, committed Git checkout and
start at its root. This example assumes pytest is installed in your
project environment. Choose two new, writable paths outside the checkout.

```sh
python -I -B ../junit_recheck.py run ../run1.json --report ../run1.xml --variant debug -- python -B -m pytest -p no:cacheprovider --junitxml=../run1.xml
python -I -B ../junit_recheck.py check ../run1.json --report ../run1.xml --variant debug -- python -B -m pytest -p no:cacheprovider --junitxml=../run1.xml
```

* `run` executes the command after `--` once. Configure your runner to
  write the specified XML itself. A zero exit, unchanged inputs and a
  passing report are required. Use fresh filenames even after a failed run.
* `check` takes the same arguments and never executes the test command.
  It reads Git state and local files. Changing even one command argument
  invalidates the receipt. Exit 0 means recorded or current, 1 means a
  failed command, changed inputs, report drift or roster mismatch, and
  2 means unknown (including missing, rejected or nonpassing XML) or
  usage error. Only accept 0.
* Set `--variant` to a meaningful build or environment identifier.
  Repeat `--input FILE` before `--` in the same order to include ignored
  or external regular files such as a generated config.

To require the same tests in a **new** run, supply a trusted reference
from the intended selection. Repeat this option when checking that receipt.

```sh
python -I -B ../junit_recheck.py run ../run2.json --report ../run2.xml --expect ../run1.xml --variant debug -- python -B -m pytest -p no:cacheprovider --junitxml=../run2.xml
```

Reference order, timing and outcome do not matter. The set of
`(classname, name)` pairs must match exactly. For example, replacing one
test with another prints `stale: missing 1 extra 1`. Without a reference,
a successful subset can pass. The tool cannot infer the intended suite.

## Check a split run

When parallel workers produce separate XML files, check the set before
merging. Feed the expected worker count from the job plan and a trusted
full-suite report. Use each worker's original one-based index and total,
even if a worker is missing. Do not renumber downloaded artifacts.

```sh
python -I -B ../junit_recheck.py inventory --expect ../full.xml --total 2 --shard 2/2 ../b.xml --shard 1/2 ../a.xml
```

Order is irrelevant. Each index from 1 through the expected total (up to
10,000) must occur once. Every XML must have passing cases, with no
overlap across shards. The union must equal the reference roster.
Exit 0 means complete, 1 means inconsistent labels, gaps, overlap or
roster drift, and 2 means invalid arguments or unverifiable XML.

This standalone command works outside Git. It trusts the supplied labels
and checks aggregate coverage only. It cannot verify the run ID, freshness,
which worker should run a case or whether workers used the same build.
Keep artifacts from each run separate. Use run/check on each worker for
local freshness. Repeated matrix runs and empty shards are unsupported.

## Detect tests rescued by retries

```sh
python -I -B ../junit_recheck.py retries current.xml
python -I -B ../junit_recheck.py retries current.xml --baseline previous.xml --show-cases
```

For otherwise passing reports this counts direct Surefire-style
`flakyFailure` and `flakyError` children per case. Without a baseline,
any marker causes exit 1. With a separate trusted baseline, the roster
must match and no single case may gain markers. If one test improves
while another regresses by the same amount, the command still exits 1.
Exit 0 means the policy passed. Names are hidden unless you request
`--show-cases`, which adds JSON lines with class, name and marker counts
among the summary lines. Keep this output private.

Invalid or nonpassing reports, including unresolved `rerunFailure` or
`rerunError`, produce exit 2. Partial counts are diagnostic only.
The tool cannot infer retries that the runner omitted. This comparison
does not check source freshness. The stricter run, check and inventory
commands continue to reject recovered results as evidence of a clean pass.

## Compare pytest skips and expected failures

[pytest #7009](https://github.com/pytest-dev/pytest/issues/7009)
illustrates why a skipped count can be misleading. If a test changes
from an expected failure to a skip, the total can stay the same.

```sh
python -I -B ../junit_recheck.py skips current.xml
python -I -B ../junit_recheck.py skips current.xml --baseline previous.xml --show-cases
```

Use pytest JUnit XML from the same test selection and environment.
Without a baseline, any skip or xfail marker causes exit 1. With a
separate trusted baseline, exit 1 means the case roster differs, a
case gained a marker or a marker changed type in either direction.
Unchanged and cleared markers pass (exit 0). Exit 2 covers invalid
inputs, failures, retries, duplicate markers, unsupported skip types
and inconsistent suite counts. This command accepts only direct
`skipped` children typed `pytest.skip` or `pytest.xfail`.

The default report gives counts. Use `--show-cases` privately for changed
case identities and before/after types. A null type means no marker.
Reasons are ignored. A cleared marker cannot distinguish a normal pass
from an unmarked unexpected pass. This command checks recorded outcomes
only. The receipt and inventory commands still require clean results,
including zero skips in both `skips` and `skipped` suite counters.

## Check timing data before splitting by filename

If a split falls back to name-based weights, check whether the XML can
be matched to your input. See the [CircleCI requirements](https://circleci.com/docs/guides/optimize/parallelism-faster-jobs/)
and this [pytest example](https://github.com/circleci/circleci-docs/issues/8025).

```sh
python junit_recheck.py timings shard1.xml shard2.xml --files split-input.txt
python junit_recheck.py timings report.xml
```

Supply the same filenames you give the splitter, one per line in UTF-8
(LF or CRLF, optional BOM, 16 MiB maximum, no blanks or duplicates).
Include all corresponding reports in one invocation. The tool compares
exact strings, so `./test_a.py` and `test_a.py` differ. It never opens
the paths listed inside the manifest or XML. Omit `--files` to check
attributes alone.

* Each testcase needs a nonblank `file` or, when omitted, a file on
  its immediate testsuite. A blank override fails. The case also needs
  finite nonnegative decimal seconds in `time`. Zero is accepted.
* JSON counts every testcase, including skips and failures. `usable`
  counts cases satisfying both checks. One case can have two issues.
  `samples` locates the first 50 affected cases by one-based report
  number, case within that report and XML line.
* `absent_files` counts manifest entries never referenced, even across
  shards. `absent_lines` lists their first 50 line numbers. A case with
  invalid time still counts as a reference.
* Exit 0 means the checks passed, 1 indicates gaps, 2 indicates invalid
  input. Use regular UTF-8 JUnit files up to 128 MiB each with at least
  one case, no DTD or namespaces. This checks local data only. It cannot
  establish whether a CI service stored or used historical timings.

With pytest 9.2.0 we observed missing file attributes under xunit2.
Try `python -m pytest -o junit_family=xunit1 --junitxml=report.xml`
if your other report consumers support that format.

## Locate duplicate tests before upload

If your dashboard shows fewer tests than the runner, check for
[duplicate names](https://docs.gitlab.com/ci/testing/unit_test_reports/).
Run both comparisons when the dashboard's identity rules are unclear.

```sh
python -I -B ../junit_recheck.py duplicates a.xml b.xml
python -I -B ../junit_recheck.py duplicates --name-only a.xml b.xml
```

By default, exact XML-decoded `(classname, name)` pairs are compared.
Missing class names count as empty strings. The second command ignores
classes. Both include failed, skipped and repeated attempts, even within
one file. Neither models every dashboard's grouping rules.

JSON gives the comparison key, total cases, unique count and duplicates.
Each repeat points back to its first occurrence. For example,
`{"report":2,"case":7,"line":18}` means the seventh testcase in the
second input starts on line 18. Use the case number for single-line XML.
Check for repeated uploads or include parameter IDs in generated test
names. Paths, names and logs are omitted from results.

Exit 0 means distinct, 1 means repeats and 2 means invalid input or usage.
No partial JSON is emitted. Each file has the same input restrictions as
`sizes` below and every testcase needs a nonblank name. Memory grows
with distinct keys and repeat locations. Use trusted reports. This
diagnostic does not certify passing outcomes or complete coverage.

## Check staged attachments before uploading test results

A copied JUnit XML file can still point back to screenshots that were
left behind. Check the unpacked staging tree on the publishing agent.
For example, given a report in `stage/reports/` with a testcase
`system-out` marker `[[ATTACHMENT|../results/trace.zip]]`, run

```sh
python junit_recheck.py attachments stage/reports/out.xml --root stage --require
```

This expects a regular file at `stage/results/trace.zip`. Paths start
at the report directory, following the [Azure DevOps convention](https://devblogs.microsoft.com/devops/junit-attachments-support-for-publish-test-results/).
Use either slash style. The default staging boundary is the report
directory. Restore missing files and preserve the relative layout.
Absolute paths, drives, links and paths leaving the staging root are
flagged because they can depend on the original machine.

JSON reports one-based testcase and marker positions without paths,
case names or log text. Exit 1 means findings, including zero markers
when `--require` is set. Exit 0 means no findings. Exit 2 means input
or usage error. Use trusted, quiet staging trees and DTD-free UTF-8
reports up to 16 MiB with at least one testcase and no namespaces.
Only complete single-line markers in direct testcase system-out text
are counted. Literal examples can trigger findings. File existence uses
local filesystem case rules. No attachment contents are opened, and
the check cannot verify upload, readability, or the test outcome.

## Find forbidden characters when XML parsing fails

Colorized failure messages can make a JUnit report unreadable. See
[Node #67155](https://github.com/nodejs/node/issues/67155) and
[Cucumber Ruby #1933](https://github.com/cucumber/cucumber-ruby/issues/1933).
Run this read-only diagnostic before uploading.

~~~sh
python junit_recheck.py characters report.xml
~~~

JSON gives `report_bytes`, counts by Unicode code point and up to 20
examples with zero-based UTF-8 byte offsets from the beginning of the
file, including any BOM. No filenames, test names or text excerpts
appear in the report. For example, `U+001B` is ESC. On Node 24.18.0 a
failing deep equality assertion produced literal ESC characters with
`FORCE_COLOR=1`. Setting `FORCE_COLOR=0` for that test process produced
parseable XML. Rerun the tests and check the new file.

* Exit 1 identifies literal characters forbidden by
  [XML 1.0](https://www.w3.org/TR/REC-xml/#charsets). The scanner can
  diagnose malformed files and skips structural parsing in this case.
* Exit 0 means no such characters and a successful parse using the
  structural checks and limits of `sizes` below. Failing tests can pass
  this check.
* Exit 2 indicates an input or usage error, including invalid UTF-8 or
  other parse errors such as illegal numeric character references.

Use a finished, trusted UTF-8 report up to 128 MiB. Other encodings
can be misidentified as control characters. A clean character scan
does not certify test results or validate the entire JUnit schema.

## Reconcile suite counters with test cases

When a dashboard reports two tests for a single case, check the XML first.
For example, a passing call followed by a teardown error can produce
`tests="2"` and just one testcase ([pytest issue 3850](https://github.com/pytest-dev/pytest/issues/3850)).

```sh
python junit_recheck.py counts results.xml
```

The JSON `totals` count testcase elements, including retries represented
as separate cases. Each case contributes at most once to each of errors,
failures and skipped based on direct error, failure and skipped children.
Categories may overlap. Retry-specific tags and status attributes are ignored.

Each testsuites or testsuite element is numbered from 1 in opening order.
Its declared tests, errors, failures, skipped and skips (alias for skipped)
are compared with its whole subtree. Missing attributes are ignored.
Check `checked` for the number of comparisons, which can be zero.
Exit 0 means no discrepancies, even if tests failed. Exit 1 reports
`issues` and up to 50 examples in closing order with opening line, field,
declared and observed values. Declarations outside 1 to 18 ASCII digits
are flagged and shown as null. Some tools count phases or direct children
instead. Review these differences before using this as a CI gate.

Exit 2 indicates unreadable or unsupported XML. Use UTF-8 without DTDs
or namespaces, at most 128 MiB and 256 levels deep. Suites must be at
the root or directly inside other suites. Include at least one testcase,
with each directly under a testsuite. The report is never modified.

## Locate repeated captured output

A skipped test can have two identical output blocks in one report
([pytest issue 15761](https://github.com/pytest-dev/pytest/issues/15761)).
Use this read-only check when logs look inflated even though case IDs are unique.

```sh
python junit_recheck.py repeated-output results.xml
```

Exit 0 means no repeats. Exit 1 means at least one repeat. In both cases
JSON counts cases, nonblank blocks checked, extra copies and their combined
UTF-8 text size (`redundant_bytes`). The first 50 examples show one-based
case position, stream, first and repeated opening lines and bytes per copy.
Neither captured text nor hashes are printed.

Only direct text-only `system-out` and `system-err` children of a testcase
are checked, separately per stream and case. Comparison uses length and
SHA-256 after XML decoding and newline normalization, preserving surrounding
spaces. Repeated lines inside one block are ignored. Retry attempts can
legitimately print identical output, so inspect before gating builds.
Exit 2 indicates unreadable or unsupported input. Use unnamespaced UTF-8
JUnit XML up to 128 MiB, depth at most 256, without DTDs, with at least
one testcase directly under a testsuite. Nested cases are unsupported.

## Find oversized fields before uploading XML

A verbose failure can put an entire diff in a single message attribute
([pytest issue 12223](https://github.com/pytest-dev/pytest/issues/12223)).
Use this independent diagnostic on passing or failing reports.

```sh
python junit_recheck.py sizes report.xml --max-field-bytes 10000000 --max-report-bytes 30000000
```

Both limits are optional examples. Choose them for your consumer. In a
local lxml 6.2.1 test with libxml2 2.11.9, a 10,000,001-byte ASCII message
failed to parse while 9,999,999 bytes worked. Text content and attributes
can have different limits.

JSON includes raw `report_bytes`, the number of `cases`, and `peaks`.
For example, `"failure@message": {"bytes": 12000000, "case": 3}` points
to the third testcase in document order. Reduce assertion verbosity for
large messages or adjust log capture for large `system-out.text` values.
Case numbers start at one. A null case indicates a field outside a case.
Names, messages, paths and log contents are omitted. Unrecognized labels
are grouped under `other`.

Field sizes count UTF-8 bytes after XML decoding and normalization.
Each attribute is measured separately. Direct text pieces in one element
are summed, including whitespace, excluding child contents. Repeated
elements contribute their largest individual size. Exit 1 means at
least one limit was exceeded (see `exceeded`), 0 means none and 2 means
invalid input or usage. No files are modified.

This command streams trusted, DTD-free UTF-8 reports up to 128 MiB,
with at most 256 levels, no namespaces, a suite root and at least one
testcase. A single large attribute can still use substantial memory.
It does not validate outcomes, suite counts, the full schema or parser
compatibility. The stricter evidence checks below remain separate.

## Scope

* HEAD, checkout location, staged entries, tracked working files (including
  deletions) and nonignored untracked files contribute to the snapshot.
  Reads file bytes and modes, so cost scales with checkout size. Keep build
  output ignored or outside. Use ordinary files and directories, a normal
  Git environment and a quiet filesystem. Avoid links, submodules, nested
  repos, conflicts, sparse checkouts and special index flags.
* The supported JUnit subset uses UTF-8, up to 16 MiB, no DTD or namespaces,
  nested `testsuites` and `testsuite` elements, unique
  nonempty case names within each class and consistent suite test counts
  when present. Skips, failures, errors and unknown case children are
  rejected for new results. Tested with pytest. Other dialects may differ.
* This is a local consistency check. Receipts are unsigned. Trust the
  command, Git configuration, reference, receipt and report. Changes
  reverted between snapshots, external services, executable resolution,
  environment variables and ignored dependencies can escape detection.
  Rerun when in doubt. The receipt stores hashes, format version and case
  count. Hashes can be guessed from small input sets. Console output,
  commands and XML may expose sensitive data. Keep artifacts private.

## Development

Run `python -B -m unittest -v` in this tool's directory. Tests create
temporary Git repositories. MIT licensed.
