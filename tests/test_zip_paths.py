import zipfile

from pycobertura.filesystem import filesystem_factory


def test_zip_literal_member_takes_precedence_over_normalized_path(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer/pkg\\A.java", "literal")
        z.writestr("outer/pkg/A.java", "normalized")
        z.writestr("outer/pkg/B.java", "fallback")
    fs = filesystem_factory(archive, source_prefix="outer")
    for filename, expected in [
        ("pkg\\A.java", "literal"),
        ("pkg/A.java", "normalized"),
        ("pkg\\B.java", "fallback"),
    ]:
        assert fs.has_file(filename)
        with fs.open(filename) as source:
            assert source.read() == expected


def test_zip_literal_prefix_is_preserved(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer\\src/pkg\\A.java", "literal")
        z.writestr("outer/src/pkg/A.java", "normalized")
    fs = filesystem_factory(archive, source_prefix="outer\\src")
    assert fs.has_file("pkg\\A.java")
    with fs.open("pkg\\A.java") as source:
        assert source.read() == "literal"


def test_zip_slash_path_finds_backslash_member(tmp_path):
    archive = tmp_path / "source.zip"
    code = "package pkg;\nclass A {}\nclass Other {}\n"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer\\pkg\\A.java", code)
    fs = filesystem_factory(archive, source_prefix="outer")
    assert fs.has_file("pkg/A.java")
    with fs.open("pkg/A.java") as source:
        assert source.read() == code


def test_zip_ambiguous_normalized_alias_is_not_guessed(tmp_path):
    from pycobertura.filesystem import AmbiguousSourceError
    import pytest

    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("outer\\pkg/A.java", "first")
        z.writestr("outer/pkg\\A.java", "second")
    fs = filesystem_factory(archive, source_prefix="outer")
    with pytest.raises(AmbiguousSourceError, match="Multiple ZIP members"):
        fs.has_file("pkg/A.java")


def test_zip_duplicate_normalized_alias_is_not_guessed(tmp_path):
    from pycobertura.filesystem import AmbiguousSourceError
    import pytest

    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("pkg\\A.java", "first")
        with pytest.warns(UserWarning, match="Duplicate name"):
            z.writestr("pkg\\A.java", "second")
    fs = filesystem_factory(archive)
    with pytest.raises(AmbiguousSourceError, match="Multiple ZIP members"):
        fs.has_file("pkg/A.java")
    # Keep the existing literal ZIP lookup behavior.
    with fs.open("pkg\\A.java") as source:
        assert source.read() == "second"


def test_zip_separator_only_match_preserves_dot_components(tmp_path):
    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("./pkg/A.java", "dotted")
        z.writestr("pkg/A.java", "bare")
    fs = filesystem_factory(archive)
    with fs.open("./pkg\\A.java") as source:
        assert source.read() == "dotted"
    with fs.open("pkg/A.java") as source:
        assert source.read() == "bare"


def test_zip_multiple_dot_aliases_are_ambiguous(tmp_path):
    from pycobertura.filesystem import AmbiguousSourceError
    import pytest

    archive = tmp_path / "source.zip"
    with zipfile.ZipFile(archive, "w") as z:
        z.writestr("./pkg/A.java", "dotted")
        z.writestr("pkg/A.java", "bare")
    fs = filesystem_factory(archive)
    with pytest.raises(AmbiguousSourceError, match="Multiple ZIP members"):
        fs.has_file("pkg/./A.java")
