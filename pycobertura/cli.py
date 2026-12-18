import os
import shutil
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.parse import quote_from_bytes

import click

from pycobertura.cobertura import Cobertura, CoberturaDiff
from pycobertura.reporters import (
    GitHubAnnotationReporter,
    HtmlReporter,
    TextReporter,
    CsvReporter,
    MarkdownReporter,
    JsonReporter,
    YamlReporter,
    HtmlReporterDelta,
    TextReporterDelta,
    CsvReporterDelta,
    MarkdownReporterDelta,
    JsonReporterDelta,
    YamlReporterDelta,
    GitHubAnnotationReporterDelta,
)
from pycobertura.filesystem import filesystem_factory
from pycobertura.utils import get_dir_from_file_path

pycobertura = click.Group()


reporters = {
    "html": HtmlReporter,
    "text": TextReporter,
    "csv": CsvReporter,
    "markdown": MarkdownReporter,
    "json": JsonReporter,
    "yaml": YamlReporter,
    "github-annotation": GitHubAnnotationReporter,
}


class ExitCodes:
    OK = 0
    EXCEPTION = 1
    COVERAGE_WORSENED = 2
    NOT_ALL_CHANGES_COVERED = 3
    TOTAL_MISSES_ABOVE_THRESHOLD = 4


def get_exit_code(differ: CoberturaDiff, source):
    # Compute the non-zero exit code. This is a 2-step process which involves
    # checking whether code coverage is any better first and then check if all
    # changes are covered (stricter) which can only be done if the source code
    # is available (and enabled via the --source option).

    if not differ.has_better_coverage():
        return ExitCodes.COVERAGE_WORSENED

    if source:
        if differ.has_all_changes_covered():
            return ExitCodes.OK
        else:
            return ExitCodes.NOT_ALL_CHANGES_COVERED
    else:
        return ExitCodes.OK


def get_stylesheet_path(external_css, format, output):
    if not external_css:
        return None
    if format != "html":
        raise click.UsageError("--external-css requires --format html.")
    output_name = getattr(output, "name", None)
    if not isinstance(output_name, str) or output_name in ("-", "<stdout>"):
        raise click.UsageError("--external-css requires --output <file>.")
    return Path(output_name + ".css")


def _copy_artifact_metadata(source, target):
    """Preserve existing ownership and metadata supported by the platform."""
    if hasattr(os, "chown"):
        old = source.stat()
        new = target.stat()
        if (old.st_uid, old.st_gid) != (new.st_uid, new.st_gid):
            os.chown(target, old.st_uid, old.st_gid)
    shutil.copystat(source, target)


def _resolve_artifact_target(path):
    """Resolve existing links, allowing only a nonexistent final filename."""
    try:
        return path.resolve(strict=True)
    except FileNotFoundError:
        if path.is_symlink():
            raise
        return path.parent.resolve(strict=True) / path.name


def write_html_with_external_css(reporter, output, stylesheet_path):
    """Stage both report artifacts before replacing their published paths."""
    report = reporter.generate(
        stylesheet_href=quote_from_bytes(os.fsencode(stylesheet_path.name), safe="")
    )
    css = reporter.generate_stylesheet()
    html_path = Path(output.name)
    destination = stylesheet_path
    artifact = "stylesheet"
    try:
        # Keep links intact; each actual target can be on a different
        # filesystem, so stage each file alongside its own target.
        css_target = _resolve_artifact_target(stylesheet_path)
        report_dir = stylesheet_path.parent.resolve(strict=True)
        # Compare filesystem identity, not spelling (e.g. on case-insensitive
        # macOS volumes, Reports/ and reports/ can be the same directory).
        if not any(parent.samefile(report_dir) for parent in css_target.parents):
            raise OSError(
                "Companion stylesheet must resolve inside the report directory"
            )
        destination = html_path
        artifact = "HTML report"
        html_target = _resolve_artifact_target(html_path)
        if css_target == html_target or (
            css_target.exists()
            and html_target.exists()
            and css_target.samefile(html_target)
        ):
            raise OSError("HTML report and stylesheet must have distinct targets")

        with ExitStack() as stack:
            staged = {}
            for path, target, label, content in (
                (stylesheet_path, css_target, "stylesheet", css),
                (html_path, html_target, "HTML report", report),
            ):
                destination, artifact = path, label
                if target.exists() and not target.is_file():
                    raise OSError(f"{target} is not a regular file")
                tmp = Path(stack.enter_context(TemporaryDirectory(dir=target.parent)))
                stage = tmp / ("stylesheet" if label == "stylesheet" else "report")
                stage.write_bytes(content.encode("utf-8"))
                if target.exists():
                    _copy_artifact_metadata(target, stage)
                    os.utime(stage, None)
                staged[label] = stage

            # If publishing the HTML fails, restore the previous CSS (or
            # remove the newly created one) so an old report stays usable.
            destination, artifact = stylesheet_path, "stylesheet"
            had_css = css_target.exists()
            backup_css = staged["stylesheet"].parent / "previous-stylesheet"
            if had_css:
                shutil.copyfile(css_target, backup_css)
                _copy_artifact_metadata(css_target, backup_css)
            os.replace(staged["stylesheet"], css_target)
            destination, artifact = html_path, "HTML report"
            try:
                os.replace(staged["HTML report"], html_target)
            except OSError as write_error:
                try:
                    if had_css:
                        os.replace(backup_css, css_target)
                    else:
                        css_target.unlink()
                except OSError as rollback_error:
                    raise OSError(
                        f"{write_error}; could not restore stylesheet: {rollback_error}"
                    ) from write_error
                raise
    except (OSError, RuntimeError) as exc:
        raise click.ClickException(
            f"Could not write {artifact} {destination}: {exc}"
        ) from exc


@pycobertura.command()
@click.argument("cobertura_file")
@click.option(
    "--ignore-regex",
    default=None,
    type=str,
    help="Regex for which files to ignore in output\n\t",
)
@click.option("-f", "--format", default="text", type=click.Choice(list(reporters)))
@click.option(
    "-delim",
    "--delimiter",
    default=";",
    type=str,
    help="Delimiter for csv format, e.g. ,;\n\t",
)
@click.option(
    "--annotation-title",
    default="pycobertura",
    type=str,
    help="annotation title for github annotation format",
)
@click.option(
    "--annotation-level",
    default="notice",
    type=str,
    help="annotation level for github annotation format",
)
@click.option(
    "--annotation-message",
    default="not covered",
    type=str,
    help="annotation message for github annotation format",
)
@click.option(
    "--external-css",
    is_flag=True,
    help="Write HTML styles to a companion <output>.css file. Requires --output.",
)
@click.option(
    "-o",
    "--output",
    metavar="<file>",
    type=click.File("wb"),
    help="Write output to <file> instead of stdout.",
)
@click.option(
    "-s",
    "--source",
    metavar="<source-dir-or-zip>",
    help="Provide path to source code directory for HTML output. The path can "
    "also be a zip archive instead of a directory.",
)
@click.option(
    "-p",
    "--source-prefix",
    metavar="<dir-prefix>",
    help="For every file found in the coverage report, it will use this "
    "prefix to lookup files on disk. This is especially useful when "
    "the --source is a zip archive and the files were zipped under "
    "a directory prefix that is not part of the source.",
)
@click.option(
    "--sort-by-uncovered-lines/--no-sort-by-uncovered-lines",
    default=False,
    help="Sort the summary so files with the most uncovered lines appear first.",
)
@click.option(
    "--fail-threshold",
    metavar="<threshold>",
    type=click.IntRange(min=1),
    help="Return a non-zero code if the total number of uncovered statements "
    "exceeds the threshold.",
)
def show(
    cobertura_file,
    ignore_regex,
    format,
    delimiter,
    output,
    external_css,
    source,
    source_prefix,
    sort_by_uncovered_lines,
    annotation_level,
    annotation_title,
    annotation_message,
    fail_threshold,
):
    """show coverage summary of a Cobertura report"""

    stylesheet_path = get_stylesheet_path(external_css, format, output)

    if not source:
        source = get_dir_from_file_path(cobertura_file)

    cobertura = Cobertura(
        cobertura_file,
        filesystem=filesystem_factory(source, source_prefix=source_prefix),
    )
    Reporter = reporters[format]
    reporter_kwargs = {}
    reporter_kwargs["sort_by_uncovered_lines"] = sort_by_uncovered_lines
    reporter = Reporter(cobertura, ignore_regex, **reporter_kwargs)

    if format == "csv":
        report = reporter.generate(delimiter)
    elif format == "github-annotation":
        report = reporter.generate(
            annotation_level=annotation_level,
            annotation_title=annotation_title,
            annotation_message=annotation_message,
        )
    elif stylesheet_path is not None:
        write_html_with_external_css(reporter, output, stylesheet_path)
        report = None
    else:
        report = reporter.generate()

    if report is not None:
        if not isinstance(report, bytes):
            report = report.encode("utf-8")

        isatty = True if output is None else output.isatty()
        click.echo(report, file=output, nl=isatty)

    if fail_threshold is not None:
        if cobertura.total_misses() > fail_threshold:
            raise SystemExit(ExitCodes.TOTAL_MISSES_ABOVE_THRESHOLD)


delta_reporters = {
    "text": TextReporterDelta,
    "csv": CsvReporterDelta,
    "markdown": MarkdownReporterDelta,
    "html": HtmlReporterDelta,
    "json": JsonReporterDelta,
    "yaml": YamlReporterDelta,
    "github-annotation": GitHubAnnotationReporterDelta,
}


@pycobertura.command(help="""\
The diff command compares and shows the changes between two Cobertura reports.

NOTE: Reporting missing lines or showing the source code with the diff command
can only be accurately computed if the versions of the source code used to
generate each of the coverage reports is accessible. By default, the source
will read from the Cobertura report and resolved relatively from the report's
location. If the source is not accessible from the report's location, the
options `--source1` and `--source2` are necessary to point to the source code
directories (or zip archives). If the source is not available at all, pass
`--no-source` but missing lines and source code will not be reported.
""")
@click.argument("cobertura_file1")
@click.argument("cobertura_file2")
@click.option(
    "--ignore-regex",
    default=None,
    type=str,
    help="Regex for which files to ignore in output\n\t",
)
@click.option(
    "-delim",
    "--delimiter",
    default=";",
    type=str,
    help="Delimiter for csv format, e.g. ,;\n\t",
)
@click.option(
    "--color/--no-color",
    default=None,
    help="Colorize the output. By default, pycobertura emits color codes only "
    "when standard output is connected to a terminal. This has no effect "
    "with the HTML output format.",
)
@click.option(
    "-f", "--format", default="text", type=click.Choice(list(delta_reporters))
)
@click.option(
    "--external-css",
    is_flag=True,
    help="Write HTML styles to a companion <output>.css file. Requires --output.",
)
@click.option(
    "-o",
    "--output",
    metavar="<file>",
    type=click.File("wb"),
    help="Write output to <file> instead of stdout.",
)
@click.option(
    "-s1",
    "--source1",
    metavar="<source-dir1-or-zip-archive>",
    help="Provide path to source code directory or zip archive of first "
    "Cobertura report. This is necessary if the filename path defined "
    "in the report is not accessible from the location of the report.",
)
@click.option(
    "-s2",
    "--source2",
    metavar="<source-dir2-or-zip-archive>",
    help="Like --source1 but for the second coverage report of the diff.",
)
@click.option(
    "-p1",
    "--source-prefix1",
    metavar="<dir-prefix1>",
    help="For every file found in the coverage report, it will use this "
    "prefix to lookup files on disk. This is especially useful when "
    "the --source1 is a zip archive and the files were zipped under "
    "a directory prefix that is not part of the source",
)
@click.option(
    "-p2",
    "--source-prefix2",
    metavar="<dir-prefix2>",
    help="Like --source-prefix1, but for applies for --source2.",
)
@click.option(
    "--source/--no-source",
    default=True,
    help="Show missing lines and source code. When enabled (default), this "
    "option requires access to the source code that was used to generate "
    "both Cobertura reports (see --source1 and --source2). When "
    "`--no-source` is passed, missing lines and the source code will "
    "not be displayed.",
)
@click.option(
    "--annotation-title",
    default="pycobertura",
    type=str,
    help="annotation title for github annotation format",
)
@click.option(
    "--annotation-level",
    default="notice",
    type=str,
    help="annotation level for github annotation format",
)
@click.option(
    "--annotation-message",
    default="not covered",
    type=str,
    help="annotation message for github annotation format",
)
def diff(
    cobertura_file1,
    cobertura_file2,
    ignore_regex,
    delimiter,
    color,
    format,
    output,
    external_css,
    source1,
    source2,
    source_prefix1,
    source_prefix2,
    source,
    annotation_level,
    annotation_title,
    annotation_message,
):
    """compare coverage of two Cobertura reports"""

    stylesheet_path = get_stylesheet_path(external_css, format, output)
    # Assume that the source is located in the same directory as the provided
    # coverage files if no source directories are provided.
    if not source1:
        source1 = get_dir_from_file_path(cobertura_file1)

    if not source2:
        source2 = get_dir_from_file_path(cobertura_file2)

    filesystem1 = filesystem_factory(source1, source_prefix=source_prefix1)
    cobertura1 = Cobertura(cobertura_file1, filesystem=filesystem1)

    filesystem2 = filesystem_factory(source2, source_prefix=source_prefix2)
    cobertura2 = Cobertura(cobertura_file2, filesystem=filesystem2)

    Reporter = delta_reporters[format]
    reporter_args = [cobertura1, cobertura2, ignore_regex]
    reporter_kwargs = {"show_source": source}

    # External HTML output is published by the staged writer. Accessing
    # isatty() on the lazy output would truncate the old report prematurely.
    isatty = (
        False
        if stylesheet_path is not None
        else (True if output is None else output.isatty())
    )

    if format in {"text", "csv", "json", "markdown", "yaml"}:
        color = isatty if color is None else color is True
        reporter_kwargs["color"] = color

    reporter = Reporter(*reporter_args, **reporter_kwargs)
    if format == "csv":
        report = reporter.generate(delimiter)
    elif format == "github-annotation":
        report = reporter.generate(
            annotation_level=annotation_level,
            annotation_message=annotation_message,
            annotation_title=annotation_title,
        )
    elif stylesheet_path is not None:
        write_html_with_external_css(reporter, output, stylesheet_path)
        report = None
    else:
        report = reporter.generate()

    if report is not None:
        if not isinstance(report, bytes):
            report = report.encode("utf-8")

        click.echo(report, file=output, nl=isatty, color=color)

    exit_code = get_exit_code(reporter.differ, source)
    raise SystemExit(exit_code)
