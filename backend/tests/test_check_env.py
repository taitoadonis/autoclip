import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from backend.scripts import check_env


SCRIPT_PATH = Path(check_env.__file__).resolve()


def test_read_requirements(tmp_path):
    requirements = tmp_path / "requirements.txt"
    requirements.write_text(
        """
# 依赖清单
    # 已移除的依赖
fastapi
uvicorn[standard]>=0.20  # web server
celery[redis]
python-jose[cryptography]==3.3.0
passlib[bcrypt] ~= 1.7
qrcode[pil]
yt-dlp>=2024.12.13
redis!=4.0,<6.0
requests; python_version >= "3.9"
aiofiles @ https://example.invalid/aiofiles.whl

""",
        encoding="utf-8",
    )

    assert check_env.read_requirements(requirements) == [
        "fastapi", "uvicorn", "celery", "python-jose", "passlib",
        "qrcode", "yt-dlp", "redis", "requests", "aiofiles",
    ]


@pytest.mark.parametrize("package,module_name", [
    ("fastapi", "fastapi"),
    ("uvicorn", "uvicorn"),
    ("python-jose", "jose"),
    ("passlib", "passlib"),
    ("qrcode", "qrcode"),
    ("yt-dlp", "yt_dlp"),
    ("python-multipart", "multipart"),
    ("celery", "celery"),
    ("redis", "redis"),
    ("pydantic-settings", "pydantic_settings"),
    ("pytest-cov", "pytest_cov"),
    ("pytest-mock", "pytest_mock"),
    ("google-genai", "google.genai"),
    ("Python_Jose", "jose"),
    ("unknown-package", "unknown-package"),
])
def test_check_dependencies_maps_modules(monkeypatch, package, module_name):
    importer = Mock(return_value=SimpleNamespace(__version__="fallback"))
    get_version = Mock(return_value="2.3.4")
    monkeypatch.setattr(check_env.importlib, "import_module", importer)
    monkeypatch.setattr(check_env.metadata, "version", get_version)

    assert check_env.check_dependencies([package]) == [{
        "package": package,
        "importable": True,
        "version": "2.3.4",
        "module": module_name,
    }]
    importer.assert_called_once_with(module_name)
    get_version.assert_called_once_with(package)


@pytest.mark.parametrize("error", [
    ModuleNotFoundError("not installed"),
    ImportError("missing transitive dependency"),
    RuntimeError("broken module initialization"),
    OSError("missing shared library"),
])
def test_import_failure_does_not_stop_report(monkeypatch, error):
    importer = Mock(side_effect=[error, SimpleNamespace()])
    monkeypatch.setattr(check_env.importlib, "import_module", importer)
    monkeypatch.setattr(check_env.metadata, "version", Mock(return_value="2.3.4"))

    report = check_env.check_dependencies(["broken", "working"])

    assert report == [
        {"package": "broken", "importable": False, "version": "2.3.4", "module": "broken"},
        {"package": "working", "importable": True, "version": "2.3.4", "module": "working"},
    ]
    assert importer.call_count == 2


@pytest.mark.parametrize("module,expected_version", [
    (SimpleNamespace(__version__="2.3-local"), "2.3-local"),
    (SimpleNamespace(), None),
])
def test_version_without_distribution_metadata(monkeypatch, module, expected_version):
    monkeypatch.setattr(check_env.importlib, "import_module", Mock(return_value=module))
    monkeypatch.setattr(
        check_env.metadata, "version",
        Mock(side_effect=check_env.metadata.PackageNotFoundError),
    )

    report = check_env.check_dependencies(["local_module"])

    assert report[0]["importable"] is True
    assert report[0]["version"] == expected_version


def test_missing_dependency_without_version(monkeypatch):
    monkeypatch.setattr(
        check_env.importlib, "import_module", Mock(side_effect=ModuleNotFoundError),
    )
    monkeypatch.setattr(
        check_env.metadata, "version",
        Mock(side_effect=check_env.metadata.PackageNotFoundError),
    )

    assert check_env.check_dependencies(["missing"]) == [{
        "package": "missing", "importable": False, "version": None, "module": "missing",
    }]


@pytest.mark.parametrize("packages,failed,expected_exit", [
    (["working", "other"], False, 0),
    (["working", "broken"], True, 1),
    ([], False, 0),
])
def test_main_json_and_exit_code(monkeypatch, tmp_path, capsys, packages, failed, expected_exit):
    requirements = tmp_path / "custom.txt"
    requirements.write_text("\n".join(packages), encoding="utf-8")

    def import_module(name):
        print(f"importing {name}")
        if name == "broken":
            raise ImportError(name)
        return SimpleNamespace()

    monkeypatch.setattr(check_env.importlib, "import_module", import_module)
    monkeypatch.setattr(check_env.metadata, "version", Mock(return_value="2.3.4"))

    assert check_env.main(["--requirements", str(requirements)]) == expected_exit
    captured = capsys.readouterr()
    report = json.loads(captured.out)
    assert [item["package"] for item in report] == packages
    assert any(not item["importable"] for item in report) is failed
    assert "importing" not in captured.out
    if packages:
        assert "importing working" in captured.err


def test_default_requirements_independent_of_working_directory(monkeypatch, tmp_path, capsys):
    reader = Mock(return_value=[])
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(check_env, "read_requirements", reader)

    assert check_env.main([]) == 0
    reader.assert_called_once_with(SCRIPT_PATH.parents[2] / "requirements.txt")
    assert json.loads(capsys.readouterr().out) == []


@pytest.mark.parametrize("missing,expected_exit", [(False, 0), (True, 1)])
def test_cli_process_exit_code(tmp_path, missing, expected_exit):
    package = "_auto1_check_env_fixture"
    (tmp_path / f"{package}.py").write_text(
        'print("dependency import output")\n__version__ = "2.3-test"\n',
        encoding="utf-8",
    )
    requirements = tmp_path / "requirements.txt"
    packages = [package]
    if missing:
        packages.append("_auto1_check_env_missing_fixture")
    requirements.write_text("\n".join(packages), encoding="utf-8")

    result = subprocess.run(
        [sys.executable, str(SCRIPT_PATH), "--requirements", str(requirements)],
        cwd=tmp_path,
        env={**os.environ, "PYTHONPATH": str(tmp_path)},
        capture_output=True,
        text=True,
        timeout=30,
    )

    assert result.returncode == expected_exit, result.stdout + result.stderr
    report = json.loads(result.stdout)
    assert report[0] == {
        "package": package, "importable": True, "version": "2.3-test", "module": package,
    }
    if missing:
        assert report[1]["importable"] is False
        assert report[1]["version"] is None
    assert "dependency import output" in result.stderr
