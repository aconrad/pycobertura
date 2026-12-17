import re

import pytest
from click.testing import CliRunner

from pycobertura.cli import ExitCodes, diff, show
from pycobertura.reporters import HtmlReporter, HtmlReporterDelta
from .utils import make_cobertura


@pytest.fixture(
    params=[
        (show, ["tests/dummy.source1/coverage.xml"], ExitCodes.OK),
        (
            diff,
            ["tests/dummy.source1/coverage.xml", "tests/dummy.source2/coverage.xml"],
            ExitCodes.COVERAGE_WORSENED,
        ),
        (
            diff,
            [
                "--no-source",
                "tests/dummy.source1/coverage.xml",
                "tests/dummy.source2/coverage.xml",
            ],
            ExitCodes.COVERAGE_WORSENED,
        ),
    ],
    ids=["show", "diff", "diff-no-source"],
)
def command(request):
    return request.param


def test_external_css(command, tmp_path):
    cli, args, expected_exit_code = command
    runner = CliRunner()
    output_dir = tmp_path / "artifacts"
    output_dir.mkdir()
    output = output_dir / "coverage #1.html"
    stylesheet = output_dir / "coverage #1.html.css"

    # Existing reports remain self-contained and don't create companion files.
    default = runner.invoke(
        cli,
        [
            "--format",
            "html",
            "--output",
            str(output),
            *args,
        ],
        catch_exceptions=False,
    )
    assert default.exit_code == expected_exit_code
    assert not stylesheet.exists()
    inline_html = output.read_text(encoding="utf-8")
    inline_css = re.search(r"<style>(.*?)</style>", inline_html, re.S).group(1)

    result = runner.invoke(
        cli,
        [
            "--format",
            "html",
            "--external-css",
            "--output",
            str(output),
            *args,
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == expected_exit_code
    assert result.output == ""
    css = stylesheet.read_text(encoding="utf-8")
    html = output.read_text(encoding="utf-8")
    assert css.strip() == inline_css.strip()
    assert ".hit {" in css
    assert ".miss {" in css
    assert ".partial {" in css

    # Only the stylesheet embedding changes; summary, highlighting classes,
    # anchors and source code remain intact, including for a non-zero diff.
    link = '<link rel="stylesheet" href="coverage%20%231.html.css">'
    assert html == re.sub(r"<style>.*?</style>", link, inline_html, flags=re.S)
    assert "<style>" not in html
    assert " style=" not in html
    assert "<script" not in html
    assert 'href="#dummy/dummy.py"' in html


@pytest.mark.parametrize("output_args", [[], ["--output", "-"]])
def test_external_css_requires_file_output(command, output_args):
    cli, args, _ = command
    result = CliRunner().invoke(
        cli,
        [
            "--format",
            "html",
            "--external-css",
            *output_args,
            *args,
        ],
    )
    assert result.exit_code == 2
    assert "--external-css requires --output <file>" in result.output


def test_external_css_requires_html_format(command, tmp_path):
    cli, args, _ = command
    output = tmp_path / "report.txt"
    result = CliRunner().invoke(
        cli,
        [
            "--format",
            "text",
            "--external-css",
            "--output",
            str(output),
            *args,
        ],
    )
    assert result.exit_code == 2
    assert "--external-css requires --format html" in result.output
    assert not output.exists()


def test_external_css_write_error(tmp_path):
    output = tmp_path / "report.html"
    (tmp_path / "report.html.css").mkdir()
    result = CliRunner().invoke(
        show,
        [
            "--format",
            "html",
            "--external-css",
            "--output",
            str(output),
            "tests/dummy.source1/coverage.xml",
        ],
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "Could not write stylesheet" in result.output
    assert not output.exists()


@pytest.mark.parametrize("reporter_class", [HtmlReporter, HtmlReporterDelta])
def test_html_reporter_stylesheet_api(reporter_class):
    cobertura1 = make_cobertura("tests/dummy.source1/coverage.xml")
    cobertura2 = make_cobertura("tests/dummy.source2/coverage.xml")
    args = (
        [cobertura1, cobertura2]
        if reporter_class is HtmlReporterDelta
        else [cobertura1]
    )
    reporter = reporter_class(*args)
    inline_html = reporter.generate()
    inline_css = re.search(r"<style>(.*?)</style>", inline_html, re.S).group(1)
    assert reporter.generate_stylesheet().strip() == inline_css.strip()

    html = reporter.generate(stylesheet_href="assets/coverage.css?a=1&b=2")
    assert '<link rel="stylesheet" href="assets/coverage.css?a=1&amp;b=2">' in html
    assert "<style>" not in html
