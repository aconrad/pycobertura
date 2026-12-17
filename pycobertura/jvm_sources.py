"""Resolve synthetic Java and Scala filenames without modifying source files."""

from collections import defaultdict
from contextlib import contextmanager
import io
import ntpath
import os
import posixpath

from pycobertura.filesystem import FileSystem
from pycobertura.utils import memoize

JAVA_DECLARATIONS = {
    "class_declaration",
    "interface_declaration",
    "enum_declaration",
    "record_declaration",
    "annotation_type_declaration",
}
SCALA_DECLARATIONS = {
    "class_definition",
    "object_definition",
    "trait_definition",
    "enum_definition",
}


def _parsers():
    try:
        from tree_sitter import Language, Parser
        import tree_sitter_java
        import tree_sitter_scala
    except ImportError as error:
        raise ImportError(
            "JVM source resolution requires Python 3.9+ and the optional "
            "dependencies: pip install 'pycobertura[jvm-sources]'"
        ) from error

    return {
        ".java": Parser(Language(tree_sitter_java.language())),
        ".scala": Parser(Language(tree_sitter_scala.language())),
    }


def _declaration_ranges(parser, extension, source):
    """Yield (type name, start row, exclusive end row) for declarations."""
    root = parser.parse(source.encode("utf-8")).root_node
    if root.has_error:
        return

    # Java's synthetic filenames refer to top-level types. Scala's classes
    # and objects may also live inside other declarations or package blocks.
    declaration_types = (
        JAVA_DECLARATIONS if extension == ".java" else SCALA_DECLARATIONS
    )
    nodes = list(reversed(root.named_children))
    while nodes:
        node = nodes.pop()
        if extension == ".scala":
            nodes.extend(reversed(node.named_children))

        if node.type not in declaration_types:
            continue
        name = node.child_by_field_name("name")
        if name is None:
            continue
        yield (
            name.text.decode("utf-8").strip("`"),
            node.start_point.row,
            node.end_point.row + bool(node.end_point.column),
        )


class JvmSourceFileSystem(FileSystem):
    """Wrap a filesystem, resolving missing JVM sources in their package folder."""

    def __init__(self, filesystem):
        self.filesystem = filesystem
        self.parsers = _parsers()

    @memoize
    def _directory_index(self, directory):
        # Index a package once even when many reported filenames are missing.
        # Store only source paths and row ranges, not whole parsed source trees.
        index = defaultdict(lambda: defaultdict(list))
        for filename in sorted(set(self.filesystem.iter_files(directory))):
            extension = posixpath.splitext(filename)[1]
            if extension not in self.parsers:
                continue
            with self.filesystem.open(filename) as source_file:
                source = source_file.read()
            for name, start, end in _declaration_ranges(
                self.parsers[extension], extension, source
            ):
                index[name][filename].append((start, end))
        return index

    def _resolve(self, filename):
        filename = os.fspath(filename).replace("\\", "/")
        # Do not interpret absolute or parent-traversing paths as packages.
        if (
            posixpath.isabs(filename)
            or ntpath.splitdrive(filename)[0]
            or ".." in filename.split("/")
        ):
            return None
        directory, basename = posixpath.split(filename)
        name, extension = posixpath.splitext(basename)
        if extension not in self.parsers:
            return None

        candidates = self._directory_index(directory).get(name, {})
        if extension == ".scala":
            candidates = {
                path: ranges
                for path, ranges in candidates.items()
                if path.endswith(".scala")
            }
        if len(candidates) > 1:
            raise ValueError(
                f"Ambiguous source for {filename}: " + ", ".join(sorted(candidates))
            )
        return next(iter(candidates.items()), None)

    def has_file(self, filename):
        return self.filesystem.has_file(filename) or self._resolve(filename) is not None

    @contextmanager
    def open(self, filename):
        if self.filesystem.has_file(filename):
            with self.filesystem.open(filename) as source_file:
                yield source_file
            return

        resolved = self._resolve(filename)
        if resolved is None:
            # Preserve the underlying filesystem's usual missing-file error.
            with self.filesystem.open(filename) as source_file:
                yield source_file
            return

        source_path, ranges = resolved
        with self.filesystem.open(source_path) as source_file:
            lines = source_file.readlines()

        # Keep the original line numbers, while leaving unrelated declarations
        # blank. Scala companion classes and objects in the same file may share
        # a reported filename, so keep all matching ranges.
        result = ["\n"] * max(end for _, end in ranges)
        for start, end in ranges:
            result[start:end] = lines[start:end]
        with io.StringIO("".join(result)) as source_file:
            yield source_file
