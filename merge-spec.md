# `pycobertura merge` — Feature Specification

Status: **v1** (initial implementation)
Module: [`pycobertura/merge.py`](pycobertura/merge.py)
CLI command: [`pycobertura/cli.py`](pycobertura/cli.py) `merge`
Tests: [`tests/test_merge.py`](tests/test_merge.py), `merge` cases in [`tests/test_cli.py`](tests/test_cli.py)
Fixtures: `tests/merge-*.xml`

## 1. Purpose

Combine multiple Cobertura XML reports into a single merged report. Designed
for the case where coverage is gathered from:

- Multiple languages in the same project (e.g. Rust + Python), producing
  disjoint file sets.
- The same code run with different feature flags activated, producing
  partially overlapping file sets.
- The same code run on multiple operating systems, producing the same
  logical files under different absolute paths and path-separator
  conventions.

## 2. CLI surface

```
pycobertura merge FILE1 [FILE...] [-o OUTPUT] [--ignore-regex REGEX] [--source PATTERN]...
```

| Argument / option              | Required | Repeatable | Description                                                                                              |
|--------------------------------|----------|------------|----------------------------------------------------------------------------------------------------------|
| `FILE...` (positional)         | yes (≥1) | n/a        | One or more Cobertura XML file paths. A single file is accepted (round-trips through the merge pipeline). |
| `-o`, `--output PATH`          | no       | no         | Write merged XML to PATH. Defaults to stdout (matches `show`/`diff`).                                    |
| `--ignore-regex REGEX`         | no       | no         | Drop `<class>` elements whose `filename` matches REGEX from each input *before* merging.                 |
| `--source PATTERN`             | no       | yes        | Path pattern identifying the start of a source path. See §4.                                  |

Output is always Cobertura XML.

Exit codes:
- `0` — merge succeeded.
- `1` (`ExitCodes.EXCEPTION`) — merge failed (input parse error,
  malformed `--source`).

## 3. Merge semantics

### 3.1 Grouping

Classes are grouped across all inputs by the tuple
`(package_name, class_name, canonical_filename)`. Filename alone is
insufficient because Java-style multi-class-per-file is real (e.g.
`Main.java` containing both `Main` and `Main$Helper` in
[tests/cobertura.xml](tests/cobertura.xml)).

Methods within a class are grouped by `(name, signature)`.

Lines within a method (or directly within a class for tools that don't emit
methods, like coverage.py) are grouped by line `number`.

### 3.2 `<sources>` merge

Union of `<source>` text values across inputs, preserving first-seen order,
deduplicated.

### 3.3 Line merge (per group)

For each group of `<line>` elements with the same number across inputs:

| Attribute            | Merge rule                                                                                       |
|----------------------|--------------------------------------------------------------------------------------------------|
| `number`             | Same in all inputs (group key).                                                                  |
| `hits`               | Sum across inputs.                                                                               |
| `branch`             | `"true"` if any input marks it true, else `"false"`.                                             |
| `condition-coverage` | If `branch="true"`: see §3.4. Else: absent.                                                      |
| `<conditions>` child | Deep-copied from the input chosen by the §3.4 rule.                                              |

A line is considered "hit" (for line-rate computation) if its
`condition-coverage` starts with `"100%"`, or — when no `condition-coverage`
attribute is present — its `hits > 0`. This matches `pycobertura.utils.get_line_status`.

### 3.4 Branch coverage merge

Cobertura encodes per-line branch coverage as
`condition-coverage="P% (a/b)"` where `a` is the number of branch
outcomes covered and `b` is the total number of branch outcomes.

For each branch line that appears in 2+ inputs:

1. Parse `(a, b)` from each input's `condition-coverage`.
2. Restrict the candidates to those with the largest denominator `b`. The rationale is that a larger denominator implies more branch outcomes were detected, which we treat as a proxy for the most complete view of the source at that line.
3. Among those candidates, choose the input with the highest numerator `a` and copy its `condition-coverage` (re-emitted as `P% (a/b)` with recomputed P) and `<conditions>` block (deep-copied).

For comparison: gcovr's strict mode aborts on denominator mismatch; lcov
silently merges (with documented data-loss bugs); coverage.py rejects
type-level mismatches; JaCoCo/cobertura-merge tools tend to silently merge
or drop information. Pycobertura prefers the largest-denominator entry
because it carries the most information; falling back to it never loses
coverage that the smaller-denominator entry uniquely captured (the
larger-denominator entry's numerator is already the best evidence we have
for that superset of branches).

### 3.5 Aggregates

`line-rate`, `branch-rate` are recomputed from totals at every level
(class, package, root). `complexity` is recomputed as the maximum across
inputs (no canonical aggregation rule exists).

The root `<coverage>` element also carries `lines-valid`, `lines-covered`,
`branches-valid`, `branches-covered` attributes derived from the merged
totals (consistent with the `coverage-04.dtd` convention used by coverage.py).

### 3.6 Root metadata

Follows coverage.py's convention: bare version on the attribute, producer
identified via an XML comment under the root.

| Attribute / node      | Value                                                                                              |
|-----------------------|----------------------------------------------------------------------------------------------------|
| `version`             | `importlib.metadata.version('pycobertura')` (e.g. `"4.1.0"`). Bare version, no tool-name prefix — matches every other Cobertura emitter (coverage.py, the Java Cobertura tool, istanbul, etc.). Downstream parsers that `float(version)` keep working. |
| `timestamp`           | `int(time.time() * 1000)` (Cobertura convention is ms since epoch).                                |
| `<!-- comment -->`    | First child of `<coverage>`: `Generated by pycobertura merge: https://github.com/aconrad/pycobertura`. Identifies the producer without polluting the `version` attribute. |

## 4. Path remapping (`--source`)

### 4.1 Motivation

The same source file reported on Linux as
`/home/runner/work/repo/src/foo.py` and on Windows as
`C:\Users\runner\work\repo\src\foo.py` must merge to a single canonical
entry. v1 supports this through repeatable `--source` patterns.

### 4.2 Pattern syntax

A `--source` value:

- **Must end with `/`** — the pattern identifies a directory.
- **May start with `**/`** — accepted for clarity; stripped before
  matching. (All patterns are implicitly "match anywhere"; the leading
  `**/` is not load-bearing in v1.)
- **May not contain `*` or `**` mid-pattern** — only literal directory
  names are accepted between separators. Malformed patterns raise
  `ValueError` at parse time, surfaced as `click.BadParameter` to the user.

After parsing, a pattern reduces to a list of literal directory segments,
e.g. `**/site-packages/` → `["site-packages"]`, `src/main/` → `["src", "main"]`.

### 4.3 Matching algorithm (`canonicalize_filename`)

For every `<class filename="X">` element across inputs:

1. Replace all backslashes in `X` with forward slashes.
2. Split into directory segments at `/`.
3. For each declared `--source` pattern in order, scan from the
   leftmost segment onward for the first position where the pattern's
   segments appear contiguously at a directory boundary.
4. The first declared pattern that matches wins; the canonical filename
   is the suffix starting at the matched position.
5. If no pattern matches, the filename is left as-is (with separators
   normalized).

### 4.4 Examples

```
pycobertura merge linux.xml windows.xml \
  --source 'src/' \
  --source '**/site-packages/'
```

| Input filename                                            | Canonical filename                |
|-----------------------------------------------------------|-----------------------------------|
| `/home/runner/work/repo/src/foo.py`                       | `src/foo.py`                      |
| `C:\Users\runner\work\repo\src\foo.py`                    | `src/foo.py`                      |
| `src/foo.py`                                              | `src/foo.py`                      |
| `/usr/lib/python3.11/site-packages/mypkg/__init__.py`     | `site-packages/mypkg/__init__.py` |
| `/foo/mysrc/bar.py`                                       | `/foo/mysrc/bar.py` (no match — `mysrc` ≠ `src`) |
| `/some/random/path/unrelated.py`                          | `/some/random/path/unrelated.py`  |

## 5. Code organization

The codebase is consistently input-immutable. The merge module follows
the same discipline:

- **Inputs are treated as read-only.** Functions in `merge.py` never
  mutate caller-provided lxml elements. Output is a freshly-constructed
  `_Element` tree built via `lxml.etree.Element` / `SubElement`, with
  `copy.deepcopy` for whole subtree carry-overs (e.g. `<conditions>`
  blocks chosen via the §3.4 rule).
- **No builder type in v1.** Direct construction via `SubElement` is
  sufficient. A `CoberturaBuilder` class would be premature.
- **No `Cobertura.to_xml()` method.** The `Cobertura` class stays
  read-only and aggressively memoized; merge operates on raw lxml trees.

### 5.1 Public API of `pycobertura.merge`

```python
def parse_source_pattern(pattern: str) -> list[str]:
    """Validate and tokenize a --source value into literal segments.

    Raises ValueError on malformed patterns (mid-pattern wildcard, missing
    trailing '/', empty after stripping leading '**/').
    """

def canonicalize_filename(
    filename: str, patterns: Sequence[Sequence[str]]
) -> str:
    """Normalize separators and apply source remapping.

    First pattern (in declaration order) that matches at the leftmost
    directory boundary wins. If no pattern matches, returns the filename
    with separators normalized only.
    """

def merge_reports(
    xml_roots: Sequence[lxml.etree._Element],
    sources: Sequence[Sequence[str]] = (),
) -> lxml.etree._Element:
    """Merge a sequence of Cobertura <coverage> roots into a fresh root.

    Inputs are not mutated. Raises ValueError if xml_roots is empty.
    """
```

### 5.2 CLI integration (`pycobertura.cli`)

The `merge` command is registered on the existing `pycobertura` Click
group. Each input is parsed via `lxml.etree.parse(...).getroot()`
directly (no full `Cobertura` instance — wasteful and tied to the read
API). `--ignore-regex` drops matching `<class>` elements from each
parsed tree before invoking `merge_reports`. The merged tree is
serialized via `lxml.etree.tostring(..., xml_declaration=True,
encoding="UTF-8", pretty_print=True)` and emitted via
`click.echo(..., file=output)` (same idiom as `show`).

## 6. Test surface

`tests/test_merge.py` covers the algorithm and the public functions:

- `parse_source_pattern`: literal segments, leading `**/`, error
  cases (missing trailing slash, mid-pattern wildcard, only `**/`,
  empty segment).
- `canonicalize_filename`: separator normalization, segment match,
  Windows path, multi-segment pattern, no-match passthrough,
  first-pattern-wins, leftmost-match-wins, partial-segment-no-match.
- `merge_reports`: disjoint files, overlapping files (hit summation,
  line union), branch coverage with max-numerator selection, branch
  denominator mismatch resolved by largest-denominator-then-largest-
  numerator, cross-OS path unification with `--source`, multi-
  class-per-file preservation, no-branch-rate input, empty methods,
  single-input round-trip, input-immutability invariant, version
  attribute, source union, root-level rate aggregation, empty input
  rejection.

`tests/test_cli.py` covers the CLI surface:

- stdout default, `-o` to file, single positional input, missing
  positional input (Click usage error), `--source` cross-OS unify,
  malformed `--source` (mid-pattern wildcard, missing trailing
  slash) → `BadParameter`, branch denominator mismatch merges
  successfully (largest denominator wins), `--ignore-regex` drops files
  pre-merge.

## 7. Deferred to future iterations

These are intentionally out of scope for v1; revisit only when a real
need surfaces.

- **Full glob support in `--source`** (`*`, `**` mid-pattern). v1
  is prefix-match-only.
- **Per-input source rules.** v1 applies all patterns to all inputs
  uniformly.
- **Conflict-resolution modes for non-branch fields** (`--strict`,
  `--merge-mode`).
- **Config-file form of source rules** (e.g. reading from
  `pyproject.toml` or `.coveragerc`-style `[paths]` groups).
- **Stdin input.**
- **Re-serialization on the `Cobertura` class itself** (`to_xml`,
  `CoberturaBuilder`). Introduce only when a second consumer of XML
  serialization appears in the codebase.

## 8. Design rationale (why these choices)

- **Variadic positional inputs, default to stdout, optional `-o`.**
  Matches `show`/`diff`. Globbing (`coverage-*.xml`) is the dominant CI
  pattern, and positional args support it cleanly.
- **Largest-denominator-wins on branch denominator mismatch.** Differing
  denominators imply different generated branch structure at the same
  source line (e.g. conditional compilation enabling extra branches in
  one build). The largest-denominator entry sees the most branches, so
  we treat it as the most complete view of that line and use its
  numerator/conditions directly. This loses no information relative to
  the smaller-denominator entries — they describe a strict subset of the
  branch outcomes the larger entry already accounts for. Aborting (the
  earlier strict rule, matching gcovr's default) made the merge command
  unusable in exactly the case it was designed for: combining reports
  from runs with different feature flags or platforms.
- **`--source` over `OLD=NEW` substitution or coverage.py-style
  groups.** Reads naturally — "treat `src/` as a logical source root" —
  and one flag per logical root scales cleanly. The user names the
  destination directory once instead of enumerating every absolute
  prefix variant. coverage.py's group form (canonical + alias list)
  is more expressive but doesn't fit single-value CLI flags well.
- **Bare `version` + generator comment (coverage.py style).** Every
  widely-deployed Cobertura emitter writes a bare version number in the
  `version` attribute and identifies itself through an XML comment.
  Copying the attribute from a first input would mislabel pycobertura's
  output, but a tool-name-prefixed `version` would deviate from the
  ecosystem and risk breaking downstream parsers that try to coerce the
  attribute to a number.
- **No `to_xml()` on `Cobertura`.** Adding write methods to a
  read-only, memoized class invites cache-coherence bugs. Keep merge as
  a pure tree transformation in its own module.
- **Pure functions returning fresh trees.** Matches the rest of the
  codebase (`utils.py` and `Cobertura` are input-immutable). A builder
  type would be premature for the v1 scope.
