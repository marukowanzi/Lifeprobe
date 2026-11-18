#!/usr/bin/env python3
"""检查抠图依赖；仅显式 --install 时在指定技能目录外创建或更新 venv。"""
import argparse
import json
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile
import unittest

DEPENDENCIES = ["rembg[cpu]>=2.0.60,<3", "numpy", "pillow", "requests"]
PROBE = r'''
import importlib.metadata as metadata
import importlib.util
import json
import sys
packages = {"rembg": "rembg", "numpy": "numpy", "pillow": "PIL",
            "requests": "requests", "onnxruntime": "onnxruntime"}
result = {"python": sys.executable, "python_version": list(sys.version_info[:3]), "dependencies": {}}
for package, module in packages.items():
    try:
        version = metadata.version(package)
    except metadata.PackageNotFoundError:
        version = None
    result["dependencies"][package] = {"version": version, "available": importlib.util.find_spec(module) is not None}
print(json.dumps(result))
'''
SMOKE_TEST = r'''
import json
import rembg
import numpy
from PIL import Image
import requests
import onnxruntime
providers = onnxruntime.get_available_providers()
if "CPUExecutionProvider" not in providers:
    raise RuntimeError("ONNX Runtime 缺少 CPUExecutionProvider")
print(json.dumps({"imports_ok": True, "providers": providers, "model_initialized": False}))
'''


def check_python(version):
    if not (3, 11) <= tuple(version[:2]) < (3, 14):
        raise ValueError("必须使用现有 Python 3.11–3.13；本脚本不会下载或修改系统 Python")


def env_path(value):
    if not isinstance(value, str) or not Path(value).is_absolute():
        raise ValueError("--env 必须明确指定绝对路径")
    path = Path(value).resolve()
    skills = Path(__file__).resolve().parents[2]
    if path == skills or path.is_relative_to(skills) or skills.is_relative_to(path):
        raise ValueError("venv 必须位于用户技能目录以外，且不能覆盖技能目录的祖先目录")
    return path


def python_in_env(path):
    return path / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def inspect_dependencies(python):
    process = subprocess.run([str(python), "-c", PROBE], check=True, capture_output=True, text=True)
    result = json.loads(process.stdout)
    check_python(result["python_version"])
    return result


def installation_command(path, system_site_packages=False):
    command = [sys.executable, str(Path(__file__).resolve()), "--env", str(path), "--install"]
    if system_site_packages:
        command.append("--system-site-packages")
    return shlex.join(command)


def install(path, system_site_packages=False):
    if not path.parent.is_dir():
        raise ValueError("创建 venv 前，--env 的父目录必须已存在")
    if path.exists() and (not path.is_dir() or (not (path / "pyvenv.cfg").is_file() and any(path.iterdir()))):
        raise ValueError("目标不是 venv 或空目录；拒绝覆盖已有文件")
    if not (path / "pyvenv.cfg").is_file():
        command = [sys.executable, "-m", "venv"]
        if system_site_packages:
            command.append("--system-site-packages")
        command.append(str(path))
        print(f"创建隔离环境：{path}；使用现有 Python，不下载 Python runtime。", flush=True)
        subprocess.run(command, check=True)
    python = python_in_env(path)
    inspect_dependencies(python)
    print("安装官方 rembg[cpu] 及必要依赖；只操作指定 venv，不修改系统 Python。", flush=True)
    subprocess.run([str(python), "-m", "pip", "install", *DEPENDENCIES], check=True)
    report = inspect_dependencies(python)
    process = subprocess.run([str(python), "-c", SMOKE_TEST], check=True, capture_output=True, text=True)
    report["smoke_test"] = json.loads(process.stdout)
    script = Path(__file__).resolve().with_name("prepare_images.py")
    subprocess.run([str(python), str(script), "--self-test"], check=True)
    report.update({"self_test": "passed", "model_initialized": False,
                   "model_notice": "普通 RGB 首次抠图时 rembg 会自动下载官方 ONNX 模型；下载失败会明确报错，不假成功。"})
    if not path.is_dir():
        raise ValueError("保存测试报告前，venv 目录必须已存在")
    report_path = path / "setup_report.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print(f"环境与离线测试通过；报告：{report_path}")
    print(f"真实模型尚未初始化；预处理命令：{shlex.join([str(python), str(script), '--manifest', '/absolute/manifest.json', '--out', '/absolute/output'])}")
    return report


def self_test():
    class Tests(unittest.TestCase):
        def test_python_range(self):
            for version in ((3, 11, 0), (3, 12, 0), (3, 13, 0)):
                check_python(version)
            for version in ((3, 10, 0), (3, 14, 0), (2, 7, 0)):
                with self.assertRaises(ValueError):
                    check_python(version)

        def test_absolute_and_external_environment(self):
            with self.assertRaises(ValueError):
                env_path("relative-env")
            with self.assertRaises(ValueError):
                env_path(str(Path(__file__).resolve().parents[1] / "venv"))
            with tempfile.TemporaryDirectory(prefix="insect-setup-test-") as temporary:
                target = env_path(str(Path(temporary) / "env"))
                self.assertFalse(target.exists())
                command = installation_command(target)
                self.assertIn("--install", command)
                self.assertNotIn("--system-site-packages", command)
                self.assertIn("--system-site-packages", installation_command(target, True))

        def test_dependency_probe_without_installation(self):
            report = inspect_dependencies(sys.executable)
            self.assertIn("rembg", report["dependencies"])
            self.assertIn("onnxruntime", report["dependencies"])

    print("自测不安装依赖、不初始化模型、不修改系统 Python。")
    return unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Tests)).wasSuccessful()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env", help="技能目录外的绝对 venv 路径")
    parser.add_argument("--install", action="store_true", help="明确执行 venv 创建与依赖安装")
    parser.add_argument("--system-site-packages", action="store_true", help="可选复用已有 numpy/onnxruntime，默认隔离")
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args()
    try:
        check_python(sys.version_info)
        if args.self_test:
            return 0 if self_test() else 1
        if not args.env:
            parser.error("必须指定 --env absolute/path；未指定 --install 时只检查状态")
        path = env_path(args.env)
        if args.install:
            install(path, args.system_site_packages)
        else:
            candidate = python_in_env(path)
            python = candidate if (path / "pyvenv.cfg").is_file() and candidate.is_file() else sys.executable
            report = inspect_dependencies(python)
            report.update({"requested_env": str(path), "env_exists": (path / "pyvenv.cfg").is_file(),
                           "installed": False, "model_initialized": False})
            print(json.dumps(report, ensure_ascii=False, indent=2))
            print("仅检查状态，未创建环境、未安装依赖、未初始化或下载模型。")
            print(f"安装命令：{installation_command(path, args.system_site_packages)}")
        return 0
    except (ValueError, OSError, subprocess.CalledProcessError, json.JSONDecodeError) as exc:
        details = getattr(exc, "stderr", None)
        print(f"环境准备失败：{exc}" + (f"\n{details}" if details else ""), file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
