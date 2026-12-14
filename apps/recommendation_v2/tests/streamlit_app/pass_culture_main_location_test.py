"""Unit tests for the `pass-culture-main` location resolution (`streamlit/services/pass_culture_main_location.py`)."""

import importlib.util
import subprocess
from pathlib import Path

import pytest


# `streamlit/services` would clash with `src/services` on `sys.path`: load the module by file path.
_MODULE_PATH = Path(__file__).resolve().parents[2] / "streamlit" / "services" / "pass_culture_main_location.py"
_spec = importlib.util.spec_from_file_location("streamlit_pass_culture_main_location", _MODULE_PATH)
assert _spec is not None
assert _spec.loader is not None
location = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(location)


@pytest.fixture
def isolated_settings(tmp_path, monkeypatch):
    monkeypatch.setattr(location, "LOCAL_SETTINGS_PATH", tmp_path / "settings.json")
    return tmp_path


def _make_checkout(path: Path) -> Path:
    (path / "api" / "src" / "pcapi").mkdir(parents=True)
    return path


def test_no_default_when_nothing_saved(isolated_settings):
    assert location.get_pass_culture_main_dir() is None
    with pytest.raises(location.PassCultureMainDirNotConfiguredError):
        location.get_pcapi_dir()
    assert "non renseigné" in location.get_pass_culture_main_dir_error(None)


def test_saved_path_is_used(isolated_settings):
    location.save_pass_culture_main_dir(isolated_settings / "saved")
    assert location.LOCAL_SETTINGS_PATH.is_file()
    assert location.get_pass_culture_main_dir() == isolated_settings / "saved"
    assert location.get_pcapi_dir() == isolated_settings / "saved" / "api"


def test_corrupted_settings_file_is_ignored(isolated_settings):
    location.LOCAL_SETTINGS_PATH.write_text("not json")
    assert location.get_pass_culture_main_dir() is None


def test_pick_directory_returns_none_when_cancelled(monkeypatch):
    monkeypatch.setattr(
        location.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 1, stdout="", stderr="User canceled. (-128)"),
    )
    assert location.pick_directory() is None


def test_pick_directory_returns_chosen_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(
        location.subprocess,
        "run",
        lambda *args, **kwargs: subprocess.CompletedProcess(args, 0, stdout=f"{tmp_path}/\n", stderr=""),
    )
    assert location.pick_directory(tmp_path) == tmp_path


def test_path_validation(isolated_settings):
    checkout = _make_checkout(isolated_settings / "checkout")
    (isolated_settings / "other").mkdir()

    assert location.get_pass_culture_main_dir_error(checkout) is None
    assert "introuvable" in location.get_pass_culture_main_dir_error(isolated_settings / "missing")
    assert "api/src/pcapi" in location.get_pass_culture_main_dir_error(isolated_settings / "other")
