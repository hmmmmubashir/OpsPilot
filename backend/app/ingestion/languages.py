"""Deterministic language classification for repository source and doc files."""

from pathlib import PurePosixPath

_EXTENSION_LANGUAGE_MAP: dict[str, str] = {
    ".py": "python",
    ".pyi": "python",
    ".java": "java",
    ".kt": "kotlin",
    ".kts": "kotlin",
    ".js": "javascript",
    ".jsx": "javascript",
    ".mjs": "javascript",
    ".cjs": "javascript",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".html": "html",
    ".htm": "html",
    ".css": "css",
    ".scss": "scss",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".toml": "toml",
    ".ini": "ini",
    ".cfg": "ini",
    ".conf": "ini",
    ".xml": "xml",
    ".properties": "properties",
    ".gradle": "gradle",
    ".sql": "sql",
    ".sh": "shell",
    ".bash": "shell",
    ".ps1": "powershell",
    ".go": "go",
    ".rs": "rust",
    ".md": "markdown",
    ".markdown": "markdown",
    ".mdx": "markdown",
    ".rst": "rst",
    ".txt": "text",
}

_FILENAME_LANGUAGE_MAP: dict[str, str] = {
    "dockerfile": "dockerfile",
    "makefile": "makefile",
    "jenkinsfile": "groovy",
    "pom.xml": "xml",
    "build.gradle": "gradle",
    "build.gradle.kts": "kotlin",
    "pyproject.toml": "toml",
    "package.json": "json",
    "requirements.txt": "text",
    "readme": "markdown",
    "readme.md": "markdown",
    "changelog.md": "markdown",
}


def detect_language(file_path: str) -> str | None:
    """Detect source language from repository-relative POSIX path or filename."""
    posix = PurePosixPath(file_path)
    name_lower = posix.name.lower()
    if name_lower in _FILENAME_LANGUAGE_MAP:
        return _FILENAME_LANGUAGE_MAP[name_lower]
    suffix = posix.suffix.lower()
    return _EXTENSION_LANGUAGE_MAP.get(suffix)
