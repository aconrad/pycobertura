import click
import lxml.etree as ET

from pycobertura.cobertura import Cobertura, CoberturaDiff
from pycobertura.filesystem import filesystem_factory
from pycobertura.merge import (
    merge_reports,
    parse_source_pattern,
)
from pycobertura.reporters import (
    CsvReporter,
    CsvReporterDelta,
    GitHubAnnotationReporter,
    GitHubAnnotationReporterDelta,
    HtmlReporter,
    HtmlReporterDelta,
    JsonReporter,
    JsonReporterDelta,
    MarkdownReporter,
    MarkdownReporterDelta,
    TextReporter,
    TextReporterDelta,
    YamlReporter,
    YamlReporterDelta,
)
from pycobertura.utils import (
    get_dir_from_file_path,
    get_filenames_that_do_not_match_regex,
)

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
    source,
    source_prefix,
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


@pycobertura.command(
    help="""\
The diff command compares and shows the changes between two Cobertura reports.

NOTE: Reporting missing lines or showing the source code with the diff command
can only be accurately computed if the versions of the source code used to
generate each of the coverage reports is accessible. By default, the source
will read from the Cobertura report and resolved relatively from the report's
location. If the source is not accessible from the report's location, the
options `--source1` and `--source2` are necessary to point to the source code
directories (or zip archives). If the source is not available at all, pass
`--no-source` but missing lines and source code will not be reported.
"""
)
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

    isatty = True if output is None else output.isatty()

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

    click.echo(report, file=output, nl=isatty, color=color)

    exit_code = get_exit_code(reporter.differ, source)
    raise SystemExit(exit_code)


def _source_callback(ctx, param, value):
    parsed = []
    for v in value:
        try:
            parsed.append(parse_source_pattern(v))
        except ValueError as e:
            raise click.BadParameter(str(e), ctx=ctx, param=param)
    return parsed


@pycobertura.command(
    help="""\
Combine multiple Cobertura XML reports into a single merged report.

Hits are summed across reports for matching lines; files are unioned across
reports. Branch coverage is merged by taking the entry with the largest
denominator (most branch outcomes detected, treated as the most complete
view of the line) and, among ties, the largest numerator (most branches
covered).

Use --source to canonicalize file paths that differ across reports (e.g.
between Linux and Windows runs). A --source pattern names a filesystem
prefix that identifies a logical root; the matching prefix is stripped
from each filename. Patterns are anchored: 'src/' matches only at the
start of a path. Use '**/' to match anywhere; '*' matches a single path
segment.

Limitations:
- Cobertura XML records only the fraction of branches covered at each line
  (e.g. 1/2), not which specific branches. When reports cover different
  branches of the same line, the merged report keeps a single entry (largest
  denominator, then largest numerator) rather than unioning the covered
  branches, so it may understate the true combined branch coverage.

EXAMPLES

  pycobertura merge linux.xml windows.xml \\
    --source '/home/runner/work/repo/' \\
    --source 'C:/Users/runner/work/repo/'

  pycobertura merge a.xml b.xml c.xml -o merged.xml
"""
)
@click.argument("cobertura_files", nargs=-1, required=True)
@click.option(
    "--ignore-regex",
    default=None,
    type=str,
    help="Regex for which files to ignore from each input before merging.",
)
@click.option(
    "--source",
    "sources",
    multiple=True,
    metavar="<pattern>",
    callback=_source_callback,
    help="Filesystem prefix identifying a logical root; the matching "
    "prefix is stripped from each filename. Patterns are anchored at "
    "the start of the path; use '**/' for match-anywhere (e.g. "
    "'**/site-packages/'). Repeatable; first match wins.",
)
@click.option(
    "-o",
    "--output",
    metavar="<file>",
    type=click.File("wb"),
    help="Write merged XML to <file> instead of stdout.",
)
def merge(cobertura_files, ignore_regex, sources, output):
    """combine multiple Cobertura reports into one"""
    roots = []
    for path in cobertura_files:
        try:
            root = ET.parse(path).getroot()
        except (ET.XMLSyntaxError, OSError) as e:
            raise click.ClickException(f"Failed to read {path}: {e}")
        if ignore_regex:
            _drop_ignored_classes(root, ignore_regex)
        roots.append(root)

    merged = merge_reports(roots, sources=sources)

    report = ET.tostring(
        merged,
        xml_declaration=True,
        encoding="UTF-8",
        pretty_print=True,
    )

    isatty = True if output is None else output.isatty()
    click.echo(report, file=output, nl=isatty)


def _drop_ignored_classes(root, ignore_regex):
    """Remove <class> elements whose filename matches ignore_regex from a parsed tree."""
    classes = list(root.iterfind("./packages/package/classes/class"))
    filenames = [cls.get("filename", "") for cls in classes]
    keep = set(get_filenames_that_do_not_match_regex(filenames, ignore_regex))
    for cls in classes:
        if cls.get("filename", "") not in keep:
            cls.getparent().remove(cls)
