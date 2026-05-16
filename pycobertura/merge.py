"""Merge multiple Cobertura XML reports into one.

The public entry point is :func:`merge_reports`, which takes a sequence of
parsed lxml roots and returns a freshly-built merged root. Inputs are treated
as read-only and never mutated.
"""

from __future__ import annotations

import copy
import re
import time
from collections import OrderedDict
from typing import List, Sequence, Tuple

import lxml.etree as ET

try:
    from importlib.metadata import version as _pkg_version
except ImportError:  # pragma: no cover
    from importlib_metadata import version as _pkg_version


_CONDITION_COVERAGE_RE = re.compile(r"^\s*(\d+)%\s*\((\d+)/(\d+)\)\s*$")


def parse_source_pattern(pattern: str) -> List[str]:
    """Validate and tokenize a ``--source`` value into segments.

    Each segment is a literal directory name, ``*`` (one segment), or
    ``**`` (zero or more segments). Leading and trailing ``/`` are
    cosmetic; backslashes are normalized to forward slashes.

    Raises ``ValueError`` for in-segment wildcards (``*name``, ``lib*``),
    empty segments (``a//b``), an empty pattern, or a pattern that
    reduces to a single ``**`` (which would match everything).
    """
    body = pattern.replace("\\", "/")
    if body.startswith("/"):
        body = body[1:]
    if body.endswith("/"):
        body = body[:-1]

    if not body:
        raise ValueError(f"--source pattern is empty: {pattern!r}")

    segments = body.split("/")
    for seg in segments:
        if not seg:
            raise ValueError(
                f"--source pattern has empty segments: {pattern!r}"
            )
        if seg in ("*", "**"):
            continue
        if "*" in seg:
            raise ValueError(
                f"--source pattern uses an in-segment wildcard in {seg!r}; "
                f"only whole-segment '*' and '**' are supported: {pattern!r}"
            )

    if segments == ["**"]:
        raise ValueError(
            f"--source pattern '**' matches everything: {pattern!r}"
        )

    return segments


def canonicalize_filename(
    filename: str, patterns: Sequence[Sequence[str]]
) -> str:
    """Normalize separators and apply source remapping to ``filename``.

    ``patterns`` is the list of segment-lists produced by
    :func:`parse_source_pattern`. Each pattern is matched anchored at the
    first segment (after a single leading ``/`` is stripped for matching).
    ``*`` matches one segment; ``**`` matches zero or more, leftmost.
    The first pattern that matches wins; the canonical name is the
    remaining segments joined by ``/``. If no pattern matches, the
    filename is returned with backslashes normalized to forward slashes
    only.
    """
    norm = filename.replace("\\", "/")
    if not patterns:
        return norm

    work = norm[1:] if norm.startswith("/") else norm
    segments = work.split("/")
    for pattern_segs in patterns:
        if not pattern_segs:
            continue
        rest = _match_prefix(segments, list(pattern_segs))
        if rest is not None:
            return "/".join(rest)
    return norm


def _match_prefix(
    segments: List[str], pattern: List[str]
) -> "List[str] | None":
    """Match ``pattern`` anchored at the start of ``segments``.

    Returns the remaining segments after the matched prefix, or ``None``
    if no match. ``**`` chooses the leftmost match (fewest consumed
    segments such that the rest of the pattern still matches).
    """
    if not pattern:
        return segments
    head = pattern[0]
    rest = pattern[1:]
    if head == "**":
        # Try consuming 0, 1, 2, ... segments — leftmost match.
        for k in range(0, len(segments) + 1):
            tail = _match_prefix(segments[k:], rest)
            if tail is not None:
                return tail
        return None
    if not segments:
        return None
    if head == "*" or head == segments[0]:
        return _match_prefix(segments[1:], rest)
    return None


def merge_reports(
    xml_roots: Sequence[ET._Element],
    sources: Sequence[Sequence[str]] = (),
) -> ET._Element:
    """Merge a sequence of Cobertura ``<coverage>`` roots into one fresh root.

    Inputs are treated as read-only.
    """
    if not xml_roots:
        raise ValueError("merge_reports requires at least one input root")

    sources_seen: "OrderedDict[str, None]" = OrderedDict()
    # packages_data: package_name -> OrderedDict[(class_name, canonical_filename) -> list[<class>]]
    packages_data: "OrderedDict[str, OrderedDict[Tuple[str, str], List[ET._Element]]]" = OrderedDict()

    for root in xml_roots:
        for src in root.iterfind("./sources/source"):
            text = (src.text or "").strip()
            if text:
                sources_seen.setdefault(text, None)

        for pkg in root.iterfind("./packages/package"):
            pkg_name = pkg.get("name", "") or ""
            pkg_classes = packages_data.setdefault(pkg_name, OrderedDict())
            for cls in pkg.iterfind("./classes/class"):
                class_name = cls.get("name", "") or ""
                filename = cls.get("filename", "") or ""
                canonical = canonicalize_filename(filename, sources)
                key = (class_name, canonical)
                pkg_classes.setdefault(key, []).append(cls)

    new_root = ET.Element("coverage")
    new_root.set("timestamp", str(int(time.time() * 1000)))
    new_root.set("version", _pycobertura_version())
    new_root.append(
        ET.Comment(
            " Generated by pycobertura merge: "
            "https://github.com/aconrad/pycobertura "
        )
    )

    sources_elem = ET.SubElement(new_root, "sources")
    for src_text in sources_seen:
        s = ET.SubElement(sources_elem, "source")
        s.text = src_text

    packages_elem = ET.SubElement(new_root, "packages")

    total_lines = 0
    total_hits = 0
    total_branches = 0
    total_branch_hits = 0

    for pkg_name, classes_map in packages_data.items():
        pkg_elem = ET.SubElement(packages_elem, "package")
        pkg_elem.set("name", pkg_name)
        classes_elem = ET.SubElement(pkg_elem, "classes")

        pkg_lines = 0
        pkg_hits = 0
        pkg_branches = 0
        pkg_branch_hits = 0
        pkg_complexity = None

        for (class_name, canonical_filename), versions in classes_map.items():
            cls_elem, c_lines, c_hits, c_branches, c_branch_hits, c_complexity = (
                _merge_class(class_name, canonical_filename, versions)
            )
            classes_elem.append(cls_elem)

            pkg_lines += c_lines
            pkg_hits += c_hits
            pkg_branches += c_branches
            pkg_branch_hits += c_branch_hits
            if c_complexity is not None:
                pkg_complexity = (
                    c_complexity if pkg_complexity is None
                    else max(pkg_complexity, c_complexity)
                )

        pkg_elem.set("line-rate", _rate_str(pkg_hits, pkg_lines))
        pkg_elem.set("branch-rate", _rate_str(pkg_branch_hits, pkg_branches))
        if pkg_complexity is not None:
            pkg_elem.set("complexity", _format_float(pkg_complexity))

        total_lines += pkg_lines
        total_hits += pkg_hits
        total_branches += pkg_branches
        total_branch_hits += pkg_branch_hits

    new_root.set("line-rate", _rate_str(total_hits, total_lines))
    new_root.set("branch-rate", _rate_str(total_branch_hits, total_branches))
    new_root.set("lines-valid", str(total_lines))
    new_root.set("lines-covered", str(total_hits))
    new_root.set("branches-valid", str(total_branches))
    new_root.set("branches-covered", str(total_branch_hits))

    return new_root


def _merge_class(
    class_name: str,
    canonical_filename: str,
    versions: Sequence[ET._Element],
) -> Tuple[ET._Element, int, int, int, int, "float | None"]:
    cls_elem = ET.Element("class")
    cls_elem.set("name", class_name)
    cls_elem.set("filename", canonical_filename)

    # Group method line-elements by (name, signature) -> dict[line_number -> list[<line>]]
    methods_data: "OrderedDict[Tuple[str, str], OrderedDict[int, List[ET._Element]]]" = OrderedDict()
    # Class-level lines (direct ./lines/line on <class>): line_number -> list[<line>]
    class_lines: "OrderedDict[int, List[ET._Element]]" = OrderedDict()

    for v in versions:
        for m in v.iterfind("./methods/method"):
            key = (m.get("name", "") or "", m.get("signature", "") or "")
            method_lines = methods_data.setdefault(key, OrderedDict())
            for line in m.iterfind("./lines/line"):
                n = int(line.get("number"))
                method_lines.setdefault(n, []).append(line)

        for line in v.iterfind("./lines/line"):
            n = int(line.get("number"))
            class_lines.setdefault(n, []).append(line)

    methods_elem = ET.SubElement(cls_elem, "methods")
    for (m_name, m_sig), lines_by_number in methods_data.items():
        m_elem = ET.SubElement(methods_elem, "method")
        m_elem.set("name", m_name)
        m_elem.set("signature", m_sig)
        m_lines_elem = ET.SubElement(m_elem, "lines")
        m_lines_count, m_hits, m_branches, m_branch_hits = _emit_merged_lines(
            lines_by_number, m_lines_elem
        )
        m_elem.set("line-rate", _rate_str(m_hits, m_lines_count))
        m_elem.set("branch-rate", _rate_str(m_branch_hits, m_branches))

    # Class-level <lines>: merge from inputs' direct ./lines/line.
    # For inputs that store data only in methods (class-level <lines> is empty or absent),
    # fall back to the union of merged method lines so the class-level block is populated.
    cls_lines_elem = ET.SubElement(cls_elem, "lines")
    if class_lines:
        c_total, c_hits, c_branches, c_branch_hits = _emit_merged_lines(
            class_lines, cls_lines_elem
        )
    else:
        # Build from union of merged method lines.
        union: "OrderedDict[int, List[ET._Element]]" = OrderedDict()
        for lines_by_number in methods_data.values():
            for n, line_elems in lines_by_number.items():
                union.setdefault(n, []).extend(line_elems)
        c_total, c_hits, c_branches, c_branch_hits = _emit_merged_lines(
            union, cls_lines_elem
        )

    cls_elem.set("line-rate", _rate_str(c_hits, c_total))
    cls_elem.set("branch-rate", _rate_str(c_branch_hits, c_branches))

    complexity = None
    for v in versions:
        c = v.get("complexity")
        if c is None:
            continue
        try:
            f = float(c)
        except ValueError:
            continue
        complexity = f if complexity is None else max(complexity, f)
    if complexity is not None:
        cls_elem.set("complexity", _format_float(complexity))

    return cls_elem, c_total, c_hits, c_branches, c_branch_hits, complexity


def _emit_merged_lines(
    lines_by_number: "OrderedDict[int, List[ET._Element]]",
    parent: ET._Element,
) -> Tuple[int, int, int, int]:
    """Append merged <line> children to ``parent``. Returns (total, hits, branches, branch_hits)."""
    total = 0
    hits_count = 0
    branches = 0
    branch_hits = 0

    for n in sorted(lines_by_number):
        line_elems = lines_by_number[n]
        merged = _merge_line_elements(n, line_elems)
        parent.append(merged)
        total += 1
        if _line_is_hit(merged):
            hits_count += 1
        cc = merged.get("condition-coverage")
        if cc:
            parsed = _parse_condition_coverage(cc)
            if parsed is not None:
                a, b = parsed
                branches += b
                branch_hits += a

    return total, hits_count, branches, branch_hits


def _merge_line_elements(
    line_no: int, line_elems: Sequence[ET._Element]
) -> ET._Element:
    new_line = ET.Element("line")
    new_line.set("number", str(line_no))

    total_hits = sum(int(el.get("hits", "0") or "0") for el in line_elems)
    new_line.set("hits", str(total_hits))

    branch_elems = [el for el in line_elems if el.get("branch") == "true"]
    is_branch = bool(branch_elems)
    new_line.set("branch", "true" if is_branch else "false")

    if not is_branch:
        return new_line

    parsed_entries = []  # list of (a, b, source_element)
    for el in branch_elems:
        cc = el.get("condition-coverage")
        if not cc:
            continue
        parsed = _parse_condition_coverage(cc)
        if parsed is None:
            continue
        a, b = parsed
        parsed_entries.append((a, b, el))

    if not parsed_entries:
        return new_line

    # Largest denominator wins (most complete view of branch outcomes); break
    # ties by largest numerator (most branches actually covered).
    best_a, best_b, best_el = max(parsed_entries, key=lambda x: (x[1], x[0]))
    pct = int(round(100 * best_a / best_b)) if best_b > 0 else 0
    new_line.set("condition-coverage", f"{pct}% ({best_a}/{best_b})")

    conditions = best_el.find("conditions")
    if conditions is not None:
        new_line.append(copy.deepcopy(conditions))

    return new_line


def _line_is_hit(line_elem: ET._Element) -> bool:
    cc = line_elem.get("condition-coverage")
    if cc:
        return cc.lstrip().startswith("100%")
    try:
        return int(line_elem.get("hits", "0") or "0") > 0
    except ValueError:
        return False


def _parse_condition_coverage(cc: str) -> "Tuple[int, int] | None":
    m = _CONDITION_COVERAGE_RE.match(cc)
    if not m:
        return None
    return int(m.group(2)), int(m.group(3))


def _rate_str(numerator: int, denominator: int) -> str:
    if denominator == 0:
        return "0"
    return _format_float(numerator / denominator)


def _format_float(value: float) -> str:
    # Match the formatting style of typical Cobertura output (e.g. "0.875").
    s = f"{value:.6g}"
    return s


def _pycobertura_version() -> str:
    try:
        return _pkg_version("pycobertura")
    except Exception:  # pragma: no cover
        return ""
