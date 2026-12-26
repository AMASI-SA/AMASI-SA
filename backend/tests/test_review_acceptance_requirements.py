"""Focused CI preserves exact native pins and the local package sources."""
from pathlib import Path
from types import SimpleNamespace

from scripts import run_review_v2_acceptance as acceptance


def test_focused_requirements_preserve_local_pillow_source_and_exact_pin(tmp_path, monkeypatch):
    native = (acceptance.ROOT / "backend/requirements.txt").read_text(encoding="utf-8")
    folder = tmp_path / "backend"
    folder.mkdir()
    (folder / "requirements.txt").write_text(native, encoding="utf-8")
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    output = tmp_path / "focused.txt"
    acceptance.requirements(SimpleNamespace(output=output))
    result = output.read_text(encoding="utf-8").splitlines()
    assert "--find-links ./backend/vendor/pillow_backport" in result
    assert "--find-links ./vendor/pillow_backport" in result
    assert "pillow==13.0.0+mezan.1" in result and "pillow==13.0.0" not in result
    for line in result:
        if "==" in line and not line.startswith(("pytest-asyncio==", "mongomock-motor==")):
            assert line in native.splitlines()
    assert not any("openai==" in line for line in result)


def test_legacy_native_pins_do_not_gain_an_unrequested_package_source(tmp_path, monkeypatch):
    folder = tmp_path / "backend"
    folder.mkdir()
    pins = [name + "==1.0.0" for name in sorted(acceptance.FOCUSED_PACKAGES)]
    (folder / "requirements.txt").write_text("\n".join(pins), encoding="utf-8")
    monkeypatch.setattr(acceptance, "ROOT", tmp_path)
    output = tmp_path / "focused.txt"
    acceptance.requirements(SimpleNamespace(output=output))
    assert not any(line.startswith("--") for line in output.read_text(encoding="utf-8").splitlines())
    assert "pillow==1.0.0" in output.read_text(encoding="utf-8")
