from functools import wraps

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
from pycobertura.filesystem import SourceLookupError, filesystem_factory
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


def _source_filesystem(source, source_prefix, resolve_jvm_sources):
    try:
        return filesystem_factory(
            source,
            source_prefix=source_prefix,
            resolve_jvm_sources=resolve_jvm_sources,
        )
    except ImportError as error:
        raise click.ClickException(str(error)) from error


def _handle_source_errors(func):
    @wraps(func)
    def wrapper(*args, **kwargs):
        try:
            return func(*args, **kwargs)
        except SourceLookupError as error:
            # Paths in reports and archives can contain terminal controls.
            message = "".join(
                char if char.isprintable() else repr(char)[1:-1] for char in str(error)
            )
            raise click.ClickException(message) from error

    return wrapper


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
    "--resolve-jvm-sources",
    is_flag=True,
    help="Resolve missing Java/Scala files to declarations in sibling files. "
    "Requires the optional jvm-sources extra.",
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
@_handle_source_errors
def show(
    cobertura_file,
    ignore_regex,
    format,
    delimiter,
    output,
    source,
    source_prefix,
    resolve_jvm_sources,
    sort_by_uncovered_lines,
    annotation_level,
    annotation_title,
    annotation_message,
    fail_threshold,
):
    """show coverage summary of a Cobertura report"""

    if not source:
        source = get_dir_from_file_path(cobertura_file)

    cobertura = Cobertura(
        cobertura_file,
        filesystem=_source_filesystem(source, source_prefix, resolve_jvm_sources),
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
    else:
        report = reporter.generate()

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
    "--resolve-jvm-sources",
    is_flag=True,
    help="Resolve missing Java/Scala files to declarations in sibling files. "
    "Requires the optional jvm-sources extra.",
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
@_handle_source_errors
def diff(
    cobertura_file1,
    cobertura_file2,
    ignore_regex,
    delimiter,
    color,
    format,
    output,
    source1,
    source2,
    source_prefix1,
    source_prefix2,
    resolve_jvm_sources,
    source,
    annotation_level,
    annotation_title,
    annotation_message,
):
    """compare coverage of two Cobertura reports"""
    # Assume that the source is located in the same directory as the provided
    # coverage files if no source directories are provided.
    if not source1:
        source1 = get_dir_from_file_path(cobertura_file1)

    if not source2:
        source2 = get_dir_from_file_path(cobertura_file2)

    filesystem1 = _source_filesystem(source1, source_prefix1, resolve_jvm_sources)
    cobertura1 = Cobertura(cobertura_file1, filesystem=filesystem1)

    filesystem2 = _source_filesystem(source2, source_prefix2, resolve_jvm_sources)
    cobertura2 = Cobertura(cobertura_file2, filesystem=filesystem2)

    Reporter = delta_reporters[format]
    reporter_args = [cobertura1, cobertura2, ignore_regex]
    reporter_kwargs = {"show_source": source}

    # Click opens a lazy named output on isatty(), truncating an existing
    # file before source resolution can fail. Named outputs are non-terminal
    # by default; stdout retains its usual terminal detection.
    if output is None:
        isatty = True
    elif getattr(output, "name", None) in (None, "-", "<stdout>", "<stderr>"):
        isatty = output.isatty()
    else:
        isatty = False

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
    else:
        report = reporter.generate()

    if not isinstance(report, bytes):
        report = report.encode("utf-8")

    exit_code = get_exit_code(reporter.differ, source)
    click.echo(report, file=output, nl=isatty, color=color)
    raise SystemExit(exit_code)
