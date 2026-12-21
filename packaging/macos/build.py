"""Build the macOS app, its disk image and its update archive (SPEC §45.10).

Run on a Mac with Apple Silicon and Xcode's command line tools by
`packaging/macos/build.sh`, which fetches uv and a CPython 3.12 and runs this
with it, from a `git archive` of the commit being built — committed files only,
never `.env`, `data/` or anyone's Vault. Only the standard library is used
here; the build's own interpreter is a throwaway.

What it makes, in `dist/`:

    YuriOS-<version>-macos-arm64.dmg          the download: drag YuriOS to Applications
    YuriOS-<version>-macos-arm64.tar.gz       the same app, for `yurios update`
    YuriOS-<version>-macos-arm64.licenses.md  THIRD_PARTY_LICENSES.md, for the release
    *.sha256, CHANGELOG.md

The program is one app, `YuriOS.app`:

    Contents/MacOS/YuriOS     the entry point (launcher.c): the bundle's
                              interpreter, isolated, running `yurios`
    Contents/Resources/
      python/     a relocatable CPython 3.12 (python-build-standalone, via uv)
                  with every dependency installed into it — no venv, no
                  PyInstaller. llama.cpp is its Metal build: every Apple
                  Silicon Mac has Metal, so there is one build and no probe.
      program/    the program (PROGRAM_DIR): the committed tree, the built web
                  frontends and world engine, `_build.json`
      git/        git, built here from its pinned source, for her Vault
      node/       Node, for her World (SPEC §40.13)
      YuriOS.icns her app icon

The helpers it shares with the Windows build (downloads by hash, the shared
pins read from the AppImage's Dockerfile, the build-only pruning) are that
build's own, loaded from `packaging/windows/build.py`.

    python packaging/macos/build.py --commit <sha> --built <date>
"""
from __future__ import annotations

import argparse
import importlib.util
import json
import os
import platform
import plistlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
from pathlib import Path

HERE = Path(__file__).resolve().parent
SRC = HERE.parent.parent


def _windows_build():
    spec = importlib.util.spec_from_file_location("yurios_windows_build",
                                                  HERE.parent / "windows" / "build.py")
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


shared = _windows_build()
log, run, fetch, sha256 = shared.log, shared.run, shared.fetch, shared.sha256
dockerfile_args, constraint, write_sha256 = (shared.dockerfile_args, shared.constraint,
                                             shared.write_sha256)

TARGET = "macos-arm64"
ARCH_NAME = "macos-arm64"
APP_NAME = "YuriOS.app"
#: The bundle's identifier: what macOS files her permissions (the microphone)
#: and her login item under. Never changed once shipped.
BUNDLE_ID = "io.github.yuri-os.yurios"

# Node for her World (SPEC §40.13); npm in the same archive builds the frontends.
NODE_VERSION = shared.NODE_VERSION
NODE_URL = f"https://nodejs.org/dist/v{NODE_VERSION}/node-v{NODE_VERSION}-darwin-arm64.tar.gz"
NODE_SHA256 = "3c50870c74752340f1413be9b5005f1b1d71dbbe8e1a890a9425568614a75b5b"
# git for her Vault, from source: macOS's own /usr/bin/git is a stub that asks
# to install Xcode's tools. Built relocatable (RUNTIME_PREFIX), with nothing
# that needs a library macOS lacks; like the AppImage's, it has no remote helpers.
GIT_VERSION = "2.56.1"
GIT_URL = f"https://mirrors.edge.kernel.org/pub/software/scm/git/git-{GIT_VERSION}.tar.xz"
GIT_SHA256 = "f0b0bf89264b9bd2e1c640363e7529643989da76281600473c50745cd34a607f"
GIT_MAKE = ["prefix=/", "RUNTIME_PREFIX=YesPlease", "NO_RUST=YesPlease",
            "NO_GETTEXT=YesPlease", "NO_TCLTK=YesPlease", "NO_PERL=YesPlease",
            "NO_PYTHON=YesPlease", "NO_EXPAT=YesPlease", "NO_INSTALL_HARDLINKS=YesPlease",
            "INSTALL_SYMLINKS=YesPlease", "NO_DARWIN_PORTS=YesPlease", "NO_FINK=YesPlease",
            "NO_OPENSSL=YesPlease", "APPLE_COMMON_CRYPTO=YesPlease"]

#: llama.cpp: the pinned llama-cpp-python's macOS Metal wheel, from the same
#: author's index as the AppImage's builds, by version and reviewed hash. A pin
#: moves only with this, as with install.sh's and the Windows build's. 0.3.38
#: reviewed 21 Dec 2026: llama_cpp/lib holds libggml-metal beside the CPU
#: backend, and reports GPU offload on an M4.
LLAMA_METAL_WHEELS = "https://abetlen.github.io/llama-cpp-python/whl/metal"
LLAMA_METAL_MAC_SHA256 = {
    "0.3.38": "268bc30ee8eac4f8256b2702654436d968807529225d8c64f55e63a96208e62b",
}

#: What a package carries beside the program and puts first on PATH
#: (`firstrun.environment`, SPEC §45.9), relative to the program folder.
BUILD_PATH = ["../git/bin", "../node/bin"]
BUILD_ENV = {"GIT_CONFIG_NOSYSTEM": "1"}

#: What only a compiler reads, in the interpreter: its C API, the static
#: library it was linked from and pkg-config's files; torch's C++ headers.
BUILD_ONLY_DIRS = ("include", "lib/pkgconfig", "lib/python3.12/config-3.12-darwin",
                   "lib/python3.12/site-packages/torch/include")

#: The share of the icon canvas left around Yuri's tile: Apple's grid puts an
#: 824-point tile on a 1024-point canvas, so her icon sits in the Dock the
#: size of the icons beside it.
ICON_INSET = 100 / 1024


# ---- the interpreter --------------------------------------------------------

def stage_python(resources: Path) -> Path:
    """This build interpreter's own CPython (uv's python-build-standalone),
    copied as the program's, symbolic links kept. Answers its python3."""
    base = Path(sys.base_prefix)
    log(f"python {sys.version.split()[0]} from {base}")
    shutil.copytree(base, resources / "python", symlinks=True, ignore=shutil.ignore_patterns(
        "__pycache__", "EXTERNALLY-MANAGED"))
    python = resources / "python" / "bin" / "python3"
    if not python.exists():
        raise SystemExit(f"no bin/python3 in {base}")
    return python


def site_packages(python: Path) -> Path:
    tag = f"python{sys.version_info.major}.{sys.version_info.minor}"
    return python.parent.parent / "lib" / tag / "site-packages"


def install_dependencies(uv: str, python: Path, cache: Path) -> None:
    """The AppImage's set, in its order: torch (macOS has only the one build,
    with no CUDA in it), llama.cpp's Metal wheel by hash, everything else held
    to constraints.txt, the spaCy model by hash. The window is pywebview over
    macOS's own WebKit (no Qt)."""
    args = dockerfile_args()
    torch_pins = cache / "torch-macos.txt"
    torch_pins.write_text(f"torch=={args['TORCH_VERSION']}\n"
                          f"torchaudio=={args['TORCHAUDIO_VERSION']}\n", encoding="ascii")
    pip = [uv, "pip", "install", "--python", python]
    run([*pip, "-r", torch_pins])
    version = constraint("llama-cpp-python")
    sha = LLAMA_METAL_MAC_SHA256.get(version)
    if not sha:
        raise SystemExit(f"no reviewed macOS Metal wheel hash for llama-cpp-python {version}: "
                         "add it to LLAMA_METAL_MAC_SHA256")
    llama_pins = cache / "llama-metal.txt"
    llama_pins.write_text(f"llama-cpp-python=={version} --hash=sha256:{sha}\n", encoding="ascii")
    run([*pip, "--no-deps", "--only-binary", "llama-cpp-python", "--index-url",
         LLAMA_METAL_WHEELS, "--require-hashes", "-r", llama_pins])
    run([*pip, "-c", SRC / "constraints.txt", "-c", torch_pins, "-r", SRC / "pyproject.toml",
         "--extra", "voice", "--extra", "llm"])
    run([*pip, "-c", SRC / "constraints.txt", "-c", torch_pins, "pywebview"])
    spacy = fetch(cache, args["SPACY_MODEL_URL"], args["SPACY_MODEL_SHA256"])
    run([*pip, "--no-deps", spacy])
    check = ("import importlib.metadata as m, torch, llama_cpp; "
             f"assert torch.__version__ == '{args['TORCH_VERSION']}', torch.__version__; "
             "gpu = sorted(d.metadata['Name'] for d in m.distributions() "
             "if d.metadata['Name'].startswith(('nvidia-', 'cuda-', 'triton'))); "
             "assert not gpu, gpu; "
             "assert llama_cpp.llama_supports_gpu_offload(), 'llama.cpp has no Metal'")
    run([python, "-c", check], cwd=tempfile.gettempdir())


def prune_build_only(python_dir: Path) -> tuple[int, int]:
    """The Windows build's pruning (SPEC §45.9), with this interpreter's
    folders; then the llama.cpp wheel's second copy of its libraries, headers
    and CMake files, which it puts at the top of site-packages for C programs.
    `llama_cpp` loads only its own `llama_cpp/lib`."""
    gone, size = shared.prune_build_only(python_dir, BUILD_ONLY_DIRS)
    site = next((python_dir / "lib").glob("python3.*/site-packages"))
    for record in site.glob("llama_cpp_python-*.dist-info/RECORD"):
        for line in record.read_text(encoding="utf-8").splitlines():
            name = line.split(",", 1)[0]
            if name.split("/", 1)[0] in ("bin", "include", "lib"):
                path = site / name
                if path.is_file() or path.is_symlink():
                    size += path.lstat().st_size
                    gone += 1
                    path.unlink()
    for top in ("bin", "include", "lib"):
        for folder in sorted((site / top).glob("**/"), key=lambda p: -len(p.parts)):
            if folder.is_dir() and not any(folder.iterdir()):
                folder.rmdir()
    return gone, size


# ---- git and Node -------------------------------------------------------------

def build_git(cache: Path, work: Path, resources: Path, minos: str) -> Path:
    """git from its pinned source, installed relocatable under Resources/git,
    for the oldest macOS the rest of the app runs on (*minos*): left to itself,
    clang targets the macOS it runs on."""
    source = fetch(cache, GIT_URL, GIT_SHA256)
    tree = work / "git-src"
    shutil.rmtree(tree, ignore_errors=True)
    tree.mkdir(parents=True)
    run(["tar", "-xf", source, "-C", tree])
    top = tree / f"git-{GIT_VERSION}"
    jobs = str(os.cpu_count() or 4)
    env = {**os.environ, "MACOSX_DEPLOYMENT_TARGET": minos}
    run(["make", "-j", jobs, *GIT_MAKE, "all"], cwd=top, env=env, stdout=subprocess.DEVNULL)
    target = resources / "git"
    run(["make", *GIT_MAKE, f"DESTDIR={target}", "install"], cwd=top, env=env,
        stdout=subprocess.DEVNULL)
    # The sample hooks a new repository would copy in, and git's own Perl and
    # shell helpers for workflows she never runs.
    shutil.rmtree(target / "share" / "git-core" / "templates" / "hooks", ignore_errors=True)
    for name in ("git-cvsserver", "git-shell", "scalar"):
        (target / "bin" / name).unlink(missing_ok=True)
        (target / "libexec" / "git-core" / name).unlink(missing_ok=True)
    shutil.copyfile(top / "COPYING", target / "COPYING")
    return target


def stage_node(cache: Path, work: Path, resources: Path) -> Path:
    """Node's whole distribution in the work folder (npm builds the frontends
    from it), and only `bin/node` and its license in the app. Answers the
    distribution's folder."""
    archive = fetch(cache, NODE_URL, NODE_SHA256)
    full = work / "node-dist"
    full.mkdir()
    run(["tar", "-xzf", archive, "-C", full])
    home = full / f"node-v{NODE_VERSION}-darwin-arm64"
    (resources / "node" / "bin").mkdir(parents=True)
    shutil.copy2(home / "bin" / "node", resources / "node" / "bin" / "node")
    shutil.copyfile(home / "LICENSE", resources / "node" / "LICENSE")
    return home


# ---- the program -----------------------------------------------------------

def build_frontends(program: Path, node_home: Path, notices: Path) -> None:
    """The world engine and the web frontends, as the AppImage's frontend stage
    builds them; then the licenses of the JavaScript they carry."""
    env = {**os.environ, "PATH": f"{node_home / 'bin'}:{os.environ.get('PATH', '')}"}
    npm = node_home / "bin" / "npm"
    engine, web = program / "engine", program / "web"
    run([npm, "ci"], cwd=engine, env=env)
    run([npm, "run", "build"], cwd=engine, env=env)
    run([npm, "prune", "--omit=dev"], cwd=engine, env=env)
    run([npm, "ci"], cwd=web, env=env)
    run([npm, "run", "build"], cwd=web, env=env)
    notices.mkdir(parents=True, exist_ok=True)
    script = SRC / "scripts" / "npm_licenses.mjs"
    for name, folder in (("engine", engine), ("web", web)):
        out = run([node_home / "bin" / "node", script, folder, name], env=env,
                  capture_output=True, text=True).stdout
        (notices / f"npm-{name}.json").write_text(out, encoding="utf-8")
    shutil.rmtree(web / "node_modules")          # the built bundle is web/dist


def write_build_file(program: Path, version: str, commit: str, built: str) -> dict:
    build = {"version": version, "commit": commit, "built": built, "target": TARGET,
             "path": BUILD_PATH, "env": BUILD_ENV}
    (program / "yurios" / "_build.json").write_text(json.dumps(build, indent=2) + "\n",
                                                    encoding="utf-8")
    return build


def write_pth(python: Path) -> None:
    """The program folder on the interpreter's path, relative to site-packages
    (python/lib/python3.12/site-packages → Resources/program), as in the AppImage."""
    (site_packages(python) / "yurios.pth").write_text("../../../../program\n", encoding="ascii")


def write_licenses(python: Path, program: Path, notices: Path, node: Path,
                   git: Path) -> None:
    """THIRD_PARTY_LICENSES.md beside the program (scripts/notices.py, §45.6)."""
    python_license = python.parent.parent / "lib" / "python3.12" / "LICENSE.txt"
    components = [
        f"CPython|{sys.version.split()[0]}|PSF-2.0|https://www.python.org/downloads/source/|"
        f"{python_license if python_license.is_file() else ''}",
        "Libraries built into CPython (python-build-standalone): OpenSSL, SQLite, libffi, "
        "zlib, bzip2, xz, mpdecimal, expat, ncurses, readline (libedit), Tcl/Tk||Apache-2.0, "
        "blessing (public domain), MIT, Zlib, bzip2-1.0.6, 0BSD, BSD-3-Clause, X11, TCL|"
        "https://gregoryszorc.com/docs/python-build-standalone/main/running.html#licensing|",
        f"Git|{GIT_VERSION}|GPL-2.0-only (and the licenses of what it includes)|"
        f"https://mirrors.edge.kernel.org/pub/software/scm/git/git-{GIT_VERSION}.tar.xz|"
        f"{git / 'COPYING'}",
        f"Node.js|{NODE_VERSION}|MIT (and the licenses of what it bundles, in its text)|"
        f"https://nodejs.org/en/download|{node / 'LICENSE'}",
    ]
    args = [python, SRC / "scripts" / "notices.py", "--site", site_packages(python),
            "--npm", notices / "npm-engine.json", "--npm", notices / "npm-web.json",
            "--notices", program / "THIRD_PARTY_NOTICES.md", "--title", "YuriOS for macOS",
            "--out", program / "THIRD_PARTY_LICENSES.md"]
    for spec in components:
        args += ["--component", spec]
    run(args, cwd=program)


def write_icns(python: Path, work: Path, target: Path) -> None:
    """Yuri's app icon (`launcher.app_icon`) at every size macOS asks for, in
    Apple's grid, as an .icns."""
    iconset = work / "YuriOS.iconset"
    iconset.mkdir()
    code = ("import sys; from pathlib import Path; from PIL import Image; "
            "from yurios.launcher import app_icon; "
            f"big = app_icon(1024, inset={ICON_INSET!r}); folder = Path(sys.argv[1]); "
            "[big.resize((px, px), Image.Resampling.LANCZOS).save(folder / name) "
            "for name, px in [(f'icon_{s}x{s}{t}.png', s * k) "
            "for s in (16, 32, 128, 256, 512) for t, k in (('', 1), ('@2x', 2))]]")
    run([python, "-c", code, iconset], cwd=tempfile.gettempdir())
    run(["iconutil", "-c", "icns", iconset, "-o", target])


def minimum_macos(folder: Path) -> str:
    """The newest `minos` any Mach-O file in *folder* was built for: the app
    can't promise to run on an older macOS than its oldest-supported library."""
    newest = (11, 0)
    files = [p for p in folder.rglob("*") if p.is_file() and not p.is_symlink()
             and (p.suffix in (".so", ".dylib") or os.access(p, os.X_OK))]
    for start in range(0, len(files), 200):
        out = subprocess.run(["otool", "-l", *map(str, files[start:start + 200])],
                             capture_output=True, text=True).stdout
        for found in re.findall(r"\bminos (\d+)\.(\d+)", out):
            newest = max(newest, (int(found[0]), int(found[1])))
    return f"{newest[0]}.{newest[1]}"


def build_launcher(app: Path, minos: str) -> None:
    macos = app / "Contents" / "MacOS"
    macos.mkdir(parents=True)
    run(["clang", "-O2", "-Wall", "-Werror", "-arch", "arm64", f"-mmacosx-version-min={minos}",
         HERE / "launcher.c", "-o", macos / "YuriOS"])


def write_info_plist(app: Path, version: str, minos: str) -> None:
    """Info.plist. `LSUIElement`: the app itself is a launcher that opens the
    house in the browser and exits, so it takes no place in the Dock. The
    microphone line is what macOS shows when she first asks to hear you."""
    info = {
        "CFBundleDevelopmentRegion": "en",
        "CFBundleDisplayName": "YuriOS",
        "CFBundleExecutable": "YuriOS",
        "CFBundleIconFile": "YuriOS",
        "CFBundleIdentifier": BUNDLE_ID,
        "CFBundleInfoDictionaryVersion": "6.0",
        "CFBundleName": "YuriOS",
        "CFBundlePackageType": "APPL",
        "CFBundleShortVersionString": version,
        "CFBundleVersion": version,
        "LSApplicationCategoryType": "public.app-category.entertainment",
        "LSArchitecturePriority": ["arm64"],
        "LSMinimumSystemVersion": minos,
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSMicrophoneUsageDescription": "Yuri listens when you talk to her.",
    }
    with open(app / "Contents" / "Info.plist", "wb") as handle:
        plistlib.dump(info, handle)
    (app / "Contents" / "PkgInfo").write_text("APPL????", encoding="ascii")


def compile_bytecode(python: Path, resources: Path) -> None:
    """Every module compiled ahead, checked by hash of nothing: the bundle is
    sealed and read-only to the program (the launcher sets
    PYTHONDONTWRITEBYTECODE), and an update's unpacked files carry new times."""
    run([python, "-W", "ignore", "-m", "compileall", "-q", "-j", "0", "--invalidation-mode",
         "unchecked-hash", python.parent.parent / "lib", resources / "program"],
        stdout=subprocess.DEVNULL)


def sign(app: Path) -> None:
    """An ad-hoc signature over the whole bundle. Apple Silicon runs no code
    without one, and a quarantined app whose seal doesn't match is "damaged"
    with no way to open it, where a sealed unsigned one can be let through in
    Privacy & Security. There is no Apple certificate (SPEC §45.10)."""
    run(["codesign", "--force", "--sign", "-", "--identifier", BUNDLE_ID, app])
    run(["codesign", "--verify", "--strict", "--verbose=1", app])


def smoke(app: Path) -> None:
    """The program runs from anywhere, with what it carries and nothing else."""
    entry = app / "Contents" / "MacOS" / "YuriOS"
    resources = app / "Contents" / "Resources"
    python = resources / "python" / "bin" / "python3"
    scratch = Path(tempfile.mkdtemp(prefix="yurios-smoke-"))
    env = {k: v for k, v in os.environ.items() if k not in ("PYTHONPATH", "PYTHONHOME")}
    env.update(YURIOS_ROOT=str(scratch / "house"), HF_HUB_OFFLINE="1",
               PATH="/usr/bin:/bin:/usr/sbin:/sbin")
    py_env = {**env, "PYTHONSAFEPATH": "1", "PYTHONNOUSERSITE": "1",
              "PYTHONDONTWRITEBYTECODE": "1"}
    try:
        run([entry, "--version"], cwd=scratch, env=env)
        run([resources / "git" / "bin" / "git", "--version"])
        run([resources / "node" / "bin" / "node", "--version"])
        run([python, "-c", "import torch, llama_cpp, kokoro, faster_whisper, "
             "sentence_transformers, webview, yurios.world.main; print('imports ok')"],
            cwd=scratch, env=py_env)
        run([python, "-c", "import llama_cpp; from yurios.app.providers import llama_build; "
             "print('chose', llama_build.select()); "
             "assert llama_cpp.llama_supports_gpu_offload(); print('Metal offload')"],
            cwd=scratch, env=py_env)
        run([python, "-c", "import sys; assert sys.flags.safe_path and sys.flags.no_user_site "
             "and sys.dont_write_bytecode, sys.flags; print('isolated')"], cwd=scratch,
            env=py_env)
        # git and Node come from the build file's PATH, not the machine's.
        run([python, "-c", "import shutil; from yurios import firstrun, paths; "
             "firstrun.environment(paths.install_root()); "
             "git, node = shutil.which('git'), shutil.which('node'); print(git, node); "
             "assert git and '/Contents/Resources/git/' in git, git; "
             "assert node and '/Contents/Resources/node/' in node, node"],
            cwd=scratch, env=py_env)
        run([python, "-c", "import spacy; assert spacy.util.is_package('en_core_web_sm'); "
             "from yurios.desktop.voice.backends.tts_kokoro import ensure_espeak; "
             "ensure_espeak(); from misaki import en, espeak; "
             "g2p = en.G2P(trf=False, british=False, "
             "fallback=espeak.EspeakFallback(british=False)); "
             "print('phonemes', g2p('hello there')[0])"], cwd=scratch, env=py_env)
    finally:
        shutil.rmtree(scratch, ignore_errors=True)


# ---- the release files -----------------------------------------------------

def write_dmg(app: Path, work: Path, target: Path, version: str) -> None:
    """The download: the app beside a link to Applications. LZMA: half the size
    of LZFSE's image for this app (0.68 GB against 1.24), opened as quickly."""
    stage = work / "dmg"
    stage.mkdir()
    run(["ditto", app, stage / APP_NAME])
    (stage / "Applications").symlink_to("/Applications")
    target.unlink(missing_ok=True)
    # Made uncompressed, then converted: `create` compresses on one core, and
    # `convert` on all of them (7 minutes against 45 seconds on an M4).
    plain = work / "plain.dmg"
    run(["hdiutil", "create", "-quiet", "-volname", f"YuriOS {version}", "-srcfolder", stage,
         "-fs", "APFS", "-format", "UDRO", "-ov", plain])
    run(["hdiutil", "convert", "-quiet", plain, "-format", "ULMO", "-o", target])
    plain.unlink()
    run(["hdiutil", "verify", "-quiet", target])


def write_archive(app: Path, target: Path) -> None:
    """The program for `yurios update`: `YuriOS.app/…`, gzipped. Python's tar
    writes no AppleDouble `._` files and no extended attributes."""
    part = target.with_name(target.name + ".part")

    def clean(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = ""
        return info

    with tarfile.open(part, "w:gz", compresslevel=6, format=tarfile.PAX_FORMAT) as archive:
        archive.add(app, arcname=APP_NAME, filter=clean)
    os.replace(part, target)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--commit", default="unknown")
    parser.add_argument("--built", default="unknown")
    parser.add_argument("--work", type=Path, default=SRC / "build" / "macos")
    parser.add_argument("--out", type=Path, default=SRC / "dist")
    parser.add_argument("--cache", type=Path,
                        default=Path.home() / "Library" / "Caches" / "yurios-build")
    parser.add_argument("--no-dmg", action="store_true",
                        help="stop after the app and its smoke test")
    args = parser.parse_args(argv)
    if sys.platform != "darwin" or platform.machine() != "arm64":
        raise SystemExit("The macOS build runs on an Apple Silicon Mac "
                         "(packaging/macos/build.sh).")
    uv = os.environ.get("UV") or shutil.which("uv")
    if not uv:
        raise SystemExit("uv is needed (build.sh fetches it and sets UV)")

    version = tomllib.loads((SRC / "pyproject.toml").read_text(encoding="utf-8"))[
        "project"]["version"]
    work, out, cache = args.work.resolve(), args.out.resolve(), args.cache.resolve()
    app = work / APP_NAME
    resources = app / "Contents" / "Resources"
    shutil.rmtree(work, ignore_errors=True)
    resources.mkdir(parents=True)
    out.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)

    python = stage_python(resources)
    log("dependencies")
    install_dependencies(uv, python, cache)
    gone, size = prune_build_only(python.parent.parent)
    log(f"left out {gone} build-only files ({size // 2**20} MB)")

    log("node and git")
    node_home = stage_node(cache, work, resources)
    minos = minimum_macos(resources)
    git = build_git(cache, work, resources, minos)

    program = shared.stage_program(resources)
    notices = work / "notices"
    log("frontends")
    build_frontends(program, node_home, notices)
    build = write_build_file(program, version, args.commit, args.built)
    log(json.dumps(build))
    write_pth(python)
    log("licenses")
    write_licenses(python, program, notices, resources / "node", git)
    log("icon")
    write_icns(python, work, resources / "YuriOS.icns")
    log("bytecode")
    compile_bytecode(python, resources)
    if minimum_macos(resources) != minos:
        raise SystemExit(f"something built here needs macOS {minimum_macos(resources)}, "
                         f"newer than the {minos} the rest of the app runs on")
    log(f"the app (macOS {minos} or later)")
    build_launcher(app, minos)
    write_info_plist(app, version, minos)
    sign(app)
    log("smoke test")
    smoke(app)
    if args.no_dmg:
        return 0

    stem = f"YuriOS-{version}-{ARCH_NAME}"
    log("disk image")
    write_dmg(app, work, out / f"{stem}.dmg", version)
    log("update archive")
    write_archive(app, out / f"{stem}.tar.gz")
    for made in (out / f"{stem}.dmg", out / f"{stem}.tar.gz"):
        write_sha256(made)
    shutil.copyfile(program / "THIRD_PARTY_LICENSES.md", out / f"{stem}.licenses.md")
    shutil.copyfile(program / "CHANGELOG.md", out / "CHANGELOG.md")
    for made in sorted(out.glob(f"{stem}*")):
        print(f"   {made.name}  {made.stat().st_size:,} bytes")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
