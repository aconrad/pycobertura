import pytest
from lxml import etree, html

from pycobertura import Cobertura
from pycobertura.filesystem import DirectoryFileSystem
from pycobertura.reporters import HtmlReporter, HtmlReporterDelta


def make_report(source_dir, conditions, line_rate, prefix=""):
    xml = etree.Element("coverage", attrib={"line-rate": str(line_rate)})
    packages = etree.SubElement(xml, "packages")
    package = etree.SubElement(packages, "package")
    classes = etree.SubElement(package, "classes")
    cls = etree.SubElement(
        classes, "class", filename="example.py", attrib={"line-rate": str(line_rate)}
    )
    lines = etree.SubElement(cls, "lines")

    source_dir.mkdir(exist_ok=True)
    (source_dir / "example.py").write_text(
        prefix + "".join(f"line_{i}\n" for i in range(len(conditions))),
        encoding="utf-8",
    )
    for i, condition in enumerate(conditions, start=1 + bool(prefix)):
        line = etree.SubElement(lines, "line", number=str(i), hits="1")
        if condition is not None:
            line.set("branch", "true")
            line.set("condition-coverage", condition)
    return Cobertura(etree.tostring(xml), filesystem=DirectoryFileSystem(source_dir))


@pytest.fixture
def reports(tmp_path):
    before = make_report(
        tmp_path / "before",
        [
            "100% (2/2)",
            "100% (3/3)",
            "100% (2/2)",
            "100% (2/2)",
            None,
            "100% (2/2)",
            "50% (1/2)",
        ],
        1,
    )
    after = make_report(
        tmp_path / "after",
        [
            "50% (1/2)",
            "66.67% (2/3)",
            "50%",
            "0% (0/2)",
            None,
            "100% (2/2)",
            "50% (1/2)",
        ],
        0.5,
        prefix="# New comment\n",
    )
    return before, after


@pytest.mark.parametrize(
    "condition, expected",
    [
        ("75% (3/4)", {1: (3, 4)}),
        ("66.67% (2/3)", {1: (2, 3)}),
        ("50% ( 1 / 2 )", {1: (1, 2)}),
        ("50%", {}),
        ("50% (unknown)", {}),
        ("50% (3/2)", {}),
        ("50% (1/0)", {}),
        ("100% (2/2)", {}),
        ("0% (0/2)", {}),
        (None, {}),
    ],
)
def test_partial_branch_coverage(tmp_path, condition, expected):
    report = make_report(tmp_path, [condition], 1)
    assert report.partial_branch_coverage("example.py") == expected


def test_show_branch_tooltips(reports):
    _, after = reports
    document = html.fromstring(HtmlReporter(after).generate())
    assert [
        (span.text_content().strip(), span.get("title"))
        for span in document.xpath('//span[@class="partial"]')
    ] == [
        ("line_0", "1 of 2 branches covered"),
        ("line_1", "2 of 3 branches covered"),
        ("line_2", None),
        ("line_6", "1 of 2 branches covered"),
    ]
    assert not document.xpath('//span[@class!="partial"][@title]')


def test_diff_branch_tooltips_use_current_line_numbers(reports):
    before, after = reports
    document = html.fromstring(HtmlReporterDelta(before, after).generate())
    assert [
        (span.text_content(), span.get("title"))
        for span in document.xpath('//span[@class="yellow"]')
    ] == [
        ("2", "1 of 2 branches covered"),
        ("3", "2 of 3 branches covered"),
        ("4", None),
    ]
    assert [
        (span.text_content().strip(), span.get("title"))
        for span in document.xpath('//span[@class="partial"]')
    ] == [
        ("line_0", "1 of 2 branches covered"),
        ("line_1", "2 of 3 branches covered"),
        ("line_2", None),
    ]
    assert not document.xpath('//span[@class!="partial" and @class!="yellow"][@title]')


def test_diff_branch_tooltips_when_missing_column_is_hidden(reports):
    before, after = reports
    document = html.fromstring(
        HtmlReporterDelta(before, after, show_missing=False).generate()
    )
    assert not document.xpath('//span[@class="yellow"]')
    assert document.xpath('//span[@class="partial"]/@title') == [
        "1 of 2 branches covered",
        "2 of 3 branches covered",
    ]


def test_diff_branch_tooltips_without_source(reports):
    before, after = reports
    document = html.fromstring(
        HtmlReporterDelta(before, after, show_source=False).generate()
    )
    assert not document.xpath("//span[@title]")


def test_oversized_branch_counts_do_not_abort_html(tmp_path):
    import sys

    limit = getattr(sys, "get_int_max_str_digits", lambda: 0)()
    if not limit:
        pytest.skip("This Python runtime has no integer string conversion limit")
    condition = "50% (1/" + "9" * (limit + 1) + ")"
    before = make_report(tmp_path / "before", ["100% (2/2)"], 1)
    after = make_report(tmp_path / "after", [condition], 1)
    assert after.partial_branch_coverage("example.py") == {}
    for reporter in (HtmlReporter(after), HtmlReporterDelta(before, after)):
        document = html.fromstring(reporter.generate())
        partial = document.xpath('//span[@class="partial"]')
        assert partial and all(span.get("title") is None for span in partial)


@pytest.mark.parametrize(
    "condition,expected",
    [
        ("50% (1/" + "9" * 21 + ")", {}),
        ("50% (" + "9" * 21 + "/2)", {}),
        ("50% (1/18446744073709551615)", {1: (1, 18446744073709551615)}),
    ],
)
def test_branch_counts_have_a_portable_digit_limit(tmp_path, condition, expected):
    report = make_report(tmp_path, [condition], 1)
    assert report.partial_branch_coverage("example.py") == expected
