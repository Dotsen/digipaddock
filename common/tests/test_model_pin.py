"""model_pin.py: the commit a Hugging Face cache loads a model at, and its pin (KD-9627)."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from kd import model_pin

SCRIPT = Path(model_pin.__file__)
REPO = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
OLD, NEW = "a" * 40, "b" * 40


def _cache(tmp_path: Path, main: str = OLD, snapshots=(OLD,)) -> Path:
    model = (
        tmp_path
        / "hub"
        / "models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2"
    )
    (model / "refs").mkdir(parents=True)
    (model / "refs" / "main").write_text(
        main, encoding="ascii"
    )  # as huggingface_hub writes it: no line end
    for rev in snapshots:
        (model / "snapshots" / rev).mkdir(parents=True)
    return tmp_path / "hub"


def _run(*args: str):
    return subprocess.run(
        [sys.executable, "-I", str(SCRIPT), *args],
        capture_output=True,
        text=True,
        timeout=30,
    )


def test_the_cache_loads_what_its_main_names(tmp_path):
    cache = _cache(tmp_path)
    assert model_pin.revision(cache, REPO) == OLD
    assert model_pin.listed(cache) == [(REPO, OLD)]
    proc = _run("list", str(cache))
    assert (proc.returncode, proc.stdout) == (0, f"{REPO} {OLD}\n")
    proc = _run("show", str(cache), REPO)
    assert (proc.returncode, proc.stdout) == (0, f"{OLD}\n")


def test_check_fails_when_the_server_would_load_another_snapshot(tmp_path):
    cache = _cache(tmp_path, snapshots=(OLD, NEW))
    model_pin.check(cache, REPO, OLD)
    with pytest.raises(
        model_pin.PinError, match="loads a+, the version catalog pins b+"
    ):
        model_pin.check(cache, REPO, NEW)
    proc = _run("check", str(cache), REPO, NEW)
    assert proc.returncode == 1 and "the version catalog pins" in proc.stderr
    with pytest.raises(model_pin.PinError, match="not in the cache"):
        model_pin.check(cache, "org/other", OLD)
    with pytest.raises(model_pin.PinError, match="not a commit"):
        model_pin.check(cache, REPO, "main")


def test_check_fails_without_the_snapshot(tmp_path):
    cache = _cache(tmp_path, main=NEW, snapshots=(OLD,))
    with pytest.raises(model_pin.PinError, match="no snapshot"):
        model_pin.check(cache, REPO, NEW)


def test_pin_points_main_at_a_downloaded_snapshot_only(tmp_path):
    cache = _cache(tmp_path, snapshots=(OLD, NEW))
    assert _run("pin", str(cache), REPO, NEW).returncode == 0
    assert model_pin.revision(cache, REPO) == NEW
    model_pin.check(cache, REPO, NEW)
    assert not list(
        (cache / f"models--{REPO.replace('/', '--')}" / "refs").glob(".main*")
    )  # no temporary left
    with pytest.raises(model_pin.PinError, match="download that revision first"):
        model_pin.pin(cache, REPO, "c" * 40)
    assert model_pin.revision(cache, REPO) == NEW


def test_pin_never_writes_through_a_link(tmp_path):
    cache = _cache(tmp_path, snapshots=(OLD, NEW))
    refs = cache / f"models--{REPO.replace('/', '--')}" / "refs"
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (refs / "main").unlink()
    refs.rmdir()
    refs.symlink_to(elsewhere)
    with pytest.raises(model_pin.PinError, match="not a folder"):
        model_pin.pin(cache, REPO, NEW)
    assert list(elsewhere.iterdir()) == []


@pytest.mark.parametrize("repo", ["../x", "a/../../b", "no-slash", "a/b/c", "a/.."])
def test_a_repository_is_org_and_name(tmp_path, repo):
    with pytest.raises(model_pin.PinError):
        model_pin.folder(tmp_path, repo)


def test_usage_and_an_empty_cache(tmp_path):
    assert _run().returncode == 2 and _run("pin", str(tmp_path)).returncode == 2
    proc = _run("list", str(tmp_path))
    assert proc.returncode == 1 and "no model" in proc.stderr
