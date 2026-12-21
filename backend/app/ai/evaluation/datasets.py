"""Version-controlled benchmark corpus and ground-truth dataset loader."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, Field

from app.ai.evaluation.schemas import BenchmarkDataset

DEFAULT_BENCHMARK_JSON_PATH = Path(__file__).resolve().parent / "benchmark_dataset_v1.json"


class CorpusRepoVersionSpec(BaseModel):
    """One immutable commit-pinned source file version in a synthetic benchmark repo."""

    version_tag: str = Field(min_length=1, max_length=64)
    commit_sha: str = Field(min_length=1, max_length=64)
    git_blob_sha: str = Field(min_length=1, max_length=64)
    content_text: str = Field(min_length=1)


class CorpusRepoFileSpec(BaseModel):
    """Synthetic repository source file with one or more historical versions."""

    file_path: str = Field(min_length=1, max_length=1024)
    language: str = Field(min_length=1, max_length=64)
    mime_type: str = Field(min_length=1, max_length=128)
    versions: list[CorpusRepoVersionSpec] = Field(min_length=1)


class CorpusManifestEntrySpec(BaseModel):
    """Exact file-to-version mapping inside one immutable benchmark snapshot."""

    file_path: str = Field(min_length=1, max_length=1024)
    version_tag: str = Field(min_length=1, max_length=64)


class CorpusSnapshotSpec(BaseModel):
    """Synthetic repository commit snapshot specification."""

    snapshot_tag: str = Field(min_length=1, max_length=64)
    commit_sha: str = Field(min_length=1, max_length=64)
    tree_sha: str = Field(min_length=1, max_length=64)
    status: Literal["complete", "incomplete"] = "complete"
    run_oske: bool = True
    manifest: list[CorpusManifestEntrySpec] = Field(default_factory=list)


class CorpusUploadedVersionSpec(BaseModel):
    """One immutable version of an uploaded synthetic technical document."""

    version_tag: str = Field(min_length=1, max_length=64)
    content_text: str = Field(min_length=1)
    page_count: int | None = Field(default=None, ge=1)


class CorpusUploadedDocSpec(BaseModel):
    """Synthetic uploaded documentation asset."""

    title: str = Field(min_length=1, max_length=255)
    file_path: str = Field(min_length=1, max_length=1024)
    mime_type: str = Field(min_length=1, max_length=128)
    language: str | None = Field(default=None, max_length=64)
    versions: list[CorpusUploadedVersionSpec] = Field(min_length=1)


class BenchmarkCorpusSpec(BaseModel):
    """Complete deterministic synthetic repository + uploaded-doc corpus."""

    repository_full_name: str = Field(min_length=1, max_length=255)
    repo_files: list[CorpusRepoFileSpec] = Field(min_length=1)
    snapshots: list[CorpusSnapshotSpec] = Field(min_length=1)
    uploaded_docs: list[CorpusUploadedDocSpec] = Field(default_factory=list)


class BenchmarkBundle(BaseModel):
    """Paired corpus definition and independent ground-truth evaluation queries."""

    corpus: BenchmarkCorpusSpec
    dataset: BenchmarkDataset


def load_benchmark_bundle(path: Path | None = None) -> BenchmarkBundle:
    """Load and validate the version-controlled benchmark corpus and query dataset."""
    target = path or DEFAULT_BENCHMARK_JSON_PATH
    raw = json.loads(target.read_text(encoding="utf-8"))
    return BenchmarkBundle.model_validate(raw)
