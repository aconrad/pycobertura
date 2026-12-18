import codecs
import os
import posixpath
import io
import zipfile
import subprocess

from contextlib import contextmanager


class SourceLookupError(ValueError):
    """Source lookup failed rather than simply finding no matching file."""


class AmbiguousSourceError(SourceLookupError):
    """More than one source file matches a reported type."""


class FileSystem:
    class FileNotFound(Exception):
        def __init__(self, path):
            super(self.__class__, self).__init__(path)
            self.path = path

    def iter_source_files(self, directory):
        """Yield backend-specific identifiers for direct source lookup."""
        yield from self.iter_files(directory)

    def open_source_file(self, identifier):
        return self.open(identifier)


class DirectoryFileSystem(FileSystem):
    def __init__(self, source_dir, source_prefix=None):
        self.source_dir = source_dir
        self.source_prefix = source_prefix

    def real_filename(self, filename):
        if self.source_prefix is not None:
            filename = os.path.join(self.source_prefix, filename)
        return os.path.join(self.source_dir, filename)

    def has_file(self, filename):
        # FIXME: make this O(1)
        filename = self.real_filename(filename)
        return os.path.isfile(filename)

    def iter_files(self, directory):
        """Yield logical paths of files directly inside the given directory."""
        try:
            with os.scandir(self.real_filename(directory)) as entries:
                for entry in entries:
                    if entry.is_file():
                        yield posixpath.join(directory, entry.name)
        except (FileNotFoundError, NotADirectoryError):
            return

    @contextmanager
    def open(self, filename):
        """
        Yield a file-like object for file `filename`.

        This function is a context manager.
        """
        filename = self.real_filename(filename)

        if not os.path.exists(filename):
            raise self.FileNotFound(filename)

        with codecs.open(filename, encoding="utf-8") as f:
            yield f


class ZipFileSystem(FileSystem):
    def __init__(self, zip_file, source_prefix=None):
        self.zipfile = zipfile.ZipFile(zip_file)
        self.source_prefix = source_prefix
        self._normalized_members = None

    @staticmethod
    def _normalize_member_path(path):
        # Normalize separators and redundant "." without collapsing "..".
        return "/".join(
            part
            for part in os.fspath(path).replace("\\", "/").split("/")
            if part != "."
        )

    def _normalized_filename(self, filename):
        filename = self._normalize_member_path(filename)
        if self.source_prefix is not None:
            prefix = self._normalize_member_path(self.source_prefix)
            filename = posixpath.join(prefix, filename)
        return filename

    def real_filename(self, filename):
        # Prefer the legacy literal ZIP member spelling, even if it uses
        # backslashes. Try the standard ZIP spelling only as a fallback.
        filename = os.fspath(filename)
        if self.source_prefix is None:
            exact_paths = (filename,)
        else:
            exact_paths = (
                os.path.join(self.source_prefix, filename),
                posixpath.join(self.source_prefix, filename),
            )
        for exact in exact_paths:
            try:
                self.zipfile.getinfo(exact)
            except KeyError:
                continue
            return exact
        # A separator-only match retains the caller's dot components.
        # Removing them is a weaker alias match and must not silently choose
        # between different members.
        separated = filename.replace("\\", "/")
        if self.source_prefix is not None:
            prefix = os.fspath(self.source_prefix).replace("\\", "/")
            separated = posixpath.join(prefix, separated)
        try:
            self.zipfile.getinfo(separated)
        except KeyError:
            pass
        else:
            return separated
        normalized = self._normalized_filename(filename)
        if self._normalized_members is None:
            self._normalized_members = {}
            for name in self.zipfile.namelist():
                key = self._normalize_member_path(name)
                # Preserve repeated physical members as well as distinct spellings.
                self._normalized_members.setdefault(key, []).append(name)
        matches = self._normalized_members.get(normalized, [])
        if len(matches) > 1:
            raise AmbiguousSourceError(
                f"Multiple ZIP members match {normalized}: {', '.join(sorted(matches))}"
            )
        return next(iter(matches), normalized)

    def has_file(self, filename):
        # FIXME: make this O(1)
        return self.real_filename(filename) in self.zipfile.namelist()

    def iter_source_files(self, directory):
        prefix = self._normalized_filename(directory).rstrip("/")
        prefix = prefix + "/" if prefix else ""
        prefix_length = len(prefix)
        for name in self.zipfile.namelist():
            normalized = self._normalize_member_path(name)
            if normalized.startswith(prefix):
                basename = normalized[prefix_length:]
                if basename and "/" not in basename:
                    # Keep the actual ZIP member name. A normalized alias
                    # may otherwise be redirected to a different member.
                    yield name

    def iter_files(self, directory):
        for name in self.iter_source_files(directory):
            yield posixpath.join(directory, name.replace("\\", "/").rsplit("/", 1)[-1])

    def open(self, filename):
        return self.open_source_file(self.real_filename(filename))

    @contextmanager
    def open_source_file(self, filename):
        try:
            with self.zipfile.open(filename) as f:
                with io.TextIOWrapper(f, encoding="utf-8") as t:
                    yield t
        except KeyError:
            raise self.FileNotFound(filename)


class GitFileSystem(FileSystem):
    def __init__(self, repo_folder, ref, source_prefix=None):
        self.repository = os.fspath(repo_folder)
        self.ref = ref
        self.repository_root = self._get_root_path(repo_folder)
        # the report may have been collected in a subfolder of the repository
        # root. Each file path shall thus be completed by the prefix.
        repository = self.repository.replace(os.sep, "/")
        repository_root = self.repository_root.replace(os.sep, "/")
        base_prefix = repository.replace(repository_root, "").lstrip("/")
        self.prefix = base_prefix
        if source_prefix is not None:
            source_prefix = os.fspath(source_prefix).replace(os.sep, "/")
            self.prefix = posixpath.join(base_prefix, source_prefix)
        self.prefix = posixpath.normpath(self.prefix)
        if self.prefix == ".":
            self.prefix = ""
        # Cache submodule paths and commit SHAs for the provided ref
        self._submodules = self._discover_submodules()

        # On POSIX a backslash can be a literal Git path character. Preserve
        # an existing literal prefix before trying a Windows-style alias.
        if source_prefix is not None and "\\" in source_prefix:
            ctx = self._resolve_submodule_ctx("")
            root, ref, path = ctx or (self.repository_root, self.ref, self.prefix)
            if not self._git_cat_file_check(root, f"{ref}:{path}"):
                self.prefix = posixpath.normpath(
                    posixpath.join(base_prefix, source_prefix.replace("\\", "/"))
                )
                if self.prefix == ".":
                    self.prefix = ""

    def _git_cat_file_check(self, repo_root, spec):
        """
        Call `git cat-file --batch-check --follow-symlinks`
        and return existence as bool.
        """
        args = ["git", "cat-file", "--batch-check", "--follow-symlinks"]
        input_data = f"{spec}\n".encode("utf-8", errors="surrogateescape")
        try:
            process = subprocess.Popen(
                args,
                cwd=repo_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output, _ = process.communicate(input=input_data)
            return_code = process.wait()
        except (OSError, subprocess.CalledProcessError):
            return False
        return return_code == 0 and not output.endswith(b"missing\n")

    def _git_cat_file_read(self, repo_root, spec):
        """
        Call `git cat-file --batch --follow-symlinks` and return blob content as bytes.
        Raises FileNotFound if the object is missing or on error.
        """
        args = ["git", "cat-file", "--batch", "--follow-symlinks"]
        input_data = f"{spec}\n".encode("utf-8", errors="surrogateescape")
        try:
            process = subprocess.Popen(
                args,
                cwd=repo_root,
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
            )
            output, _ = process.communicate(input=input_data)
            return_code = process.wait()
        except (OSError, subprocess.CalledProcessError):
            raise self.FileNotFound(spec)

        if return_code != 0 or output.endswith(b"missing\n"):
            raise self.FileNotFound(spec)
        lines = output.split(b"\n", 1)
        if len(lines) < 2:
            raise self.FileNotFound(spec)
        return lines[1]

    def real_filename(self, filename):
        """
        Constructs the Git path for a given filename.
        This method should NOT resolve symlinks on the local disk.
        """
        return f"{self.ref}:{self._repo_path(filename)}"

    def _repo_path(self, filename):
        prefix = f"{self.prefix}/" if self.prefix else ""
        return f"{prefix}{filename}"

    def has_file(self, filename):
        """
        Check for a file's existence in the specified commit's tree.
        """
        # If the file is within a submodule, query the submodule repository
        submodule_ctx = self._resolve_submodule_ctx(filename)
        if submodule_ctx is not None:
            submodule_root, sub_commit, rel_path = submodule_ctx
            return self._git_cat_file_check(submodule_root, f"{sub_commit}:{rel_path}")

        real_filename = self.real_filename(filename)
        return self._git_cat_file_check(self.repository_root, real_filename)

    def iter_files(self, directory):
        submodule_ctx = self._resolve_submodule_ctx(directory)
        if submodule_ctx is not None:
            root, ref, path = submodule_ctx
            spec = f"{ref}:{path}"
        else:
            root = self.repository_root
            ref = self.ref
            path = self._repo_path(directory).rstrip("/")
            spec = f"{ref}:{path}"
        try:
            output = subprocess.check_output(
                ["git", "ls-tree", "-z", spec], cwd=root, stderr=subprocess.DEVNULL
            )
        except OSError as error:
            raise SourceLookupError(
                f"Unable to list Git sources for {spec}: {error}"
            ) from error
        except subprocess.CalledProcessError as error:
            # Missing package directories are normal when comparing revisions.
            # Do not silently hide an invalid or unavailable ref itself.
            try:
                subprocess.check_output(
                    ["git", "rev-parse", "--verify", f"{ref}^{{tree}}"],
                    cwd=root,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.CalledProcessError):
                raise SourceLookupError(
                    f"Unable to read Git source ref {ref}"
                ) from error
            # A readable ref does not imply that every subtree is readable.
            # Only suppress the failure if the requested path is not a tree.
            if posixpath.normpath(path) == ".":
                raise SourceLookupError(
                    f"Unable to list Git sources for {spec}"
                ) from error
            try:
                entry = subprocess.check_output(
                    [
                        "git",
                        "--literal-pathspecs",
                        "ls-tree",
                        "-z",
                        "--full-tree",
                        ref,
                        "--",
                        path,
                    ],
                    cwd=root,
                    stderr=subprocess.DEVNULL,
                )
            except (OSError, subprocess.CalledProcessError):
                raise SourceLookupError(
                    f"Unable to list Git sources for {spec}"
                ) from error
            for item in entry.split(b"\0"):
                if item and item.split(b"\t", 1)[0].split()[1] == b"tree":
                    raise SourceLookupError(
                        f"Unable to list Git sources for {spec}"
                    ) from error
            return

        for entry in output.split(b"\0"):
            if not entry:
                continue
            metadata, name = entry.split(b"\t", 1)
            if metadata.split()[1] == b"blob":
                yield posixpath.join(
                    directory, name.decode("utf-8", errors="surrogateescape")
                )

    def _get_root_path(self, repository_folder):
        command = ["git", "rev-parse", "--show-toplevel"]
        try:
            output = subprocess.check_output(command, cwd=repository_folder)
        except (OSError, subprocess.CalledProcessError):
            raise ValueError(
                f"The folder {repository_folder} is not a valid git repository."
            )
        return output.decode("utf-8").rstrip()

    @contextmanager
    def open(self, filename):
        """
        Yield a file-like object for the given filename,
        following symlinks if necessary.

        This function is a context manager.
        """
        # If the file is within a submodule,
        # read from the submodule repository at the pinned commit
        submodule_ctx = self._resolve_submodule_ctx(filename)
        if submodule_ctx is not None:
            submodule_root, sub_commit, rel_path = submodule_ctx
            content = self._git_cat_file_read(
                submodule_root, f"{sub_commit}:{rel_path}"
            )
            yield io.StringIO(content.decode("utf-8"))
            return

        real_filename = self.real_filename(filename)
        content = self._git_cat_file_read(self.repository_root, real_filename)
        yield io.StringIO(content.decode("utf-8"))

    def _discover_submodules(self):
        """
        Discover submodule paths and SHAs for the given ref by inspecting the tree.
        Returns a mapping of submodule path -> commit SHA.
        """
        try:
            output = subprocess.check_output(
                [
                    "git",
                    "ls-tree",
                    "-r",
                    "--full-tree",
                    self.ref,
                ],
                cwd=self.repository_root,
            )
        except (OSError, subprocess.CalledProcessError):
            return {}

        submodules = {}
        for line in output.decode("utf-8", errors="replace").splitlines():
            # Expected format: "160000 commit <sha>\t<path>"
            try:
                meta, path = line.split("\t", 1)
            except ValueError:
                continue
            parts = meta.split()
            if len(parts) < 3:
                continue
            mode, obj_type, sha = parts[0], parts[1], parts[2]
            if mode == "160000" and obj_type == "commit":
                submodules[path] = sha
        return submodules

    def _resolve_submodule_ctx(self, filename):
        """
        If the path points into a submodule, return a tuple of
        (submodule_root_abs_path, submodule_commit_sha, relative_path_inside_submodule).
        Otherwise, return None.
        """
        # Match against the repository-relative path, including any source prefix.
        filename = posixpath.normpath(self._repo_path(filename))
        matching = [
            p
            for p in self._submodules.keys()
            if filename == p or filename.startswith(p + "/")
        ]
        if not matching:
            return None
        # Use the longest (deepest) match in case of nested submodules
        sub_path = max(matching, key=len)
        sub_sha = self._submodules.get(sub_path)
        if not sub_sha:
            return None

        rel_path = filename.removeprefix(sub_path).lstrip("/")
        submodule_root = os.path.join(self.repository_root, sub_path)
        if not os.path.isdir(submodule_root):
            # Submodule not checked out;
            # we cannot read without local checkout of objects
            return None
        return (submodule_root, sub_sha, rel_path)


def filesystem_factory(source, source_prefix=None, ref=None, resolve_jvm_sources=False):
    """
    The argument `source` is the location of the source code provided as a
    directory path or a file object zip archive containing the source code.

    The optional argument `source` is the location of the source code provided
    as a directory path or a file object zip archive containing the source code.

    The optional argument `ref` will be taken into account when instantiating a
    GitFileSystem, and it shall be a branch name, a commit ID or a git ref ID.

    When resolve_jvm_sources is enabled, missing Java/Scala sources may be
    resolved to declarations in sibling source files.
    """
    if zipfile.is_zipfile(source):
        filesystem = ZipFileSystem(source, source_prefix=source_prefix)
    elif ref:
        filesystem = GitFileSystem(source, ref, source_prefix=source_prefix)
    else:
        filesystem = DirectoryFileSystem(source, source_prefix=source_prefix)

    if resolve_jvm_sources:
        from pycobertura.jvm_sources import JvmSourceFileSystem

        filesystem = JvmSourceFileSystem(filesystem)

    return filesystem
