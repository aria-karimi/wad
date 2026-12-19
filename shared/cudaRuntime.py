"""Automatic discovery of optional NVIDIA CUDA runtime libraries."""

import os
import sys
import subprocess
from pathlib import Path
from importlib.metadata import distribution, PackageNotFoundError

_dllHandles = []

def getCudaLibraryPaths() -> list[str]:
    packages = (
        "nvidia-cublas-cu12",
        "nvidia-cudnn-cu12",
        "nvidia-cuda-runtime-cu12",
        "nvidia-cuda-nvrtc-cu12",
        "nvidia-nvjitlink-cu12",
    )
    paths = []
    for package in packages:
        try:
            dist = distribution(package)
        except PackageNotFoundError:
            continue
        for file in dist.files or []:
            name = file.name.lower()
            if sys.platform == "win32":
                isLibrary = name.endswith(".dll")
            elif sys.platform == "linux":
                isLibrary = name.endswith(".so") or ".so." in name
            else:
                continue
            if isLibrary:
                path = str(Path(dist.locate_file(file)).parent.resolve())
                if path not in paths:
                    paths.append(path)
    return paths

def getCudaEnvironment() -> dict[str, str]:
    env = os.environ.copy()
    paths = getCudaLibraryPaths()
    if not paths:
        return env
    variable = (
        "PATH" if sys.platform == "win32"
        else "LD_LIBRARY_PATH"
    )
    existing = env.get(variable, "").split(os.pathsep)
    env[variable] = os.pathsep.join(
        dict.fromkeys(paths + [p for p in existing if p])
    )
    return env

def prepareCudaRuntime() -> None:
    """Prepare CUDA libraries before importing inference backends."""
    if sys.platform == "win32":
        os.environ.update(getCudaEnvironment())
        for path in getCudaLibraryPaths():
            _dllHandles.append(os.add_dll_directory(path))
    elif sys.platform == "linux":
        env = getCudaEnvironment()
        if env.get("LD_LIBRARY_PATH") != os.environ.get("LD_LIBRARY_PATH"):
            os.execve(
                sys.executable,
                [sys.executable, *sys.orig_argv[1:]],
                env,
            )

if __name__ == "__main__":
    sys.exit(subprocess.call(
        [sys.executable, *sys.argv[1:]],
        env=getCudaEnvironment(),
    ))