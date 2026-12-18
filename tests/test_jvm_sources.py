import subprocess
import zipfile

from click.testing import CliRunner
import pytest

from pycobertura.cli import diff, show
from pycobertura.filesystem import FileSystem, filesystem_factory

pytest.importorskip("tree_sitter")
pytest.importorskip("tree_sitter_java")
pytest.importorskip("tree_sitter_scala")


JAVA = """package example;
public class Outer {
    String fake = "class NotAType {}";
    // enum Commented { A }
    class Nested {}
}
@Deprecated
enum Hidden {
    A, B;
}
interface Other {}
record Pair(int value) {}
@interface Marker {}
"""

SCALA = """package example
object Outer {
  class Nested(val x: Int)
  val fake = "object NotAType {}"
}
// class Commented
class Hidden(val x: Int)

object Hidden {
  def make = new Hidden(1)
}
trait Other
"""


def source_tree(root, files):
    for name, content in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
    return root


def read(fs, filename):
    with fs.open(filename) as file:
        return file.read()


@pytest.mark.parametrize(
    "backend",
    [
        "directory",
        "zip",
        "git",
        "git-prefix",
        "git-prefix-slash",
        "git-prefix-windows",
        "git-prefix-literal-backslash",
        "git-root-dot",
        "git-non-utf8",
    ],
)
def test_resolve_java_in_each_filesystem(tmp_path, backend):
    root = source_tree(tmp_path / "source", {"example/Outer.java": JAVA})
    if backend == "zip":
        archive = tmp_path / "source.zip"
        with zipfile.ZipFile(archive, "w") as z:
            z.write(root / "example" / "Outer.java", "outer/example/Outer.java")
        fs = filesystem_factory(
            archive, source_prefix="outer", resolve_jvm_sources=True
        )
    elif backend.startswith("git"):
        prefix = {
            "git": None,
            "git-prefix": "src/main/java",
            "git-prefix-slash": "src/main/java/",
            "git-prefix-windows": "src\\main\\java",
            "git-prefix-literal-backslash": "src\\main\\java",
            "git-root-dot": ".",
            "git-non-utf8": None,
        }[backend]
        if backend == "git-root-dot":
            (root / "Default.java").write_text("class Default {}\nclass Hidden {}\n")
        if prefix and prefix != ".":
            if backend == "git-prefix-literal-backslash":
                import os

                if os.name != "posix":
                    pytest.skip("backslashes are literal Git path characters on POSIX")
                source_dir = root / prefix
                # A different source also exists at the slash-normalized alias.
                source_tree(
                    root / prefix.replace("\\", "/"),
                    {"example/Outer.java": "package example; class Wrong {}\n"},
                )
            else:
                source_dir = root / prefix.replace("\\", "/")
            source_dir.mkdir(parents=True)
            (root / "example").rename(source_dir / "example")
        else:
            source_dir = root
        if backend == "git-non-utf8":
            import os

            if os.name != "posix":
                pytest.skip("requires a POSIX byte filename")
            try:
                with open(
                    os.fsencode(root / "example") + b"/Invalid-\xff.java", "wb"
                ) as file:
                    file.write(b"package example;\nclass Another {}\n")
            except OSError:
                pytest.skip("filesystem does not support non-UTF-8 filenames")
        subprocess.run(["git", "init", "-q", str(root)], check=True)
        subprocess.run(["git", "-C", str(root), "add", "."], check=True)
        subprocess.run(
            [
                "git",
                "-C",
                str(root),
                "-c",
                "user.name=Test",
                "-c",
                "user.email=test@example.com",
                "commit",
                "-qm",
                "source",
            ],
            check=True,
        )
        fs = filesystem_factory(
            str(root), ref="HEAD", source_prefix=prefix, resolve_jvm_sources=True
        )
        # Resolution must read the chosen revision, not the current worktree.
        (source_dir / "example" / "Outer.java").write_text("class Changed {}")
        if backend == "git-root-dot":
            assert fs.has_file("Hidden.java")
            assert read(fs, "Hidden.java") == "\nclass Hidden {}\n"
        if backend == "git-non-utf8":
            assert read(fs, "example/Another.java") == "\nclass Another {}\n"
    else:
        fs = filesystem_factory(
            tmp_path, source_prefix="source", resolve_jvm_sources=True
        )

    assert fs.has_file("example/Hidden.java")
    assert read(fs, "example/Hidden.java") == "\n" * 6 + (
        "@Deprecated\nenum Hidden {\n    A, B;\n}\n"
    )
    assert read(fs, "example/Other.java") == "\n" * 10 + "interface Other {}\n"
    assert read(fs, "example/Pair.java") == "\n" * 11 + "record Pair(int value) {}\n"
    assert read(fs, "example/Marker.java") == "\n" * 12 + "@interface Marker {}\n"
    assert "class Outer" in read(fs, "example/Outer.java")
    assert not fs.has_file("example/Nested.java")
    assert not fs.has_file("example/NotAType.java")
    assert not fs.has_file("example/Commented.java")
    assert not (root / "example" / "Hidden.java").exists()
    with pytest.raises(FileSystem.FileNotFound):
        read(fs, "example/Missing.java")


def test_scala_classes_objects_and_companions(tmp_path):
    root = source_tree(tmp_path, {"example/Outer.scala": SCALA})
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    expected = (
        "\n" * 6
        + "class Hidden(val x: Int)\n\nobject Hidden {\n  def make = new Hidden(1)\n}\n"
    )
    assert read(fs, "example/Hidden.java") == expected
    assert read(fs, "example/Hidden.scala") == expected
    assert read(fs, "example/Nested.java") == "\n\n  class Nested(val x: Int)\n"
    assert read(fs, "example/Other.java") == "\n" * 11 + "trait Other\n"
    assert not fs.has_file("example/NotAType.java")
    assert not fs.has_file("example/Commented.scala")
    assert not fs.has_file("other/Hidden.java")
    assert not (root / "example" / "Hidden.java").exists()


def test_exact_path_takes_precedence_and_no_opt_in(tmp_path):
    root = source_tree(
        tmp_path, {"example/Outer.java": JAVA, "example/Hidden.java": "actual\n"}
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert read(fs, "example/Hidden.java") == "actual\n"
    fs = filesystem_factory(root)
    assert not fs.has_file("example/Other.java")


def test_ambiguous_source_is_not_guessed(tmp_path):
    root = source_tree(
        tmp_path, {"example/Outer.java": JAVA, "example/Misc.scala": SCALA}
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    with pytest.raises(ValueError, match="Ambiguous source for example/Hidden.java"):
        fs.has_file("example/Hidden.java")
    assert read(fs, "example/Hidden.scala").startswith("\n" * 6)


def test_invalid_or_non_jvm_sources_are_not_matched(tmp_path):
    root = source_tree(
        tmp_path,
        {
            "example/Broken.java": "class Broken { class Target",
            "example/Other.txt": "class Target {}",
        },
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert not fs.has_file("example/Target.java")
    assert not fs.has_file("example/Target.py")
    assert not fs.has_file("../Target.java")
    assert not fs.has_file("/Target.java")


def coverage_xml(tmp_path, name, filename, line_number, hits):
    path = tmp_path / name
    rate = "1" if hits else "0"
    path.write_text(f"""<coverage line-rate="{rate}"><packages><package><classes>
        <class filename="{filename}" line-rate="{rate}"><lines>
        <line number="{line_number}" hits="{hits}" />
        </lines></class></classes></package></packages></coverage>""")
    return str(path)


@pytest.mark.parametrize(
    "filename,source_name,code,line,expected",
    [
        ("example/Hidden.java", "example/Outer.java", JAVA, 9, "A, B;"),
        ("example/Hidden.java", "example/Outer.scala", SCALA, 10, "def make"),
    ],
)
def test_show_cli_highlights_unmodified_sources(
    tmp_path, filename, source_name, code, line, expected
):
    root = source_tree(tmp_path / "sources", {source_name: code})
    report = coverage_xml(tmp_path, "coverage.xml", filename, line, 0)
    result = CliRunner().invoke(
        show,
        [report, "--format", "html", "--source", str(root), "--resolve-jvm-sources"],
        catch_exceptions=False,
    )
    assert result.exit_code == 0
    assert '<span class="miss">' in result.output
    assert expected in result.output.split('<span class="miss">')[1].split("</span>")[0]
    assert "not found" not in result.output
    assert not (root / filename).exists()


def test_diff_cli_when_declaration_moves_and_line_numbers_change(tmp_path):
    original = "package example;\nclass Outer {}\nclass Hidden {\n  int x = 1;\n}\n"
    modified = "package example;\n\nclass Another {}\nclass Hidden {\n  int x = 2;\n}\n"
    before = source_tree(tmp_path / "before", {"example/Outer.java": original})
    after = source_tree(tmp_path / "after", {"example/Another.java": modified})
    file = "example/Hidden.java"
    old_report = coverage_xml(tmp_path, "old.xml", file, 4, 1)
    new_report = coverage_xml(tmp_path, "new.xml", file, 5, 0)
    result = CliRunner().invoke(
        diff,
        [
            old_report,
            new_report,
            "--format",
            "html",
            "--source1",
            str(before),
            "--source2",
            str(after),
            "--resolve-jvm-sources",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 2  # coverage worsened
    assert '<span class="miss">  int x = 2;\n</span>' in result.output
    assert '<span class="red">5</span>' in result.output
    assert not (before / file).exists()
    assert not (after / file).exists()


def test_directory_index_is_reused(tmp_path, monkeypatch):
    root = source_tree(tmp_path, {"example/Outer.java": JAVA})
    from pycobertura import jvm_sources

    original = jvm_sources._declaration_ranges
    parsed = []

    def spy(*args):
        parsed.append(args[1])
        return original(*args)

    monkeypatch.setattr(jvm_sources, "_declaration_ranges", spy)
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert fs.has_file("example/Hidden.java")
    assert read(fs, "example/Other.java")
    assert not fs.has_file("example/NotAType.java")
    assert parsed == [".java"]


def test_scala_reported_with_java_extension(tmp_path):
    root = source_tree(
        tmp_path, {"example/Hidden.scala": "package example\nclass Hidden\n"}
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert read(fs, "example/Hidden.java") == "\nclass Hidden\n"


def test_zip_source_prefix_with_windows_separators(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer/src/example/Outer.java", JAVA)
    fs = filesystem_factory(
        archive, source_prefix="outer\\src", resolve_jvm_sources=True
    )
    assert read(fs, "example\\Hidden.java").splitlines()[8] == "    A, B;"
    assert read(fs, "example\\Outer.java") == JAVA


def test_preserve_line_numbers_with_crlf_and_unicode(tmp_path):
    source = tmp_path / "Outer.java"
    content = (
        'class Outer { String s = "é"; }\r\n\r\nclass Hidden {\r\n    int n = 1;\r\n}'
    )
    source.write_bytes(content.encode("utf-8"))
    fs = filesystem_factory(tmp_path, resolve_jvm_sources=True)
    assert read(fs, "Hidden.java").splitlines() == [
        "",
        "",
        "class Hidden {",
        "    int n = 1;",
        "}",
    ]


def test_moved_declaration_with_all_changes_covered(tmp_path):
    before = source_tree(
        tmp_path / "before",
        {"Outer.java": "class Outer {}\nclass Hidden {\n  int x = 1;\n}\n"},
    )
    after = source_tree(
        tmp_path / "after",
        {
            "Outer.java": (
                "class Outer {}\ninterface Other {}\n"
                "class Hidden {\n  int x = 2;\n}\n"
            )
        },
    )
    old_report = coverage_xml(tmp_path, "old.xml", "Hidden.java", 3, 1)
    new_report = coverage_xml(tmp_path, "new.xml", "Hidden.java", 4, 1)
    result = CliRunner().invoke(
        diff,
        [
            old_report,
            new_report,
            "--format",
            "html",
            "--source1",
            str(before),
            "--source2",
            str(after),
            "--resolve-jvm-sources",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0
    assert '<span class="hit">  int x = 2;\n</span>' in result.output


def test_synthetic_padding_keeps_real_blank_lines(tmp_path):
    root = source_tree(
        tmp_path, {"Outer.java": "// unrelated\nclass Hidden {\n\n  int x = 1;\n}\n"}
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert fs.synthetic_padding("Hidden.java") == {1}
    assert fs.synthetic_padding("Outer.java") == set()
    assert read(fs, "Hidden.java").splitlines()[2] == ""


@pytest.mark.parametrize(
    "nested_package",
    [
        "package sub { class Hidden }",
        "package sub:\n  class Hidden",
    ],
)
def test_scala_package_scope(tmp_path, nested_package):
    root = source_tree(
        tmp_path,
        {
            "example/Outer.scala": f"package example\n{nested_package}\nclass Outer\n",
            "example/Types.scala": (
                "package example {\n  class Hidden\n" "  object Hidden\n}\n"
            ),
        },
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert read(fs, "example/Hidden.java") == "\n  class Hidden\n  object Hidden\n"
    (root / "example" / "Types.scala").unlink()
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert not fs.has_file("example/Hidden.java")


def test_scala_sequential_package_clauses(tmp_path):
    root = source_tree(
        tmp_path,
        {"example/sub/Outer.scala": ("package example\npackage sub\nclass Hidden\n")},
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert read(fs, "example/sub/Hidden.java") == "\n\nclass Hidden\n"


def test_cr_only_java_source_preserves_coverage_lines(tmp_path):
    source = tmp_path / "Outer.java"
    source.write_bytes(b"class Outer {}\rclass Hidden {\r  int x = 1;\r}\r")
    report = coverage_xml(tmp_path, "coverage.xml", "Hidden.java", 3, 0)
    result = CliRunner().invoke(
        show,
        [
            report,
            "--format",
            "html",
            "--source",
            str(tmp_path),
            "--resolve-jvm-sources",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0
    assert '<span class="miss">  int x = 1;\n</span>' in result.output


@pytest.mark.parametrize("command", [show, diff])
def test_ambiguous_source_cli_diagnostic(tmp_path, command):
    root = source_tree(
        tmp_path / "sources",
        {"A.java": "class Hidden {}\n", "B.java": "class Hidden {}\n"},
    )
    report = coverage_xml(tmp_path, "coverage.xml", "Hidden.java", 1, 1)
    args = (
        [report, "--source", str(root)]
        if command == show
        else [report, report, "--source1", str(root), "--source2", str(root)]
    )
    output = tmp_path / "report.html"
    output.write_bytes(b"existing report")
    result = CliRunner().invoke(
        command,
        [*args, "--format", "html", "--resolve-jvm-sources", "--output", str(output)],
        catch_exceptions=False,
    )
    assert result.exit_code == 1
    assert "Error: Ambiguous source for Hidden.java: A.java, B.java" in result.output
    assert output.read_bytes() == b"existing report"


def test_synthetic_to_exact_crlf_source_does_not_create_edits(tmp_path):
    before = source_tree(
        tmp_path / "before",
        {"Outer.java": "class Outer {}\nclass Hidden {\n  int x = 1;\n}\n"},
    )
    after = source_tree(
        tmp_path / "after", {"Hidden.java": "class Hidden {\n  int x = 1;\n}\n"}
    )
    for root, name in [(before, "Outer.java"), (after, "Hidden.java")]:
        path = root / name
        path.write_bytes(path.read_bytes().replace(b"\n", b"\r\n"))
    old = coverage_xml(tmp_path, "old.xml", "Hidden.java", 3, 0)
    new = coverage_xml(tmp_path, "new.xml", "Hidden.java", 2, 0)
    result = CliRunner().invoke(
        diff,
        [
            old,
            new,
            "--format",
            "html",
            "--source1",
            str(before),
            "--source2",
            str(after),
            "--resolve-jvm-sources",
        ],
        catch_exceptions=False,
    )
    assert result.exit_code == 0


@pytest.mark.parametrize(
    "literal", ["outer\\src/example/Outer.java", "outer\\src\\example\\Outer.java"]
)
def test_zip_synthetic_sources_use_actual_members(tmp_path, literal):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr(literal, "package example;\nclass Literal {}\n")
        z.writestr(
            "outer/src/example/Outer.java", "package example;\nclass Hidden {}\n"
        )
    fs = filesystem_factory(
        archive, source_prefix="outer\\src", resolve_jvm_sources=True
    )
    assert read(fs, "example/Hidden.java") == "\nclass Hidden {}\n"
    assert read(fs, "example/Literal.java") == "\nclass Literal {}\n"


def test_java_declared_package_must_match(tmp_path):
    root = source_tree(
        tmp_path,
        {
            "example/Other.java": "package different;\nclass Hidden {}\n",
            "example/Outer.java": "package example;\nclass Hidden {}\n",
        },
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert read(fs, "example/Hidden.java") == "\nclass Hidden {}\n"
    (root / "example" / "Outer.java").unlink()
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    assert not fs.has_file("example/Hidden.java")


def test_same_named_scala_nested_types_are_ambiguous(tmp_path):
    root = source_tree(
        tmp_path,
        {"Outer.scala": "object A { class Hidden }\nobject B { class Hidden }\n"},
    )
    fs = filesystem_factory(root, resolve_jvm_sources=True)
    with pytest.raises(ValueError, match="Ambiguous source for Hidden.java"):
        fs.has_file("Hidden.java")


def test_ambiguous_cli_escapes_control_characters(tmp_path):
    archive = tmp_path / "src.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("A\x1b[2J.java", "class Hidden {}\n")
        z.writestr("B.java", "class Hidden {}\n")
    report = coverage_xml(tmp_path, "coverage.xml", "Hidden.java", 1, 1)
    result = CliRunner().invoke(
        show,
        [report, "--source", str(archive), "--format", "html", "--resolve-jvm-sources"],
        catch_exceptions=False,
        color=True,
    )
    assert result.exit_code == 1
    assert "\x1b" not in result.output
    assert r"A\x1b[2J.java" in result.output


def test_wrapped_filesystem_real_filename(tmp_path):
    fs = filesystem_factory(tmp_path, resolve_jvm_sources=True)
    assert fs.real_filename("Outer.java") == str(tmp_path / "Outer.java")


def test_invalid_git_ref_is_not_a_missing_package(tmp_path, monkeypatch):
    root = source_tree(tmp_path, {"example/Outer.java": JAVA})
    subprocess.run(["git", "init", "-q", str(root)], check=True)
    subprocess.run(["git", "-C", str(root), "add", "."], check=True)
    subprocess.run(
        [
            "git",
            "-C",
            str(root),
            "-c",
            "user.name=Test",
            "-c",
            "user.email=test@example.com",
            "commit",
            "-qm",
            "source",
        ],
        check=True,
    )
    fs = filesystem_factory(str(root), ref="HEAD", resolve_jvm_sources=True)
    assert not fs.has_file("missing/Hidden.java")
    fs = filesystem_factory(str(root), ref="missing-ref", resolve_jvm_sources=True)
    with pytest.raises(ValueError, match="Unable to read Git source ref missing-ref"):
        fs.has_file("Hidden.java")

    fs = filesystem_factory(str(root), ref="HEAD", resolve_jvm_sources=True)
    check_output = subprocess.check_output

    def broken_subtree(args, **kwargs):
        if args == ["git", "ls-tree", "-z", "HEAD:example"]:
            raise subprocess.CalledProcessError(128, args)
        return check_output(args, **kwargs)

    monkeypatch.setattr(subprocess, "check_output", broken_subtree)
    with pytest.raises(ValueError, match="Unable to list Git sources for HEAD:example"):
        fs.has_file("example/Hidden.java")


def test_moved_declaration_with_coverage_only_regression(tmp_path):
    from pycobertura.cobertura import CoberturaDiff, Line
    from .utils import make_cobertura

    before = source_tree(
        tmp_path / "before",
        {"Outer.java": "class Outer {}\nclass Hidden {\n  int x = 1;\n}\n"},
    )
    after = source_tree(
        tmp_path / "after",
        {"Other.java": "class Other {}\n\nclass Hidden {\n  int x = 1;\n}\n"},
    )
    old_report = coverage_xml(tmp_path, "old.xml", "Hidden.java", 3, 1)
    new_report = coverage_xml(tmp_path, "new.xml", "Hidden.java", 4, 0)
    differ = CoberturaDiff(
        make_cobertura(old_report, source=before, resolve_jvm_sources=True),
        make_cobertura(new_report, source=after, resolve_jvm_sources=True),
    )
    assert Line(4, "  int x = 1;\n", "miss", "cov-down") in differ.file_source(
        "Hidden.java"
    )


def test_zip_backslash_member_exact_match_keeps_full_source(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("example\\Outer.java", JAVA)
    fs = filesystem_factory(archive, resolve_jvm_sources=True)
    assert fs.has_file("example/Outer.java")
    assert read(fs, "example/Outer.java") == JAVA
    assert fs.synthetic_padding("example/Outer.java") == set()


def test_zip_dot_components_preserve_exact_and_synthetic_lookup(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("source/./example/Outer.java", JAVA)
    fs = filesystem_factory(archive, source_prefix="./source", resolve_jvm_sources=True)
    assert read(fs, "./example/Outer.java") == JAVA
    assert read(fs, "./example/Hidden.java") == "\n" * 6 + (
        "@Deprecated\nenum Hidden {\n    A, B;\n}\n"
    )


def test_unreadable_sibling_has_handled_cli_error(tmp_path, monkeypatch):
    from pycobertura.filesystem import DirectoryFileSystem

    root = source_tree(
        tmp_path / "sources",
        {"A.java": "class Hidden {}\n", "B.java": "class Other {}\n"},
    )
    original = DirectoryFileSystem.open_source_file

    def inaccessible(fs, filename):
        if filename == "B.java":
            raise PermissionError("test read failure")
        return original(fs, filename)

    monkeypatch.setattr(DirectoryFileSystem, "open_source_file", inaccessible)
    report = coverage_xml(tmp_path, "coverage.xml", "Hidden.java", 1, 1)
    result = CliRunner().invoke(
        show,
        [report, "--format", "html", "--source", str(root), "--resolve-jvm-sources"],
        catch_exceptions=False,
    )
    assert result.exit_code == 1
    assert "Error: Unable to read JVM source B.java: test read failure" in result.output


def test_duplicate_zip_members_are_ambiguous_for_synthetic_lookup(tmp_path):
    from pycobertura.filesystem import AmbiguousSourceError

    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("./example/Outer.java", JAVA)
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("./example/Outer.java", "\n" + JAVA)
    fs = filesystem_factory(archive, resolve_jvm_sources=True)
    with pytest.raises(AmbiguousSourceError, match="Multiple source members"):
        fs.has_file("example/Hidden.java")
    assert read(fs, "./example/Outer.java") == "\n" + JAVA


def test_wrapper_delegates_zip_source_enumeration(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer/example/Outer.java", JAVA)
    fs = filesystem_factory(archive, source_prefix="outer", resolve_jvm_sources=True)
    assert list(fs.iter_files("example")) == ["example/Outer.java"]
    identifiers = list(fs.iter_source_files("example"))
    assert identifiers == ["outer/example/Outer.java"]
    with fs.open_source_file(identifiers[0]) as source:
        assert source.read() == JAVA


def test_unreadable_package_has_handled_cli_error(tmp_path, monkeypatch):
    from pycobertura.filesystem import DirectoryFileSystem

    root = source_tree(tmp_path / "sources", {"example/Outer.java": JAVA})

    def inaccessible(fs, directory):
        raise PermissionError("test enumeration failure")

    monkeypatch.setattr(DirectoryFileSystem, "iter_files", inaccessible)
    report = coverage_xml(tmp_path, "coverage.xml", "example/Hidden.java", 9, 1)
    result = CliRunner().invoke(
        show,
        [report, "--format", "html", "--source", str(root), "--resolve-jvm-sources"],
        catch_exceptions=False,
    )
    assert result.exit_code == 1
    assert (
        "Error: Unable to list JVM sources in example: test enumeration failure"
        in result.output
    )
