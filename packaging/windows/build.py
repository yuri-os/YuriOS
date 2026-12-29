"""Build the Windows program and its installer (SPEC §45.9).

Run on Windows by `packaging/windows/build.ps1`, which fetches uv and a
CPython 3.12 and runs this with it, from a `git archive` of the commit being
built — committed files only, never `.env`, `data/` or anyone's Vault. Only the
standard library is used here; the build's own interpreter is a throwaway.

What it makes, in `dist/`:

    YuriOS-<version>-windows-x64-setup.exe   the installer (Inno Setup), per user
    YuriOS-<version>-windows-x64.zip         the same program, for `yurios update`
    YuriOS-<version>-windows-x64.licenses.md THIRD_PARTY_LICENSES.md, for the release
    *.sha256, CHANGELOG.md

The program is one folder, `app-<version>`, installed beside the ones before it
under `%LOCALAPPDATA%\\Programs\\YuriOS`:

    python\\    a relocatable CPython 3.12 (python-build-standalone, via uv) with
               every dependency installed into it — no venv, no PyInstaller.
               `python312._pth` makes it ignore PYTHONPATH, PYTHONHOME, the user's
               site-packages and the working directory, whoever starts it.
               The Microsoft C++ runtime torch needs sits beside python.exe,
               taken from Microsoft's own redistributable and signature-checked,
               so nothing is installed system-wide and no administrator is asked.
    program\\   the program (PROGRAM_DIR): the committed tree, the built web
               frontends and world engine, `_build.json`
    llama-vulkan\\  llama.cpp's GPU (Vulkan) build, beside the CPU one in python\\;
               each start chooses (`llama_build`, `_build.json`'s `llama_gpu`)
    git\\       MinGit, for her Vault's history
    node\\      node.exe, for her World (SPEC §40.13)

The pins that the AppImage shares (torch, the spaCy model, the llama.cpp index)
are read from `packaging/appimage/Dockerfile`, so each lives in one place.

    python packaging\\windows\\build.py --commit <sha> --built <date>
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent
TARGET = "windows-x86_64"
ARCH_NAME = "windows-x64"

# Git for Windows' portable MinGit: git without a shell, for her Vault.
MINGIT_VERSION = "2.56.1.2"
MINGIT_URL = ("https://github.com/git-for-windows/git/releases/download/v2.56.1.windows.2/"
              "MinGit-2.56.1.2-64-bit.zip")
MINGIT_SHA256 = "e9a9cad9be796c049d2bf709aadb728d85615011675b8e0c67548bda66f30d28"
# Node for her World (SPEC §40.13); npm in the same archive builds the frontends.
NODE_VERSION = "22.24.0"
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-win-x64.zip"
NODE_SHA256 = "4263b6f719b291ceec663d4416100e745429f3981e76eb97d362409e635e3366"
# Microsoft's C++ redistributable, 14.44.35211.0. Only the runtime DLLs are
# taken from it (see `vc_runtime`); its URL names its own SHA-256.
VC_REDIST_VERSION = "14.44.35211.0"
VC_REDIST_URL = ("https://download.visualstudio.microsoft.com/download/pr/"
                 "ced55bd0-7b56-4221-832d-ba87f2f40e8c/"
                 "CC0FF0EB1DC3F5188AE6300FAEF32BF5BEEBA4BDD6E8E445A9184072096B713B/"
                 "VC_redist.x64.exe")
VC_REDIST_SHA256 = "cc0ff0eb1dc3f5188ae6300faef32bf5beeba4bdd6e8e445a9184072096b713b"
# The installer compiler.
INNO_VERSION = "7.1.1"
INNO_URL = ("https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/"
            "innosetup-7.1.1-x64.exe")
INNO_SHA256 = "8a5a6711c3766a6e5fb74f280ba0e3551e719ce94538d901fdbd1f8f9920b3f0"

#: llama.cpp's GPU build: the pinned llama-cpp-python's Windows Vulkan wheel,
#: from the same author's index as the AppImage's (its Dockerfile's
#: LLAMA_VULKAN_WHEELS), by version. install.sh carries the manylinux wheel's
#: hash, this the win_amd64 one's: a pin moves only with both. 0.3.38 reviewed
#: 21 Dec 2026: llama_cpp\lib holds the CPU build's DLLs plus ggml-vulkan.dll,
#: which needs only vulkan-1.dll, the loader every GPU driver installs.
LLAMA_VULKAN_WIN_SHA256 = {
    "0.3.38": "8ff57108f7d4f5fe52b5c258a845a351db497f220f8257eee75c6191f408a065",
}
#: Its folder beside python\ and program\, and `llama_gpu` in the build file
#: (relative to the program folder, as `llama_build.gpu_dir` reads it).
LLAMA_GPU_DIR = "llama-vulkan"
LLAMA_GPU = f"../{LLAMA_GPU_DIR}"

#: What a package carries beside the program and puts first on PATH, and the
#: variables it needs (`firstrun.environment`, SPEC §45.9). PYTHONUTF8 because a
#: Windows Python otherwise writes logs and pipes in the ANSI code page, which
#: can't spell half the house's own output; the `._pth` file ignores most
#: PYTHON* variables, but not this one.
BUILD_PATH = ["../git/cmd", "../node"]
BUILD_ENV = {"GIT_CONFIG_NOSYSTEM": "1", "PYTHONUTF8": "1",
             # Windows makes no symbolic links without Developer Mode; the hub
             # copies instead, and says so on every start unless told not to.
             "HF_HUB_DISABLE_SYMLINKS_WARNING": "1"}

#: Left out of the program folder: the test suite, the packagers, the website,
#: container files and anything a build leaves in the tree.
PROGRAM_SKIP = {"tests", "packaging", "website", ".gitattributes", ".dockerignore",
                "Dockerfile", "compose.yaml", "dist", "build", ".github"}


def log(message: str) -> None:
    print(f"==> {message}", flush=True)


def run(argv: list[str | Path], **kwargs) -> subprocess.CompletedProcess:
    print("   $", " ".join(str(a) for a in argv), flush=True)
    return subprocess.run([str(a) for a in argv], check=True, **kwargs)


def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for block in iter(lambda: handle.read(1 << 20), b""):
            digest.update(block)
    return digest.hexdigest()


def fetch(cache: Path, url: str, expected: str) -> Path:
    """`url` in the cache, checked against its SHA-256 (downloaded once)."""
    target = cache / url.rsplit("/", 1)[-1]
    if target.is_file() and sha256(target) == expected:
        return target
    cache.mkdir(parents=True, exist_ok=True)
    part = target.with_name(target.name + ".part")
    log(f"downloading {url}")
    request = urllib.request.Request(url, headers={"User-Agent": "yurios-build"})
    with urllib.request.urlopen(request, timeout=120) as response, open(part, "wb") as out:
        shutil.copyfileobj(response, out, 1 << 20)
    actual = sha256(part)
    if actual != expected:
        part.unlink()
        raise SystemExit(f"{url}: SHA-256 {actual}, expected {expected}")
    os.replace(part, target)
    return target


def dockerfile_args() -> dict[str, str]:
    """The AppImage Dockerfile's `ARG NAME=value` lines (the shared pins)."""
    text = (SRC / "packaging" / "appimage" / "Dockerfile").read_text(encoding="utf-8")
    return dict(re.findall(r"^ARG ([A-Z0-9_]+)=(\S+)$", text, re.MULTILINE))


def constraint(name: str) -> str:
    text = (SRC / "constraints.txt").read_text(encoding="utf-8")
    found = re.search(rf"^{re.escape(name)}==([^\s;]+)", text, re.MULTILINE)
    if not found:
        raise SystemExit(f"{name} is not pinned in constraints.txt")
    return found.group(1)


def signed_by_microsoft(paths: list[Path]) -> None:
    """Every file carries a valid Authenticode signature by Microsoft."""
    script = ("$bad = @(); foreach ($p in $args) { $s = Get-AuthenticodeSignature -LiteralPath $p; "
              "if ($s.Status -ne 'Valid' -or $s.SignerCertificate.Subject -notmatch "
              "'O=Microsoft Corporation') { $bad += \"$p $($s.Status)\" } }\n"
              "if ($bad) { $bad; exit 1 }\n")
    with tempfile.TemporaryDirectory() as folder:
        checker = Path(folder) / "signed.ps1"
        checker.write_text(script, encoding="utf-8")
        run(["powershell", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
             "-File", checker, *paths])


# ---- the interpreter --------------------------------------------------------

def stage_python(app: Path) -> Path:
    """This build interpreter's own CPython (uv's python-build-standalone),
    copied as the program's. Returns its python.exe."""
    base = Path(sys.base_prefix)
    log(f"python {sys.version.split()[0]} from {base}")
    shutil.copytree(base, app / "python", ignore=shutil.ignore_patterns(
        "__pycache__", "EXTERNALLY-MANAGED", "Scripts"))
    python = app / "python" / "python.exe"
    if not python.is_file():
        raise SystemExit(f"no python.exe in {base}")
    return python


def vc_runtime(cache: Path, python_dir: Path, work: Path) -> list[str]:
    """Microsoft's C++ runtime DLLs, beside python.exe (an app-local deployment).

    torch and llama.cpp link msvcp140.dll, which a fresh Windows 11 doesn't
    have. The redistributable would install it machine-wide and ask for an
    administrator; the DLLs beside the interpreter need neither. They are taken
    out of the redistributable itself — a WiX bundle whose payload is a cabinet
    of cabinets — and each must carry Microsoft's signature."""
    redist = fetch(cache, VC_REDIST_URL, VC_REDIST_SHA256)
    signed_by_microsoft([redist])
    data = redist.read_bytes()
    out = work / "vcredist"
    shutil.rmtree(out, ignore_errors=True)
    out.mkdir(parents=True)
    # The bundle's attached container is a cabinet appended to the exe.
    containers = []
    start = 0
    while (start := data.find(b"MSCF\0\0\0\0", start)) >= 0:
        size = struct.unpack_from("<I", data, start + 8)[0]
        if 0 < size <= len(data) - start:
            path = out / f"container{len(containers)}.cab"
            path.write_bytes(data[start:start + size])
            containers.append(path)
        start += 4
    found: list[Path] = []
    for index, container in enumerate(containers):
        inner = out / f"c{index}"
        inner.mkdir()
        run(["expand.exe", "-F:*", container, inner], stdout=subprocess.DEVNULL)
        for payload in inner.iterdir():
            with open(payload, "rb") as handle:
                if handle.read(4) != b"MSCF":
                    continue
            files = out / f"{payload.name}-files"
            files.mkdir()
            run(["expand.exe", "-F:*", payload, files], stdout=subprocess.DEVNULL)
            if (files / "msvcp140.dll_amd64").is_file():
                found = sorted(files.glob("*.dll_amd64"))
                break
        if found:
            break
    if not found:
        raise SystemExit("the redistributable holds no amd64 runtime cabinet")
    placed = []
    for dll in found:
        target = python_dir / dll.name.removesuffix("_amd64")
        shutil.copyfile(dll, target)
        placed.append(target)
    signed_by_microsoft(placed)
    return [p.name for p in placed]


#: What compiling against Python, torch or NumPy needs and running them never
#: does. The interpreter's own C API and import libraries, torch's 9,500 C++
#: headers, and every stray header and link library: about 10,000 files that
#: Windows Defender would scan on every install and update, for nothing.
BUILD_ONLY_DIRS = ("include", "libs", "Lib/site-packages/torch/include")
BUILD_ONLY_SUFFIXES = {".h", ".hh", ".hpp", ".cuh", ".lib", ".a"}


#: In the GPU build's folder, beside the `llama_cpp` package: the wheel's copy
#: of the same DLLs for C programs (`bin`), its headers and its link libraries.
#: `llama_cpp` loads only its own `llama_cpp\lib`.
GPU_UNUSED_DIRS = ("bin", "include", "lib")


def prune_build_only(python_dir: Path,
                     dirs: tuple[str, ...] = BUILD_ONLY_DIRS) -> tuple[int, int]:
    """Delete what only a compiler would read (SPEC §45.9), and *dirs* whole.
    Answers how many files went and their size."""
    gone = size = 0

    def drop(path: Path) -> None:
        nonlocal gone, size
        size += path.stat().st_size
        gone += 1
        path.unlink()

    for name in dirs:
        folder = python_dir / name
        if folder.is_dir():
            for path in folder.rglob("*"):
                if path.is_file():
                    drop(path)
            shutil.rmtree(folder)
    for path in list(python_dir.rglob("*")):
        if path.suffix.lower() in BUILD_ONLY_SUFFIXES and path.is_file():
            drop(path)
    return gone, size


def install_dependencies(uv: str, python: Path, cache: Path) -> None:
    """The AppImage's set, in its order: CPU torch, llama.cpp's prebuilt CPU
    wheel, everything else held to constraints.txt, the spaCy model by hash.
    The window is pywebview over Windows' own WebView2 (no Qt), and the tray is
    pystray (a pyproject dependency on Windows)."""
    args = dockerfile_args()
    torch_pins = cache / "torch-cpu.txt"
    torch_pins.write_text(f"torch=={args['TORCH_VERSION']}+cpu\n"
                          f"torchaudio=={args['TORCHAUDIO_VERSION']}+cpu\n", encoding="ascii")
    pip = [uv, "pip", "install", "--python", python]
    run([*pip, "-r", torch_pins, "--index-url", "https://download.pytorch.org/whl/cpu"])
    run([*pip, "--no-deps", "--only-binary", "llama-cpp-python", "--index-url",
         args["LLAMA_CPU_WHEELS"], f"llama-cpp-python=={constraint('llama-cpp-python')}"])
    run([*pip, "-c", SRC / "constraints.txt", "-c", torch_pins, "-r", SRC / "pyproject.toml",
         "--extra", "voice", "--extra", "llm"])
    run([*pip, "-c", SRC / "constraints.txt", "-c", torch_pins, "pywebview"])
    spacy = fetch(cache, args["SPACY_MODEL_URL"], args["SPACY_MODEL_SHA256"])
    run([*pip, "--no-deps", spacy])
    check = ("import importlib.metadata as m, torch; "
             f"assert torch.__version__ == '{args['TORCH_VERSION']}+cpu', torch.__version__; "
             "gpu = sorted(d.metadata['Name'] for d in m.distributions() "
             "if d.metadata['Name'].startswith(('nvidia-', 'cuda-', 'triton'))); "
             "assert not gpu, gpu")
    run([python, "-c", check])


def install_gpu_llama(uv: str, python: Path, app: Path, cache: Path) -> Path:
    """llama.cpp's Vulkan build in a folder of its own, as in the AppImage
    (SPEC §45.6): the same version as the CPU wheel, by its reviewed hash. It
    can't replace the CPU build, which it would take down with it on a machine
    with no Vulkan driver: it doesn't import there. Answers the folder."""
    version = constraint("llama-cpp-python")
    sha = LLAMA_VULKAN_WIN_SHA256.get(version)
    if not sha:
        raise SystemExit(f"no reviewed Windows Vulkan wheel hash for llama-cpp-python "
                         f"{version}: add it to LLAMA_VULKAN_WIN_SHA256")
    folder = app / LLAMA_GPU_DIR
    pins = cache / "llama-vulkan.txt"
    pins.write_text(f"llama-cpp-python=={version} --hash=sha256:{sha}\n", encoding="ascii")
    run([uv, "pip", "install", "--python", python, "--target", folder, "--no-deps",
         "--only-binary", "llama-cpp-python", "--index-url",
         dockerfile_args()["LLAMA_VULKAN_WHEELS"], "--require-hashes", "-r", pins])
    if not (folder / "llama_cpp" / "lib" / "ggml-vulkan.dll").is_file():
        raise SystemExit(f"the Vulkan wheel left no llama_cpp\\lib\\ggml-vulkan.dll in {folder}")
    return folder


def portable_cpu(python_dir: Path, gpu: Path) -> None:
    """Give the CPU build the GPU wheel's `ggml-cpu.dll`: the same version of the
    same code, compiled for any processor with AVX2.

    The CPU wheel's own is compiled for the machine that built it, AVX-512 and
    all. Most home processors have none, and llama.cpp's first call there is an
    illegal instruction (0.3.38, reviewed 29 Dec 2026 by disassembly: 8,538 uses
    of a 512-bit register against none). `smoke` checks the result by asking."""
    name = Path("llama_cpp", "lib", "ggml-cpu.dll")
    shutil.copyfile(gpu / name, python_dir / "Lib" / "site-packages" / name)


# ---- the program -----------------------------------------------------------

def stage_program(app: Path) -> Path:
    program = app / "program"
    log(f"program -> {program}")

    def skip(folder: str, names: list[str]) -> set[str]:
        top = Path(folder).resolve() == SRC
        return {n for n in names if n in ("__pycache__", "node_modules")
                or (top and n in PROGRAM_SKIP)}
    shutil.copytree(SRC, program, ignore=skip)
    return program


def build_frontends(program: Path, node_home: Path, notices: Path) -> None:
    """The world engine and the web frontends, as the AppImage's frontend stage
    builds them; then the licenses of the JavaScript they carry."""
    env = {**os.environ, "PATH": f"{node_home};{os.environ.get('PATH', '')}"}
    npm = node_home / "npm.cmd"
    engine, web = program / "engine", program / "web"
    run([npm, "ci"], cwd=engine, env=env)
    run([npm, "run", "build"], cwd=engine, env=env)
    run([npm, "prune", "--omit=dev"], cwd=engine, env=env)
    run([npm, "ci"], cwd=web, env=env)
    run([npm, "run", "build"], cwd=web, env=env)
    notices.mkdir(parents=True, exist_ok=True)
    script = SRC / "scripts" / "npm_licenses.mjs"
    for name, folder in (("engine", engine), ("web", web)):
        out = run([node_home / "node.exe", script, folder, name], env=env,
                  capture_output=True, text=True).stdout
        (notices / f"npm-{name}.json").write_text(out, encoding="utf-8")
    shutil.rmtree(web / "node_modules")          # the built bundle is web/dist


#: The one folder npm may leave links in: `winsetup.link_program` makes them
#: nowhere else (SPEC §45.9).
ENGINE_LINKS = "engine/node_modules/"


def _is_link(path: Path) -> bool:
    isjunction = getattr(os.path, "isjunction", None)          # Python 3.12+
    return os.path.islink(path) or bool(isjunction and isjunction(path))


def links_in(folder: Path) -> list[Path]:
    """Every link under *folder*, none of them followed."""
    found: list[Path] = []
    waiting = [folder]
    while waiting:
        for path in sorted(waiting.pop().iterdir()):
            if _is_link(path):
                found.append(path)
            elif path.is_dir():
                waiting.append(path)
    return sorted(found)


def take_links(program: Path) -> dict[str, str]:
    """Remove the links npm made in the program folder and answer what they were,
    `{link: folder}`, both relative to it: the build file's `links`, which
    `winsetup.link_program` makes again on the person's computer (SPEC §45.9).
    Setup and the update archive follow a junction and pack a copy of what it
    points at, and Node runs no TypeScript from a real folder in `node_modules`."""
    root = program.resolve()
    links: dict[str, str] = {}
    for link in links_in(root):
        target = Path(os.path.realpath(link))
        if not target.is_dir() or not target.is_relative_to(root):
            raise SystemExit(f"{link} points at {target}, which the program doesn't carry")
        name = link.relative_to(root).as_posix()
        if not name.startswith(ENGINE_LINKS):
            raise SystemExit(f"{link} is a link outside {ENGINE_LINKS}, which no house makes again")
        links[name] = target.relative_to(root).as_posix()
        if os.path.islink(link):
            link.unlink()
        else:
            os.rmdir(link)                    # a junction: the link, not its folder
    return links


def write_build_file(program: Path, version: str, commit: str, built: str,
                     links: dict[str, str]) -> dict:
    build = {"version": version, "commit": commit, "built": built, "target": TARGET,
             "path": BUILD_PATH, "env": BUILD_ENV, "llama_gpu": LLAMA_GPU, "links": links}
    (program / "yurios" / "_build.json").write_text(json.dumps(build, indent=2) + "\n",
                                                    encoding="utf-8")
    return build


def write_pth(python_dir: Path) -> None:
    """`python3XY._pth`: the interpreter's whole search path, and isolation
    from the environment, the user's site-packages and the working directory."""
    tag = f"{sys.version_info.major}{sys.version_info.minor}"
    (python_dir / f"python{tag}._pth").write_text(
        "# The program's interpreter: nothing outside this folder is imported.\n"
        "Lib\nDLLs\nLib\\site-packages\n..\\program\nimport site\n", encoding="ascii")


def write_licenses(python: Path, program: Path, notices: Path, vc_dlls: list[str],
                   node_home: Path, git_dir: Path) -> None:
    """THIRD_PARTY_LICENSES.md beside the program (scripts/notices.py, §45.6)."""
    python_license = python.parent / "LICENSE.txt"
    git_license = next(iter(sorted(git_dir.rglob("COPYING"))), None)
    components = [
        f"CPython|{sys.version.split()[0]}|PSF-2.0|https://www.python.org/downloads/source/|"
        f"{python_license if python_license.is_file() else ''}",
        "Libraries built into CPython (python-build-standalone): OpenSSL, SQLite, libffi, "
        "zlib, bzip2, xz, mpdecimal, expat, Tcl/Tk||Apache-2.0, blessing (public domain), "
        "MIT, Zlib, bzip2-1.0.6, 0BSD, BSD-3-Clause, TCL|"
        "https://gregoryszorc.com/docs/python-build-standalone/main/running.html#licensing|",
        f"Microsoft Visual C++ Runtime ({', '.join(vc_dlls)})|{VC_REDIST_VERSION}|"
        "Microsoft Visual C++ Redistributable license (distributed app-locally, unmodified)|"
        "https://learn.microsoft.com/cpp/windows/redistributing-visual-cpp-files|",
        f"Git for Windows (MinGit)|{MINGIT_VERSION}|GPL-2.0-only (and the licenses of what "
        f"it bundles)|https://github.com/git-for-windows/git/releases/tag/v2.56.1.windows.2|"
        f"{git_license or ''}",
        f"Node.js|{NODE_VERSION}|MIT (and the licenses of what it bundles, in its text)|"
        f"https://nodejs.org/en/download|{node_home / 'LICENSE'}",
        f"Inno Setup (the installer and uninstaller)|{INNO_VERSION}|Inno Setup License|"
        "https://jrsoftware.org/files/is/license.txt|",
    ]
    site = python.parent / "Lib" / "site-packages"
    args = [python, SRC / "scripts" / "notices.py", "--site", site,
            "--site", python.parent.parent / LLAMA_GPU_DIR,
            "--npm", notices / "npm-engine.json", "--npm", notices / "npm-web.json",
            "--notices", program / "THIRD_PARTY_NOTICES.md", "--title", "YuriOS for Windows",
            "--out", program / "THIRD_PARTY_LICENSES.md"]
    for spec in components:
        args += ["--component", spec]
    run(args, cwd=program)


def write_icon(python: Path, path: Path) -> None:
    """Yuri's app icon (`launcher.app_icon`) as a Windows .ico, every size."""
    code = ("import sys; from yurios.launcher import app_icon; "
            "app_icon(256).save(sys.argv[1], sizes=[(16, 16), (24, 24), (32, 32), "
            "(48, 48), (64, 64), (128, 128), (256, 256)])")
    run([python, "-c", code, path], cwd=tempfile.gettempdir())


#: The installer's two pictures, at 100% and 200% (Inno Setup picks by the
#: screen's scale): the tall one beside the first and last pages, the small one
#: in the corner of the rest.
WIZARD_SIDE = ((164, 314), (328, 628))
WIZARD_SMALL = ((55, 55), (110, 110))


def write_wizard_images(python: Path, folder: Path) -> tuple[str, str]:
    """Her portrait for the installer's side panel and her app icon for its
    corner, in place of Inno Setup's stock box and disc. Answers the two
    comma-separated lists ISCC takes."""
    code = """
import io, sys
from pathlib import Path
from PIL import Image
from yurios.characters.defaults import default_portrait_bytes
from yurios.launcher import app_icon
folder = Path(sys.argv[1])
portrait = Image.open(io.BytesIO(default_portrait_bytes())).convert("RGB")
for w, h in ((164, 314), (328, 628)):
    scale = max(w / portrait.width, h / portrait.height)
    sized = portrait.resize((round(portrait.width * scale), round(portrait.height * scale)),
                            Image.Resampling.LANCZOS)
    left, top = (sized.width - w) // 2, (sized.height - h) // 2
    sized.crop((left, top, left + w, top + h)).save(folder / f"side-{w}.png")
for w, _ in ((55, 55), (110, 110)):
    app_icon(256).resize((w, w), Image.Resampling.LANCZOS).save(folder / f"small-{w}.png")
"""
    folder.mkdir(parents=True, exist_ok=True)
    run([python, "-c", code, folder], cwd=tempfile.gettempdir())
    side = ",".join(str(folder / f"side-{w}.png") for w, _ in WIZARD_SIDE)
    small = ",".join(str(folder / f"small-{w}.png") for w, _ in WIZARD_SMALL)
    return side, small


def compile_bytecode(python: Path, app: Path) -> None:
    """Every module compiled ahead, checked by hash of nothing: the install is
    read-only to the program, and a zip extracted by the updater sets new
    times, which would make timestamp-checked files stale on the first start."""
    run([python, "-W", "ignore", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode",
         "unchecked-hash", app / "python" / "Lib", app / LLAMA_GPU_DIR, app / "program"],
        stdout=subprocess.DEVNULL)


def smoke(python: Path, app: Path) -> None:
    """The program runs from anywhere, with what it carries and nothing else."""
    scratch = Path(tempfile.mkdtemp(prefix="yurios-smoke-"))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update(BUILD_ENV, YURIOS_ROOT=str(scratch / "house"), HF_HUB_OFFLINE="1")
    try:
        run([python, "-m", "yurios", "--version"], cwd=scratch, env=env)
        run([app / "git" / "cmd" / "git.exe", "--version"])
        run([app / "node" / "node.exe", "--version"])
        run([python, "-c", "import torch, llama_cpp, kokoro, faster_whisper, "
             "sentence_transformers, webview, pystray, yurios.world.main; print('imports ok')"],
            cwd=scratch, env=env)
        # Which llama.cpp a start takes, and that it loads: the build machine
        # usually has no GPU, so this is the CPU one and the GPU build's probe
        # says why (no NVIDIA card, or no Vulkan loader); on a card, the GPU one.
        run([python, "-c", "from yurios.app.providers import llama_build as b; "
             "folder = b.gpu_dir(); assert folder, 'no GPU build named by _build.json'; "
             "print('gpu build', folder, '-', b.probe(folder) or 'starts here'); "
             "print('chose', b.select()); import llama_cpp; print('loaded', llama_cpp.__file__)"],
            cwd=scratch, env=env)
        # Importing llama.cpp runs none of it. The instructions it was compiled
        # for are its own answer, so a build machine that has AVX-512 finds out too.
        run([python, "-c", "import llama_cpp as l; l.llama_supports_gpu_offload(); "
             "said = l.llama_print_system_info().decode(); print('cpu build', said); "
             "assert 'AVX2 = 1' in said and 'AVX512' not in said, "
             "'compiled for processors most people do not have'"], cwd=scratch, env=env)
        run([python, "-c", "import sys; assert sys.flags.isolated and sys.flags.safe_path, "
             "sys.flags; print('isolated')"], cwd=scratch, env=env)
        run([python, "-c", "import spacy; assert spacy.util.is_package('en_core_web_sm'); "
             "from yurios.desktop.voice.backends.tts_kokoro import ensure_espeak; "
             "ensure_espeak(); from misaki import en, espeak; "
             "g2p = en.G2P(trf=False, british=False, "
             "fallback=espeak.EspeakFallback(british=False)); "
             "print('phonemes', g2p('hello there')[0])"], cwd=scratch, env=env)
        run([python, HERE / "smoke_world.py"], cwd=scratch, env=env)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ---- the release files -----------------------------------------------------

def inno(cache: Path) -> Path:
    """ISCC.exe, installed for this user into the cache (no administrator)."""
    home = cache / f"innosetup-{INNO_VERSION}"
    compiler = home / "ISCC.exe"
    if not compiler.is_file():
        setup = fetch(cache, INNO_URL, INNO_SHA256)
        run([setup, "/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART", "/CURRENTUSER",
             "/NOICONS", f"/DIR={home}", f"/LOG={cache / 'innosetup-install.log'}"])
    if not compiler.is_file():
        raise SystemExit(f"Inno Setup didn't install to {home}")
    return compiler


def write_zip(app: Path, target: Path) -> None:
    """The program for `yurios update`: `app-<version>/…`, deflated."""
    part = target.with_name(target.name + ".part")
    with zipfile.ZipFile(part, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as archive:
        for path in sorted(app.rglob("*")):
            if path.is_file():
                archive.write(path, Path(app.name, path.relative_to(app)).as_posix())
    os.replace(part, target)


def write_sha256(path: Path) -> None:
    # "\n" on Windows too: `shasum -c` reads a carriage return as part of the name.
    path.with_name(path.name + ".sha256").write_text(f"{sha256(path)}  {path.name}\n",
                                                     encoding="ascii", newline="\n")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--commit", default="unknown")
    parser.add_argument("--built", default="unknown")
    parser.add_argument("--work", type=Path, default=SRC / "build" / "windows")
    parser.add_argument("--out", type=Path, default=SRC / "dist")
    parser.add_argument("--cache", type=Path,
                        default=Path(os.environ.get("LOCALAPPDATA", tempfile.gettempdir()))
                        / "yurios-build" / "cache")
    parser.add_argument("--no-installer", action="store_true",
                        help="stop after the program folder and its smoke test")
    args = parser.parse_args(argv)
    if sys.platform != "win32":
        raise SystemExit("The Windows build runs on Windows (packaging/windows/build.ps1).")
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed (build.ps1 fetches it and sets UV)")

    version = tomllib.loads((SRC / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"]["version"]
    work, out, cache = args.work.resolve(), args.out.resolve(), args.cache.resolve()
    app = work / f"app-{version}"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    out.mkdir(parents=True, exist_ok=True)

    python = stage_python(app)
    log("the C++ runtime")
    vc_dlls = vc_runtime(cache, python.parent, work)
    log("dependencies")
    install_dependencies(uv, python, cache)
    log("the GPU llama.cpp")
    gpu = install_gpu_llama(uv, python, app, cache)
    portable_cpu(python.parent, gpu)
    gone, size = prune_build_only(python.parent)
    gpu_gone, gpu_size = prune_build_only(gpu, GPU_UNUSED_DIRS)
    log(f"left out {gone + gpu_gone} build-only files ({(size + gpu_size) // 2**20} MB)")

    log("node and git")
    node_zip = fetch(cache, NODE_URL, NODE_SHA256)
    node_full = work / "node-dist"
    with zipfile.ZipFile(node_zip) as archive:
        archive.extractall(node_full)
    node_home = node_full / f"node-v{NODE_VERSION}-win-x64"
    (app / "node").mkdir()
    for name in ("node.exe", "LICENSE"):
        shutil.copyfile(node_home / name, app / "node" / name)
    with zipfile.ZipFile(fetch(cache, MINGIT_URL, MINGIT_SHA256)) as archive:
        archive.extractall(app / "git")

    program = stage_program(app)
    notices = work / "notices"
    log("frontends")
    build_frontends(program, node_home, notices)
    links = take_links(program)
    if not links:
        raise SystemExit("npm linked none of the engine's packages, so no World would start")
    build = write_build_file(program, version, args.commit, args.built, links)
    log(json.dumps({**build, "links": len(links)}))
    write_pth(python.parent)
    log("licenses")
    write_licenses(python, program, notices, vc_dlls, node_home, app / "git")
    icon = work / "YuriOS.ico"
    write_icon(python, icon)
    side, small = write_wizard_images(python, work / "wizard")
    log("bytecode")
    compile_bytecode(python, app)
    log("smoke test")
    smoke(python, app)
    # The smoke test's house made the links again, as an installed one does.
    take_links(program)
    if left := links_in(app):
        raise SystemExit(f"links a package can't hold: {', '.join(map(str, left))}")
    if args.no_installer:
        return 0

    stem = f"YuriOS-{version}-{ARCH_NAME}"
    log("installer")
    run([inno(cache), "/Q", f"/DVersion={version}", f"/DAppDir={app}", f"/DIcon={icon}",
         f"/DWizardSide={side}", f"/DWizardSmall={small}",
         f"/DOutDir={out}", f"/DOutName={stem}-setup", HERE / "yurios.iss"])
    log("update archive")
    write_zip(app, out / f"{stem}.zip")
    for made in (out / f"{stem}-setup.exe", out / f"{stem}.zip"):
        write_sha256(made)
    shutil.copyfile(program / "THIRD_PARTY_LICENSES.md", out / f"{stem}.licenses.md")
    shutil.copyfile(program / "CHANGELOG.md", out / "CHANGELOG.md")
    for made in sorted(out.glob(f"{stem}*")):
        print(f"   {made.name}  {made.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
