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
