# `pycobertura merge` — Feature Specification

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
| `--source PATTERN`             | no       | yes        | Filesystem prefix identifying a logical root; the matching prefix is stripped from each filename. See §4. |

Output is always Cobertura XML.

Exit codes:
- `0` — merge succeeded.
- `1` (`ExitCodes.EXCEPTION`) — merge failed at runtime (input file
  could not be read or parsed). Raised as a `ClickException`.
- `2` — malformed argument value, e.g. a `--source` pattern that fails
  to parse. Raised as a Click `BadParameter`/usage error, consistent with
  how `--format` (`click.Choice`) and `--fail-threshold` (`click.IntRange`)
  reject invalid values elsewhere in the CLI.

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
2. Restrict the candidates to those with the largest denominator `b`. A
   larger denominator implies more branch outcomes were detected, which
   we treat as a proxy for the most complete view of the source at that
   line.
3. Among those candidates, choose the input with the highest numerator
   `a` and copy its `condition-coverage` (re-emitted as `P% (a/b)` with
   recomputed P) and `<conditions>` block (deep-copied).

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
(class, package, root).

`complexity` is carried at the **class level only**, taken as the maximum
across inputs for that class. Complexity is a property of the source, not
the coverage run, so the same class should report the same value in every
input; the max is a tiebreaker against drift (e.g. conditional compilation
changing the code). It is *not* emitted on `<package>` or `<coverage>`:
the Cobertura format defines aggregate complexity as the *average* CCN over
the contained methods/classes (e.g. a package `complexity="3.25"`), and that
average cannot be faithfully recomputed from merged class-level values without
the per-method counts the merge discards. Inventing a max- or sum-based number
there would not match the format's semantics, so aggregate complexity is
omitted rather than fabricated. This is permitted: although `coverage-04.dtd`
nominally marks `complexity` as required, real emitters routinely omit it
(coverage.py emits none; the Java Cobertura tool omits it on the root), and
pycobertura does not validate against the DTD.

The root `<coverage>` element also carries `lines-valid`, `lines-covered`,
`branches-valid`, `branches-covered` attributes derived from the merged
totals (consistent with the `coverage-04.dtd` convention used by coverage.py).

### 3.6 Root metadata

Follows coverage.py's convention: bare version on the attribute, producer
identified via an XML comment under the root.

| Attribute / node      | Value                                                                                              |
|-----------------------|----------------------------------------------------------------------------------------------------|
| `version`             | `importlib.metadata.version('pycobertura')` (e.g. `"4.1.0"`). Bare version, matches every other Cobertura emitter (coverage.py, the Java Cobertura tool, istanbul, etc.). |
| `timestamp`           | `int(time.time() * 1000)` (Cobertura convention is ms since epoch).                                |
| `<!-- comment -->`    | First child of `<coverage>`: `Generated by pycobertura merge: https://github.com/aconrad/pycobertura`. Identifies the producer without polluting the `version` attribute. |

## 4. Path remapping (`--source`)

### 4.1 Motivation

The same source file reported on Linux as
`/home/runner/work/repo/src/foo.py` and on Windows as
`C:\Users\runner\work\repo\src\foo.py` must merge to a single canonical
entry. A `--source` pattern names a filesystem prefix that identifies a
logical root; the matching prefix is stripped from the filename, leaving
the project-relative path as the canonical key.

### 4.2 Pattern syntax

A `--source` value is a sequence of `/`-separated segments. Leading and
trailing `/` are cosmetic (`src`, `/src`, `src/`, `/src/` all parse
identically). Backslashes in the pattern are normalized to forward
slashes before splitting.

Each segment must be one of:

- **A literal directory name** (e.g. `src`, `site-packages`, `Users`).
- **`*`** — matches exactly one path segment.
- **`**`** — matches zero or more path segments (leftmost match).

In-segment wildcards (e.g. `*name`, `lib*`, `na*me`) are not supported and
raise `ValueError` at parse time. Empty segments (`src//foo`) and a
pattern that reduces to a single `**` (which would match everything and
strip the entire path) are also rejected.

Examples after parsing:

| Pattern                       | Segments                          |
|-------------------------------|-----------------------------------|
| `src/`                        | `["src"]`                         |
| `/Users/jdoe/myproj/`         | `["Users", "jdoe", "myproj"]`     |
| `**/site-packages/`           | `["**", "site-packages"]`         |
| `**/build/*/src/`             | `["**", "build", "*", "src"]`     |

### 4.3 Matching algorithm (`canonicalize_filename`)

For every `<class filename="X">` element across inputs:

1. Replace all backslashes in `X` with forward slashes.
2. If no patterns are declared, return the normalized filename unchanged.
3. Strip a single leading `/` (for matching purposes only) and split on
   `/` to obtain the filename's segments.
4. For each declared `--source` pattern in order, attempt to match
   anchored at the first segment:
   - A literal segment matches iff equal.
   - `*` matches exactly one segment.
   - `**` matches zero or more segments and chooses the **leftmost**
     match — it consumes the fewest segments such that the remainder of
     the pattern matches starting at the next segment.
5. The first pattern that matches wins. The canonical filename is the
   remaining segments (those after the matched prefix) joined by `/`.
6. If no pattern matches, return the filename with `\` → `/`
   normalization only (any original leading `/` preserved).

### 4.4 Examples

```
pycobertura merge linux.xml windows.xml \
  --source '/home/runner/work/repo/' \
  --source 'C:/Users/runner/work/repo/' \
  --source '**/site-packages/'
```

| Input filename                                            | Canonical filename                  |
|-----------------------------------------------------------|-------------------------------------|
| `/home/runner/work/repo/src/foo.py`                       | `src/foo.py`                        |
| `C:\Users\runner\work\repo\src\foo.py`                    | `src/foo.py`                        |
| `/usr/lib/python3.11/site-packages/mypkg/__init__.py`     | `mypkg/__init__.py`                 |
| `/some/random/path/unrelated.py`                          | `/some/random/path/unrelated.py`    |

A `**` pattern matches leftmost: against
`/a/site-packages/b/site-packages/c.py` with `--source '**/site-packages/'`
the canonical is `b/site-packages/c.py` (the first `site-packages` is
consumed).

## 5. Code organization

The codebase is consistently input-immutable. The merge module follows
the same discipline:

- **Inputs are treated as read-only.** Functions in `merge.py` never
  mutate caller-provided lxml elements. Output is a freshly-constructed
  `_Element` tree built via `lxml.etree.Element` / `SubElement`, with
  `copy.deepcopy` for whole subtree carry-overs (e.g. `<conditions>`
  blocks chosen via the §3.4 rule).
- **Merge operates on raw lxml trees.** The `Cobertura` class stays
  read-only and aggressively memoized; the merge module reads inputs
  directly through lxml without constructing `Cobertura` instances and
  emits output by building a fresh tree.

### 5.1 Public API of `pycobertura.merge`

```python
def parse_source_pattern(pattern: str) -> List[str]:
    """Validate and tokenize a --source value into segments.

    Each segment is a literal directory name, '*' (one segment), or '**'
    (zero or more segments). Leading/trailing '/' are stripped; backslashes
    are normalized to forward slashes.

    Raises ValueError on in-segment wildcards (e.g. '*name'), empty
    segments, an empty pattern, or a pattern of just '**' (which would
    match everything).
    """

def canonicalize_filename(
    filename: str, patterns: Sequence[Sequence[str]]
) -> str:
    """Normalize separators and apply source remapping.

    Each pattern is matched anchored at the first segment of the filename
    (after a single leading '/' is stripped for matching). The first
    pattern (in declaration order) that matches wins; the canonical name
    is the remaining segments joined by '/'. If no pattern matches,
    returns the filename with separators normalized only.
    """

def merge_reports(
    xml_roots: Sequence[lxml.etree._Element],
    sources: Sequence[Sequence[str]] = (),
    ignore_regex: str = None,
) -> lxml.etree._Element:
    """Merge a sequence of Cobertura <coverage> roots into a fresh root.

    Inputs are not mutated. If ignore_regex is given, <class> elements
    whose (pre-canonicalization) filename matches it are dropped from
    every input before merging. Raises ValueError if xml_roots is empty.
    """
```

### 5.2 CLI integration (`pycobertura.cli`)

The `merge` command is registered on the existing `pycobertura` Click
group. Each input is parsed via `lxml.etree.parse(...).getroot()`
directly (no full `Cobertura` instance — wasteful and tied to the read
API). `--ignore-regex` is passed straight through to `merge_reports`,
which skips matching `<class>` elements as it walks each input (no
mutation of the parsed trees). The merged tree is
serialized via `lxml.etree.tostring(..., xml_declaration=True,
encoding="UTF-8", pretty_print=True)` and emitted via
`click.echo(..., file=output)` (same idiom as `show`).

## 6. Test surface

`tests/test_merge.py` covers the algorithm and the public functions:

- `parse_source_pattern`: literal segments, leading/trailing slash
  normalization, `*` and `**` wildcards, error cases (in-segment
  wildcard, empty segment, empty pattern, lone `**`).
- `canonicalize_filename`: separator normalization, prefix strip,
  Windows path, multi-segment pattern, `*` single-segment wildcard,
  `**` leftmost match, no-match passthrough, first-pattern-wins,
  partial-segment-no-match.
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
  malformed `--source` (in-segment wildcard, lone `**`) →
  `BadParameter`, branch denominator mismatch merges successfully
  (largest denominator wins), `--ignore-regex` drops files pre-merge.

## 7. Design rationale (why these choices)

- **Variadic positional inputs, default to stdout, optional `-o`.**
  Matches `show`/`diff`. Globbing (`coverage-*.xml`) is the dominant CI
  pattern, and positional args support it cleanly.
- **Largest-denominator-wins on branch denominator mismatch.** Differing
  denominators imply different generated branch structure at the same
  source line (e.g. conditional compilation enabling extra branches in
  one build). The largest-denominator entry sees the most branches, so
  we treat it as the most complete view of that line and use its
  numerator/conditions directly. This loses no information relative to
  the smaller-denominator entries — they describe a strict subset of
  the branch outcomes the larger entry already accounts for. The
  alternative of aborting on mismatch (gcovr's strict-mode behavior)
  would make the merge command unusable in exactly the case it is
  designed for: combining reports from runs with different feature
  flags or platforms.
- **`--source` as a prefix to strip, not an OLD=NEW substitution.**
  Each pattern names where a logical root lives on a given filesystem;
  the canonical filename is whatever follows. Users declare one
  `--source` per filesystem variant (Linux path, Windows path,
  `site-packages`, etc.) and all variants collapse to the same
  project-relative key. coverage.py's group form (canonical + alias
  list) is more expressive but doesn't fit single-value CLI flags
  well.
- **Anchored prefix match with `*`/`**` wildcards.** Patterns match
  starting at the first path segment (after a leading `/` is stripped
  for matching). `**` is the explicit "match anywhere" mechanism —
  required, not implicit, so `src/` and `**/src/` mean visibly
  different things. In-segment wildcards (`*name`, `lib*`) are
  deliberately omitted: they invite case-sensitivity confusion across
  OSes, escaping-vs-regex expectations, and ambiguous matches; the
  segment-granular form covers the real use cases without those
  hazards.
- **Bare `version` + generator comment (coverage.py style).** Every
  widely-deployed Cobertura emitter writes a bare version number in the
  `version` attribute and identifies itself through an XML comment.
  Copying the attribute from a first input would mislabel pycobertura's
  output, but a tool-name-prefixed `version` would deviate from the
  ecosystem and risk breaking downstream parsers that try to coerce the
  attribute to a number.
- **Pure functions returning fresh trees.** Matches the rest of the
  codebase (`utils.py` and `Cobertura` are input-immutable). The merge
  module produces a new tree rather than mutating any input, which
  keeps `Cobertura`'s memoized read API safe and the merge logic easy
  to reason about in isolation.
