#!/usr/bin/env python3
"""检查 requirements.txt 中的依赖是否可导入，并输出 JSON 报告。"""

import argparse
import importlib
import json
import re
import sys
from contextlib import redirect_stdout
from importlib import metadata
from pathlib import Path


DEFAULT_REQUIREMENTS = Path(__file__).resolve().parents[2] / "requirements.txt"
PACKAGE_MODULES = {
    "google-genai": "google.genai",
    "pydantic-settings": "pydantic_settings",
    "pytest-cov": "pytest_cov",
    "pytest-mock": "pytest_mock",
    "python-jose": "jose",
    "python-multipart": "multipart",
    "yt-dlp": "yt_dlp",
}


def read_requirements(path):
    packages = []
    for line in Path(path).read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        package = re.split(r"[\[<>=!~;\s@]", line, maxsplit=1)[0]
        packages.append(package)
    return packages


def check_dependencies(packages):
    report = []
    for package in packages:
        normalized = re.sub(r"[-_.]+", "-", package).lower()
        module_name = PACKAGE_MODULES.get(normalized, package)
        module = None
        try:
            # 第三方模块的导入输出不能污染 stdout 中的 JSON。
            with redirect_stdout(sys.stderr):
                module = importlib.import_module(module_name)
        except Exception:
            importable = False
        else:
            importable = True

        try:
            version = metadata.version(package)
        except metadata.PackageNotFoundError:
            version = getattr(module, "__version__", None)

        report.append({
            "package": package,
            "importable": importable,
            "version": str(version) if version is not None else None,
            "module": module_name,
        })
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--requirements",
        type=Path,
        default=DEFAULT_REQUIREMENTS,
        help="依赖文件路径（默认为仓库根目录的 requirements.txt）",
    )
    args = parser.parse_args(argv)
    report = check_dependencies(read_requirements(args.requirements))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if all(item["importable"] for item in report) else 1


if __name__ == "__main__":
    sys.exit(main())
