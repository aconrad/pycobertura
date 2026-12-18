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


def test_existing_report_survives_stylesheet_error(command, tmp_path):
    cli, args, _ = command
    output = tmp_path / "report.html"
    output.write_bytes(b"previous HTML")
    (tmp_path / "report.html.css").mkdir()
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "Could not write stylesheet" in result.output
    assert output.read_bytes() == b"previous HTML"


@pytest.mark.parametrize("existing_css", [True, False])
def test_restore_stylesheet_after_html_publish_error(
    command, tmp_path, monkeypatch, existing_css
):
    from pycobertura import cli as cli_module

    cli, args, _ = command
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    output.write_bytes(b"previous HTML")
    if existing_css:
        stylesheet.write_bytes(b"previous CSS")
    replace = cli_module.os.replace

    def fail_html_replace(source, destination):
        if destination == output:
            raise OSError("HTML publication failed")
        return replace(source, destination)

    monkeypatch.setattr(cli_module.os, "replace", fail_html_replace)
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "Could not write HTML report" in result.output
    assert output.read_bytes() == b"previous HTML"
    if existing_css:
        assert stylesheet.read_bytes() == b"previous CSS"
    else:
        assert not stylesheet.exists()


def test_partial_stylesheet_stage_write_preserves_existing_artifacts(
    command, tmp_path, monkeypatch
):
    from pathlib import Path

    cli, args, _ = command
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    output.write_bytes(b"previous HTML")
    stylesheet.write_bytes(b"previous CSS")
    write = Path.write_bytes

    def fail_stylesheet_write(path, data):
        if path.name == "stylesheet":
            write(path, data[:10])
            raise OSError("partial write")
        return write(path, data)

    monkeypatch.setattr(Path, "write_bytes", fail_stylesheet_write)
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "Could not write stylesheet" in result.output
    assert output.read_bytes() == b"previous HTML"
    assert stylesheet.read_bytes() == b"previous CSS"


def test_invalid_format_preserves_existing_report(command, tmp_path):
    cli, args, _ = command
    output = tmp_path / "report.txt"
    output.write_bytes(b"previous report")
    result = CliRunner().invoke(
        cli, ["--format", "text", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == 2
    assert output.read_bytes() == b"previous report"


def test_external_css_updates_symlink_targets(command, tmp_path):
    cli, args, expected_exit_code = command
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    target_dir = tmp_path / "targets"
    target_dir.mkdir()
    target_html = target_dir / "actual.html"
    target_css = target_dir / "actual.css"
    target_html.write_bytes(b"old HTML")
    target_css.write_bytes(b"old CSS")
    try:
        output.symlink_to(target_html)
        stylesheet.symlink_to(target_css)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == expected_exit_code
    assert output.is_symlink() and stylesheet.is_symlink()
    assert '<link rel="stylesheet" href="report.html.css">' in target_html.read_text()
    assert ".hit {" in target_css.read_text()


def test_external_css_preserves_artifact_permissions(command, tmp_path):
    import os
    import stat

    if os.name == "nt":
        pytest.skip("POSIX permission bits are not portable to Windows")
    cli, args, expected_exit_code = command
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    for path in (output, stylesheet):
        path.write_text("old")
        path.chmod(0o640)
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == expected_exit_code
    for path in (output, stylesheet):
        assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_external_css_preserves_supported_extended_attributes(tmp_path):
    import os

    if not hasattr(os, "setxattr"):
        pytest.skip("extended attributes are unavailable")
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    for path in (output, stylesheet):
        path.write_text("old")
        try:
            os.setxattr(path, "user.pycobertura-test", b"keep")
        except OSError:
            pytest.skip("filesystem does not support user extended attributes")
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
    assert result.exit_code == 0
    for path in (output, stylesheet):
        assert os.getxattr(path, "user.pycobertura-test") == b"keep"


def test_external_css_rejects_missing_parent_before_dotdot(command, tmp_path):
    cli, args, _ = command
    output = tmp_path / "report.html"
    stylesheet = tmp_path / "report.html.css"
    output.write_bytes(b"old HTML")
    stylesheet.write_bytes(b"old CSS")
    invalid = tmp_path / "missing" / ".." / "report.html"
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(invalid), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert output.read_bytes() == b"old HTML"
    assert stylesheet.read_bytes() == b"old CSS"


def test_external_css_rejects_companion_link_outside_output_dir(command, tmp_path):
    cli, args, _ = command
    report_dir = tmp_path / "reports"
    report_dir.mkdir()
    output = report_dir / "report.html"
    stylesheet = report_dir / "report.html.css"
    unrelated = tmp_path / "unrelated.css"
    output.write_bytes(b"old HTML")
    unrelated.write_bytes(b"unrelated file")
    try:
        stylesheet.symlink_to(unrelated)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "must resolve inside the report directory" in result.output
    assert stylesheet.is_symlink()
    assert output.read_bytes() == b"old HTML"
    assert unrelated.read_bytes() == b"unrelated file"


def test_external_css_accepts_case_insensitive_directory_alias(command, tmp_path):
    cli, args, expected_exit_code = command
    report_dir = tmp_path / "Reports"
    report_dir.mkdir()
    alias_dir = tmp_path / "reports"
    if not alias_dir.is_dir() or not alias_dir.samefile(report_dir):
        pytest.skip("requires a case-insensitive filesystem")
    target = report_dir / "theme.css"
    target.write_bytes(b"old CSS")
    output = alias_dir / "report.html"
    stylesheet = alias_dir / "report.html.css"
    try:
        stylesheet.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == expected_exit_code
    assert stylesheet.is_symlink()
    assert '<link rel="stylesheet" href="report.html.css">' in output.read_text()
    assert ".hit {" in target.read_text()


def test_external_css_rejects_artifacts_targeting_same_file(command, tmp_path):
    cli, args, _ = command
    output = tmp_path / "Report.html"
    output.write_bytes(b"existing report")
    # Use a case alias when available, otherwise the literal output path.
    target = tmp_path / "report.html"
    if not target.is_file() or not target.samefile(output):
        target = output
    stylesheet = tmp_path / "Report.html.css"
    try:
        stylesheet.symlink_to(target)
    except (OSError, NotImplementedError):
        pytest.skip("symlinks are unavailable")
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == ExitCodes.EXCEPTION
    assert "must have distinct targets" in result.output
    assert output.read_bytes() == b"existing report"
    assert stylesheet.is_symlink()


def test_external_css_quotes_non_utf8_filename_bytes(command, tmp_path):
    import os

    if os.name != "posix":
        pytest.skip("requires a POSIX byte filename")
    cli, args, expected_exit_code = command
    output = tmp_path / os.fsdecode(b"report-\xff.html")
    try:
        output.write_bytes(b"old report")
    except OSError:
        pytest.skip("filesystem does not support non-UTF-8 filenames")
    stylesheet = output.with_name(output.name + ".css")
    result = CliRunner().invoke(
        cli, ["--format", "html", "--external-css", "--output", str(output), *args]
    )
    assert result.exit_code == expected_exit_code
    assert '<link rel="stylesheet" href="report-%FF.html.css">' in output.read_text()
    assert ".hit {" in stylesheet.read_text()
