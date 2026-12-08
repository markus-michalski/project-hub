"""Config loader tests, focused on the opt-in OCR flag (project-hub#167)."""
from pathlib import Path

import pytest
import tools.config as config_module
from tools.config import is_ocr_enabled


@pytest.fixture(autouse=True)
def isolated_home(monkeypatch, tmp_path):
    """Point config at an empty throwaway home and clear the per-process cache, so a
    config.yaml in the real home never leaks into these tests."""
    monkeypatch.setattr(config_module.Path, "home", staticmethod(lambda: tmp_path))
    monkeypatch.setattr(config_module, "_config_cache", None)
    yield


def _write_config(tmp_path: Path, body: str) -> None:
    cfg_dir = tmp_path / ".project-hub"
    cfg_dir.mkdir(parents=True, exist_ok=True)
    (cfg_dir / "config.yaml").write_text(body, encoding="utf-8")


def test_ocr_disabled_by_default_without_config(tmp_path):
    # No config.yaml at all: OCR must be off.
    assert is_ocr_enabled() is False


def test_ocr_disabled_by_default_with_config_not_setting_it(tmp_path):
    _write_config(tmp_path, "default_language: de\n")
    assert is_ocr_enabled() is False


def test_ocr_enabled_when_config_sets_true(tmp_path):
    _write_config(tmp_path, "ocr_images: true\n")
    assert is_ocr_enabled() is True


def test_ocr_flag_is_coerced_to_bool(tmp_path):
    # A truthy/falsey YAML value still yields a real bool, never the raw value.
    _write_config(tmp_path, "ocr_images: false\n")
    result = is_ocr_enabled()
    assert result is False
    assert isinstance(result, bool)
