"""Repository source file filtering with security precedence and .gitignore support."""

from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import PurePosixPath

import pathspec

EXCLUDED_DIRECTORY_NAMES: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "env",
        "__pycache__",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        "dist",
        "build",
        "target",
        "out",
        ".next",
        ".nuxt",
        "coverage",
        "htmlcov",
        "vendor",
        ".terraform",
        ".idea",
        ".vscode",
    }
)

SAFE_ENV_TEMPLATE_FILENAMES: frozenset[str] = frozenset(
    {
        ".env.example",
        ".env.sample",
        ".env.template",
    }
)

SECRET_FILENAME_PATTERNS: tuple[str, ...] = (
    ".env",
    ".env.*",
    "*.pem",
    "*.key",
    "*.p12",
    "*.pfx",
    "*.crt",
    "*.der",
    "*.jks",
    "*.keystore",
    "id_rsa*",
    "id_ed25519*",
    "id_ecdsa*",
    "id_dsa*",
    ".npmrc",
    ".pypirc",
    ".netrc",
    ".htpasswd",
    "credentials.json",
    "*service-account*.json",
    "*service_account*.json",
    "secrets.*",
    "*.secret",
)

BINARY_AND_ARTIFACT_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".pyc",
        ".pyo",
        ".class",
        ".jar",
        ".war",
        ".ear",
        ".exe",
        ".dll",
        ".so",
        ".dylib",
        ".o",
        ".a",
        ".lib",
        ".bin",
        ".zip",
        ".tar",
        ".gz",
        ".tgz",
        ".bz2",
        ".xz",
        ".7z",
        ".rar",
        ".png",
        ".jpg",
        ".jpeg",
        ".gif",
        ".webp",
        ".ico",
        ".bmp",
        ".svg",
        ".woff",
        ".woff2",
        ".ttf",
        ".eot",
        ".mp3",
        ".mp4",
        ".wav",
        ".avi",
        ".mov",
        ".pdf",
        ".doc",
        ".docx",
        ".xls",
        ".xlsx",
        ".ppt",
        ".pptx",
        ".sqlite",
        ".sqlite3",
        ".db",
        ".lock",
        ".map",
    }
)

EXCLUDED_GENERATED_FILENAMES: frozenset[str] = frozenset(
    {
        "package-lock.json",
        "yarn.lock",
        "pnpm-lock.yaml",
        "poetry.lock",
        "pipfile.lock",
        "cargo.lock",
        "composer.lock",
        "gemfile.lock",
    }
)

ALLOWED_EXTENSIONS: frozenset[str] = frozenset(
    {
        ".py",
        ".pyi",
        ".java",
        ".kt",
        ".kts",
        ".js",
        ".jsx",
        ".mjs",
        ".cjs",
        ".ts",
        ".tsx",
        ".html",
        ".htm",
        ".css",
        ".scss",
        ".json",
        ".yaml",
        ".yml",
        ".toml",
        ".ini",
        ".cfg",
        ".conf",
        ".xml",
        ".properties",
        ".gradle",
        ".sql",
        ".sh",
        ".bash",
        ".ps1",
        ".go",
        ".rs",
        ".md",
        ".markdown",
        ".mdx",
        ".rst",
        ".txt",
    }
)

ALLOWED_EXACT_FILENAMES: frozenset[str] = frozenset(
    {
        "dockerfile",
        "makefile",
        "jenkinsfile",
        "procfile",
        "pom.xml",
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
        "pyproject.toml",
        "package.json",
        "tsconfig.json",
        "alembic.ini",
        "requirements.txt",
        "readme",
        "readme.md",
        "changelog",
        "changelog.md",
        "license",
        ".env.example",
        ".env.sample",
        ".env.template",
        ".gitignore",
        ".dockerignore",
    }
)


@dataclass(frozen=True)
class RepoTreeEntry:
    """Normalized candidate repository blob entry from Git Trees API."""

    path: str
    blob_sha: str
    size_bytes: int


@dataclass(frozen=True)
class FileFilterDecision:
    """Outcome for evaluating one repository tree entry."""

    included: bool
    reason: str | None = None


@dataclass(frozen=True)
class RepoFilterBatchResult:
    """Filtered list of eligible entries alongside skip counters and reasons."""

    accepted: list[RepoTreeEntry]
    skipped: list[tuple[RepoTreeEntry, str]]
    total_accepted_bytes: int


def is_security_excluded_path(file_path: str) -> str | None:
    """Return a sanitized exclusion reason if a path targets secrets or unsafe dirs."""
    if not file_path or "\\" in file_path or file_path.startswith("/") or "\x00" in file_path:
        return "unsafe_path"

    posix = PurePosixPath(file_path)
    parts = posix.parts
    if not parts or any(part in ("..", ".") for part in parts):
        return "unsafe_path"

    lowered_dirs = [part.lower() for part in parts[:-1]]
    for dir_name in lowered_dirs:
        if dir_name in EXCLUDED_DIRECTORY_NAMES:
            return f"excluded_directory:{dir_name}"

    filename_lower = posix.name.lower()
    if filename_lower in EXCLUDED_DIRECTORY_NAMES:
        return f"excluded_directory:{filename_lower}"

    if filename_lower not in SAFE_ENV_TEMPLATE_FILENAMES:
        for pattern in SECRET_FILENAME_PATTERNS:
            if fnmatch(filename_lower, pattern):
                return "secret_filename_excluded"

    return None


def compile_gitignore_spec(gitignore_lines: list[str] | None) -> pathspec.GitIgnoreSpec | None:
    """Compile optional .gitignore patterns using GitWildMatch / GitIgnore semantics."""
    if not gitignore_lines:
        return None
    return pathspec.GitIgnoreSpec.from_lines(gitignore_lines)


class RepositoryFileFilter:
    """Evaluates repository files enforcing security precedence, limits, and .gitignore."""

    def __init__(
        self,
        *,
        max_file_bytes: int = 262_144,
        max_files: int = 1500,
        max_total_bytes: int = 25 * 1024 * 1024,
        gitignore_lines: list[str] | None = None,
    ) -> None:
        self._max_file_bytes = max_file_bytes
        self._max_files = max_files
        self._max_total_bytes = max_total_bytes
        self._gitignore = compile_gitignore_spec(gitignore_lines)

    def evaluate_entry(self, entry: RepoTreeEntry) -> FileFilterDecision:
        """Determine whether a single repository blob should be fetched and indexed."""
        sec_reason = is_security_excluded_path(entry.path)
        if sec_reason is not None:
            return FileFilterDecision(included=False, reason=sec_reason)

        posix = PurePosixPath(entry.path)
        filename_lower = posix.name.lower()
        suffix_lower = posix.suffix.lower()

        if (
            filename_lower.endswith(".min.js")
            or filename_lower.endswith(".min.css")
            or filename_lower.endswith(".bundle.js")
            or filename_lower in EXCLUDED_GENERATED_FILENAMES
            or suffix_lower in BINARY_AND_ARTIFACT_EXTENSIONS
        ):
            return FileFilterDecision(included=False, reason="excluded_binary_or_artifact")

        # .gitignore applies ONLY after hard security exclusions (negations cannot expose secrets)
        if self._gitignore is not None and self._gitignore.match_file(entry.path):
            return FileFilterDecision(included=False, reason="ignored_by_gitignore")

        is_allowed_name = filename_lower in ALLOWED_EXACT_FILENAMES
        is_allowed_ext = suffix_lower in ALLOWED_EXTENSIONS
        if not (is_allowed_name or is_allowed_ext):
            return FileFilterDecision(included=False, reason="unsupported_extension")

        if entry.size_bytes < 0:
            return FileFilterDecision(included=False, reason="invalid_file_size")

        if entry.size_bytes > self._max_file_bytes:
            return FileFilterDecision(included=False, reason="file_exceeds_max_size")

        return FileFilterDecision(included=True)

    def filter_entries(self, entries: list[RepoTreeEntry]) -> RepoFilterBatchResult:
        """Filter repository tree entries while enforcing repo file count and byte caps."""
        accepted: list[RepoTreeEntry] = []
        skipped: list[tuple[RepoTreeEntry, str]] = []
        running_bytes = 0

        for entry in sorted(entries, key=lambda item: item.path):
            decision = self.evaluate_entry(entry)
            if not decision.included:
                skipped.append((entry, decision.reason or "excluded"))
                continue

            if len(accepted) >= self._max_files:
                skipped.append((entry, "repo_max_files_limit_reached"))
                continue

            if running_bytes + entry.size_bytes > self._max_total_bytes:
                skipped.append((entry, "repo_max_total_bytes_limit_reached"))
                continue

            accepted.append(entry)
            running_bytes += entry.size_bytes

        return RepoFilterBatchResult(
            accepted=accepted,
            skipped=skipped,
            total_accepted_bytes=running_bytes,
        )
