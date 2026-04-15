"""Tests for sf_validate._config (config file loader)."""

from __future__ import annotations

from pathlib import Path

import pytest

from sf_validate._config import load_config, _find_config_file


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _write_pyproject(directory: Path, sf_section: dict) -> Path:
    """Write a minimal pyproject.toml with [tool.sf-validate] in *directory*."""
    items = "\n".join(
        f"{k} = {_toml_value(v)}" for k, v in sf_section.items()
    )
    content = f"[tool.sf-validate]\n{items}\n"
    pyproject = directory / "pyproject.toml"
    pyproject.write_text(content, encoding="utf-8")
    return pyproject


def _write_standalone(directory: Path, section: dict) -> Path:
    """Write a .sf-validate.toml with top-level keys in *directory*."""
    items = "\n".join(f"{k} = {_toml_value(v)}" for k, v in section.items())
    cfg = directory / ".sf-validate.toml"
    cfg.write_text(items + "\n", encoding="utf-8")
    return cfg


def _toml_value(v: object) -> str:
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int):
        return str(v)
    if isinstance(v, str):
        return f'"{v}"'
    if isinstance(v, list):
        return "[" + ", ".join(f'"{x}"' for x in v) + "]"
    return str(v)


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestLoadConfigNoFile:
    def test_returns_empty_dict_when_no_config(self, tmp_path: Path, monkeypatch) -> None:
        """load_config() returns {} when no config file exists anywhere."""
        monkeypatch.chdir(tmp_path)
        # Temporarily point home at tmp_path so user config doesn't interfere
        monkeypatch.setenv("HOME", str(tmp_path))
        result = load_config()
        assert result == {}


class TestLoadConfigPyproject:
    def test_reads_tool_sf_validate_section(self, tmp_path: Path, monkeypatch) -> None:
        _write_pyproject(tmp_path, {"format": "json", "strict": True})
        monkeypatch.chdir(tmp_path)

        cfg = load_config()

        assert cfg.get("format") == "json"
        assert cfg.get("strict") is True

    def test_missing_section_returns_empty(self, tmp_path: Path, monkeypatch) -> None:
        """pyproject.toml without [tool.sf-validate] returns {}."""
        (tmp_path / "pyproject.toml").write_text(
            "[tool.pytest.ini_options]\ntestpaths = [\"tests\"]\n",
            encoding="utf-8",
        )
        monkeypatch.chdir(tmp_path)

        assert load_config() == {}

    def test_malformed_toml_returns_empty(self, tmp_path: Path, monkeypatch) -> None:
        (tmp_path / "pyproject.toml").write_text("not valid toml ]{{\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        assert load_config() == {}


class TestLoadConfigStandalone:
    def test_standalone_file_preferred_over_pyproject(self, tmp_path: Path, monkeypatch) -> None:
        """A .sf-validate.toml in the same directory takes priority over pyproject.toml."""
        _write_pyproject(tmp_path, {"format": "text"})
        _write_standalone(tmp_path, {"format": "github"})
        monkeypatch.chdir(tmp_path)

        cfg = load_config()

        assert cfg.get("format") == "github"

    def test_standalone_file_read_correctly(self, tmp_path: Path, monkeypatch) -> None:
        _write_standalone(tmp_path, {"max-errors": 50, "strict": True})
        monkeypatch.chdir(tmp_path)

        cfg = load_config()

        assert cfg.get("max-errors") == 50
        assert cfg.get("strict") is True


class TestLoadConfigWalkup:
    def test_walks_up_to_parent(self, tmp_path: Path, monkeypatch) -> None:
        """Config in a parent directory is picked up from a subdirectory."""
        _write_pyproject(tmp_path, {"format": "junit"})
        subdir = tmp_path / "subdir"
        subdir.mkdir()
        monkeypatch.chdir(subdir)

        cfg = load_config()

        assert cfg.get("format") == "junit"


class TestLoadConfigErrorPaths:
    def test_malformed_toml_emits_warning(self, tmp_path: Path, monkeypatch) -> None:
        """Malformed TOML issues a UserWarning and returns {}."""
        (tmp_path / "pyproject.toml").write_text("not valid toml ]{{\n", encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        import warnings
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            result = load_config()

        assert result == {}
        assert any("malformed" in str(w.message).lower() for w in caught)

    def test_permission_error_emits_warning(self, tmp_path: Path, monkeypatch) -> None:
        """PermissionError on config file issues a warning and returns {}."""
        cfg_path = tmp_path / ".sf-validate.toml"
        cfg_path.write_text('format = "json"\n', encoding="utf-8")
        monkeypatch.chdir(tmp_path)

        import warnings
        from unittest.mock import patch, mock_open
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            with patch("builtins.open", side_effect=PermissionError("denied")):
                result = load_config()

        assert result == {}
        assert any("denied" in str(w.message).lower() or "could not read" in str(w.message).lower() for w in caught)

    def test_first_found_wins_no_merge(self, tmp_path: Path, monkeypatch) -> None:
        """When both .sf-validate.toml and pyproject.toml exist, only the standalone is used."""
        _write_pyproject(tmp_path, {"format": "junit", "strict": True})
        _write_standalone(tmp_path, {"format": "github"})
        monkeypatch.chdir(tmp_path)

        cfg = load_config()

        # standalone wins; pyproject values (strict=True) must NOT appear
        assert cfg.get("format") == "github"
        assert "strict" not in cfg
