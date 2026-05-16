import lxml.etree as ET
import pytest

from pycobertura.merge import (
    canonicalize_filename,
    merge_reports,
    parse_source_pattern,
)

# ---- parse_source_pattern ----


def test_parse_source_pattern_literal():
    assert parse_source_pattern("src/") == ["src"]


def test_parse_source_pattern_multi_segment():
    assert parse_source_pattern("a/b/c/") == ["a", "b", "c"]


def test_parse_source_pattern_trailing_slash_optional():
    assert parse_source_pattern("src") == ["src"]
    assert parse_source_pattern("a/b/c") == ["a", "b", "c"]


def test_parse_source_pattern_leading_slash_optional():
    assert parse_source_pattern("/src/") == ["src"]
    assert parse_source_pattern("/src") == ["src"]
    assert parse_source_pattern("/Users/jdoe/proj/") == ["Users", "jdoe", "proj"]


def test_parse_source_pattern_normalizes_backslashes():
    assert parse_source_pattern("C:\\Users\\runner\\repo\\") == [
        "C:", "Users", "runner", "repo"
    ]
    assert parse_source_pattern("C:\\Users\\runner\\repo") == [
        "C:", "Users", "runner", "repo"
    ]


def test_parse_source_pattern_double_star_segment():
    assert parse_source_pattern("**/site-packages/") == ["**", "site-packages"]
    assert parse_source_pattern("**/a/b/") == ["**", "a", "b"]


def test_parse_source_pattern_single_star_segment():
    assert parse_source_pattern("*/foo.py") == ["*", "foo.py"]
    assert parse_source_pattern("**/build/*/src/") == [
        "**", "build", "*", "src"
    ]


def test_parse_source_pattern_rejects_in_segment_wildcard():
    with pytest.raises(ValueError, match="in-segment wildcard"):
        parse_source_pattern("src/*name/")
    with pytest.raises(ValueError, match="in-segment wildcard"):
        parse_source_pattern("src/lib*/")
    with pytest.raises(ValueError, match="in-segment wildcard"):
        parse_source_pattern("src/na*me/")


def test_parse_source_pattern_rejects_lone_double_star():
    with pytest.raises(ValueError, match="matches everything"):
        parse_source_pattern("**/")
    with pytest.raises(ValueError, match="matches everything"):
        parse_source_pattern("**")


def test_parse_source_pattern_rejects_empty():
    with pytest.raises(ValueError, match="empty"):
        parse_source_pattern("")
    with pytest.raises(ValueError, match="empty"):
        parse_source_pattern("/")


def test_parse_source_pattern_rejects_empty_segment():
    with pytest.raises(ValueError, match="empty segments"):
        parse_source_pattern("a//b/")


# ---- canonicalize_filename ----


def test_canonicalize_filename_no_patterns_normalizes_separators():
    assert canonicalize_filename(r"a\b\c.py", []) == "a/b/c.py"


def test_canonicalize_filename_strips_project_root_linux():
    patterns = [["Users", "jdoe", "proj"]]
    assert (
        canonicalize_filename("/Users/jdoe/proj/src/foo.py", patterns)
        == "src/foo.py"
    )


def test_canonicalize_filename_strips_project_root_windows():
    patterns = [["C:", "Users", "runner", "repo"]]
    assert (
        canonicalize_filename(r"C:\Users\runner\repo\src\foo.py", patterns)
        == "src/foo.py"
    )


def test_canonicalize_filename_cross_os_unification():
    patterns = [
        ["Users", "jdoe", "proj"],
        ["C:", "Users", "runner", "repo"],
    ]
    a = canonicalize_filename("/Users/jdoe/proj/src/foo.py", patterns)
    b = canonicalize_filename(
        r"C:\Users\runner\repo\src\foo.py", patterns
    )
    assert a == b == "src/foo.py"


def test_canonicalize_filename_strips_single_segment_prefix():
    patterns = [["src"]]
    assert canonicalize_filename("src/foo.py", patterns) == "foo.py"


def test_canonicalize_filename_matches_multi_segment_pattern():
    patterns = [["src", "main"]]
    assert (
        canonicalize_filename("src/main/python/app.py", patterns)
        == "python/app.py"
    )


def test_canonicalize_filename_double_star_leftmost():
    patterns = [["**", "site-packages"]]
    assert (
        canonicalize_filename(
            "/usr/lib/python3.11/site-packages/mypkg/__init__.py", patterns
        )
        == "mypkg/__init__.py"
    )
    # Two site-packages — leftmost wins.
    assert (
        canonicalize_filename(
            "/a/site-packages/b/site-packages/c.py", patterns
        )
        == "b/site-packages/c.py"
    )


def test_canonicalize_filename_double_star_matches_zero_segments():
    patterns = [["**", "src"]]
    assert canonicalize_filename("src/foo.py", patterns) == "foo.py"


def test_canonicalize_filename_single_star_one_segment():
    patterns = [["*", "foo.py"]]
    # '*' matches 'a', then 'foo.py' matches; whole path consumed.
    assert canonicalize_filename("a/foo.py", patterns) == ""
    # 'a/b/foo.py' has 'b' as second segment, not 'foo.py' → no match.
    assert (
        canonicalize_filename("a/b/foo.py", patterns) == "a/b/foo.py"
    )


def test_canonicalize_filename_anchored_not_match_anywhere():
    patterns = [["src"]]
    # Without leading '**', a pattern only matches at the start.
    assert (
        canonicalize_filename("/home/runner/repo/src/foo.py", patterns)
        == "/home/runner/repo/src/foo.py"
    )


def test_canonicalize_filename_no_match_normalizes_only():
    patterns = [["src"]]
    assert canonicalize_filename(r"foo\bar\baz.py", patterns) == "foo/bar/baz.py"


def test_canonicalize_filename_no_match_preserves_leading_slash():
    patterns = [["src"]]
    assert (
        canonicalize_filename("/some/random/path.py", patterns)
        == "/some/random/path.py"
    )


def test_canonicalize_filename_first_pattern_wins():
    patterns = [["src"], ["*"]]
    # Both could match; first declared wins.
    assert canonicalize_filename("src/foo.py", patterns) == "foo.py"


def test_canonicalize_filename_partial_segment_does_not_match():
    patterns = [["src"]]
    # 'mysrc' should not match 'src'.
    assert (
        canonicalize_filename("mysrc/bar.py", patterns) == "mysrc/bar.py"
    )


# ---- merge_reports ----


def _parse(path):
    return ET.parse(path).getroot()


def _files(root):
    return sorted(cls.get("filename") for cls in root.xpath(".//class"))


def _line(root, filename, lineno):
    """Return the merged <line> element for (filename, lineno) at the class level."""
    classes = root.xpath(f".//class[@filename={filename!r}]")
    for cls in classes:
        for line in cls.xpath("./lines/line"):
            if int(line.get("number")) == lineno:
                return line
    return None


def test_merge_disjoint_files():
    a = _parse("tests/merge-rust.xml")
    b = _parse("tests/merge-python.xml")
    merged = merge_reports([a, b])
    files = _files(merged)
    assert files == sorted(
        ["src/lib.rs", "src/parser.rs", "app/main.py", "app/util.py"]
    )


def test_merge_overlapping_files_sums_hits_and_unions_lines():
    a = _parse("tests/merge-overlap-a.xml")
    b = _parse("tests/merge-overlap-b.xml")
    merged = merge_reports([a, b])

    # Line 3: hit=2 (a) + 1 (b) = 3
    assert _line(merged, "app/main.py", 3).get("hits") == "3"
    # Line 1: only in a, hits=2
    assert _line(merged, "app/main.py", 1).get("hits") == "2"
    # Line 7: only in b, hits=0
    assert _line(merged, "app/main.py", 7).get("hits") == "0"
    # Union of lines: {1,2,3,4,5,6,7}
    line_numbers = sorted(
        int(l.get("number"))
        for l in merged.xpath(".//class[@filename='app/main.py']/lines/line")
    )
    assert line_numbers == [1, 2, 3, 4, 5, 6, 7]


def test_merge_branch_lines_takes_max_coverage():
    a = _parse("tests/merge-branch-a.xml")  # 1/2
    b = _parse("tests/merge-branch-b.xml")  # 2/2
    merged = merge_reports([a, b])
    line = _line(merged, "app/main.py", 10)
    assert line.get("branch") == "true"
    assert line.get("condition-coverage") == "100% (2/2)"
    # hits are summed
    assert line.get("hits") == "8"


def test_merge_branch_denominator_mismatch_picks_largest_denominator():
    # a has 1/2 with 3 hits; b has 1/3 with 2 hits. Differing denominators no
    # longer raise — largest denominator wins (treated as the most complete
    # view of the source at that line), then largest numerator breaks ties.
    a = _parse("tests/merge-branch-conflict-a.xml")
    b = _parse("tests/merge-branch-conflict-b.xml")
    merged = merge_reports([a, b])
    line = _line(merged, "app/main.py", 10)
    assert line.get("branch") == "true"
    assert line.get("condition-coverage") == "33% (1/3)"
    # hits are still summed across inputs
    assert line.get("hits") == "5"


def test_merge_branch_denominator_mismatch_breaks_ties_by_numerator():
    # Build two roots in-memory that share a denominator-mismatching line where
    # the smaller-denominator entry has the bigger numerator. Largest
    # denominator must still win.
    def _root(num, denom, hits):
        xml = f"""<?xml version="1.0" ?>
<coverage>
  <sources><source>.</source></sources>
  <packages><package name="app">
    <classes><class name="m" filename="app/m.py">
      <methods/>
      <lines>
        <line number="1" hits="{hits}" branch="true" condition-coverage="50% ({num}/{denom})"/>
      </lines>
    </class></classes>
  </package></packages>
</coverage>"""
        return ET.fromstring(xml.encode("utf-8"))

    a = _root(2, 2, 1)  # fully covered, but only 2 branches detected
    b = _root(1, 4, 1)  # 4 branches detected, only 1 covered
    merged = merge_reports([a, b])
    line = _line(merged, "app/m.py", 1)
    assert line.get("condition-coverage") == "25% (1/4)"


def test_merge_with_sources_unifies_cross_os_paths():
    linux = _parse("tests/merge-linux.xml")
    windows = _parse("tests/merge-windows.xml")
    patterns = [
        parse_source_pattern("/home/runner/work/repo/"),
        parse_source_pattern("C:/Users/runner/work/repo/"),
    ]
    merged = merge_reports([linux, windows], sources=patterns)

    # Both inputs' main.py merge under canonical path
    files = _files(merged)
    assert files == ["src/main.py"]

    # Line 2 appears in both → hits = 2 + 3 = 5
    assert _line(merged, "src/main.py", 2).get("hits") == "5"
    # Line 1 only in linux
    assert _line(merged, "src/main.py", 1).get("hits") == "2"
    # Line 3 only in windows
    assert _line(merged, "src/main.py", 3).get("hits") == "3"


def test_merge_multi_class_per_file_preserved():
    # Java-style: two classes share a filename. cobertura.xml has Main and Main$Helper.
    a = _parse("tests/cobertura.xml")
    merged = merge_reports([a])

    main_classes = merged.xpath(".//class[@filename='Main.java']")
    names = sorted(cls.get("name") for cls in main_classes)
    assert names == ["Main", "Main$Helper"]


def test_merge_no_branch_rate_input():
    a = _parse("tests/cobertura-no-branch-rate.xml")
    b = _parse("tests/merge-python.xml")
    # Should not raise
    merged = merge_reports([a, b])
    assert merged is not None


def test_merge_empty_methods_handled():
    # search.ISortedArraySearch in cobertura.xml has empty <methods/> and empty <lines/>.
    a = _parse("tests/cobertura.xml")
    merged = merge_reports([a])
    # The class is still present in the merged output.
    isarr = merged.xpath(".//class[@name='search.ISortedArraySearch']")
    assert len(isarr) == 1


def test_merge_single_input_roundtrip():
    a = _parse("tests/merge-overlap-a.xml")
    merged = merge_reports([a])
    # Same files, same lines, hits unchanged
    line3 = _line(merged, "app/main.py", 3)
    assert line3.get("hits") == "2"
    line5 = _line(merged, "app/main.py", 5)
    assert line5.get("hits") == "0"


def test_merge_does_not_mutate_inputs():
    a = _parse("tests/merge-overlap-a.xml")
    b = _parse("tests/merge-overlap-b.xml")
    before_a = ET.tostring(a)
    before_b = ET.tostring(b)
    merge_reports([a, b])
    assert ET.tostring(a) == before_a
    assert ET.tostring(b) == before_b


def test_merge_sets_bare_pycobertura_version():
    # Follow coverage.py's convention: bare version string, no tool-name prefix.
    a = _parse("tests/merge-overlap-a.xml")
    merged = merge_reports([a])
    version = merged.get("version", "")
    assert version
    assert version[0].isdigit()


def test_merge_emits_generator_comment():
    # Follow coverage.py's convention: a "Generated by ..." XML comment
    # under the root <coverage> element.
    a = _parse("tests/merge-overlap-a.xml")
    merged = merge_reports([a])
    comments = [node for node in merged if isinstance(node, ET._Comment)]
    assert len(comments) == 1
    assert "Generated by pycobertura" in comments[0].text


def test_merge_unions_sources():
    a = _parse("tests/merge-rust.xml")  # <source>src</source>
    b = _parse("tests/merge-python.xml")  # <source>app</source>
    merged = merge_reports([a, b])
    sources = [s.text for s in merged.xpath("./sources/source")]
    assert "src" in sources
    assert "app" in sources


def test_merge_aggregates_root_line_rate():
    # rust file has 6 lines (4 in lib.rs: 2 hit + 2 miss; 2 in parser.rs: 1 hit + 1 miss)
    # python file has 4 lines (2 in main.py: 2 hit; 2 in util.py: 1 hit + 1 miss)
    # Total: 10 lines, 6 hit
    a = _parse("tests/merge-rust.xml")
    b = _parse("tests/merge-python.xml")
    merged = merge_reports([a, b])
    assert merged.get("lines-valid") == "10"
    assert merged.get("lines-covered") == "6"
    # line-rate = 6/10 = 0.6
    assert float(merged.get("line-rate")) == pytest.approx(0.6)


def test_merge_raises_on_empty_input():
    with pytest.raises(ValueError):
        merge_reports([])
