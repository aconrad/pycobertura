"""Resolve synthetic Java and Scala filenames without modifying source files."""

from collections import defaultdict
from contextlib import contextmanager
import io
import ntpath
import os
import posixpath

from pycobertura.filesystem import AmbiguousSourceError, FileSystem, SourceLookupError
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


def _normalize_source(source):
    # Tree-sitter rows advance on LF; use the same newline convention when
    # parsing and extracting lines from every filesystem.
    return source.replace("\r\n", "\n").replace("\r", "\n")


def _scala_package(package, name):
    parts = tuple(
        child.text.decode("utf-8").strip("`") for child in name.named_children
    )
    if not parts:  # package object names are single identifiers
        parts = (name.text.decode("utf-8").strip("`"),)
    if parts[0] == "_root_":
        return parts[1:]
    return package + parts


def _scala_declarations(nodes, package=(), enclosing=()):
    """Walk Scala declarations with their effective package scope."""
    for node in nodes:
        if node.type in {"package_clause", "package_object"}:
            name = node.child_by_field_name("name")
            if name is None:
                continue
            scoped_package = _scala_package(package, name)
            body = node.child_by_field_name("body")
            if body is not None:
                yield from _scala_declarations(
                    body.named_children, scoped_package, enclosing
                )
            else:
                # An unbraced package clause affects subsequent siblings.
                package = scoped_package
            continue
        child_scope = enclosing
        if node.type in SCALA_DECLARATIONS:
            yield node, package, enclosing
            # Distinct enclosing declarations are distinct type scopes, even
            # when they are companions or have the same simple name.
            child_scope = enclosing + (node.start_byte,)
        yield from _scala_declarations(node.named_children, package, child_scope)


def _java_package(root):
    for declaration in root.named_children:
        if declaration.type != "package_declaration":
            continue
        name = next(
            (
                node
                for node in declaration.named_children
                if node.type in {"identifier", "scoped_identifier"}
            ),
            None,
        )
        if name is None:
            return ()

        def identifiers(node):
            if node.type == "identifier":
                yield node.text.decode("utf-8")
            elif node.type == "scoped_identifier":
                for child in node.named_children:
                    yield from identifiers(child)

        return tuple(identifiers(name))
    return ()


def _declaration_ranges(parser, extension, source, directory):
    """Yield type names, enclosing scopes and line ranges."""
    root = parser.parse(_normalize_source(source).encode("utf-8")).root_node
    if root.has_error:
        return

    package = tuple(part for part in directory.split("/") if part and part != ".")
    if extension == ".scala":
        nodes = (
            (node, enclosing)
            for node, scope, enclosing in _scala_declarations(root.named_children)
            if scope == package
        )
    else:
        if _java_package(root) != package:
            return
        # Java's synthetic filenames refer to top-level types.
        nodes = (
            (node, ()) for node in root.named_children if node.type in JAVA_DECLARATIONS
        )

    for node, enclosing in nodes:
        name = node.child_by_field_name("name")
        if name is None:
            continue
        yield (
            name.text.decode("utf-8").strip("`"),
            enclosing,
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
        try:
            filenames = sorted(self.filesystem.iter_source_files(directory))
        except OSError as error:
            raise SourceLookupError(
                f"Unable to list JVM sources in {directory or '.'}: {error}"
            ) from error
        seen = set()
        for filename in filenames:
            extension = posixpath.splitext(filename)[1]
            if extension not in self.parsers:
                continue
            if filename in seen:
                raise AmbiguousSourceError(f"Multiple source members named {filename}")
            seen.add(filename)
            try:
                with self.filesystem.open_source_file(filename) as source_file:
                    source = source_file.read()
            except (OSError, UnicodeError, FileSystem.FileNotFound) as error:
                raise SourceLookupError(
                    f"Unable to read JVM source {filename}: {error}"
                ) from error
            for name, enclosing, start, end in _declaration_ranges(
                self.parsers[extension], extension, source, directory
            ):
                index[name][(filename, enclosing)].append((start, end))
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
                if path[0].endswith(".scala")
            }
        if len(candidates) > 1:
            paths = [path for path, _ in sorted(candidates)]
            raise AmbiguousSourceError(
                f"Ambiguous source for {filename}: " + ", ".join(paths)
            )
        return next(((path, ranges) for (path, _), ranges in candidates.items()), None)

    def iter_files(self, directory):
        yield from self.filesystem.iter_files(directory)

    def iter_source_files(self, directory):
        yield from self.filesystem.iter_source_files(directory)

    def open_source_file(self, identifier):
        return self.filesystem.open_source_file(identifier)

    def real_filename(self, filename):
        """Return the backend's ordinary path for an exact filename."""
        return self.filesystem.real_filename(filename)

    def has_file(self, filename):
        return self.filesystem.has_file(filename) or self._resolve(filename) is not None

    def synthetic_padding(self, filename):
        """Return one-based placeholder rows; genuine blank lines are not padding."""
        if self.filesystem.has_file(filename):
            return set()
        resolved = self._resolve(filename)
        if resolved is None:
            return set()
        _, ranges = resolved
        padding = set(range(1, max(end for _, end in ranges) + 1))
        for start, end in ranges:
            padding.difference_update(range(start + 1, end + 1))
        return padding

    @contextmanager
    def open(self, filename):
        if self.filesystem.has_file(filename):
            with self.filesystem.open(filename) as source_file:
                if posixpath.splitext(os.fspath(filename))[1] in self.parsers:
                    # Match the newline convention of synthetic sources even
                    # when the declaration moves into its own physical file.
                    with io.StringIO(
                        _normalize_source(source_file.read())
                    ) as normalized:
                        yield normalized
                else:
                    yield source_file
            return

        resolved = self._resolve(filename)
        if resolved is None:
            # Preserve the underlying filesystem's usual missing-file error.
            with self.filesystem.open(filename) as source_file:
                yield source_file
            return

        source_path, ranges = resolved
        with self.filesystem.open_source_file(source_path) as source_file:
            lines = io.StringIO(_normalize_source(source_file.read())).readlines()

        # Keep the original line numbers, while leaving unrelated declarations
        # blank. Scala companion classes and objects in the same file may share
        # a reported filename, so keep all matching ranges.
        result = ["\n"] * max(end for _, end in ranges)
        for start, end in ranges:
            result[start:end] = lines[start:end]
        with io.StringIO("".join(result)) as source_file:
            yield source_file
