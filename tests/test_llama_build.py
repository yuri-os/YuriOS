"""The packaged program's choice of llama.cpp build (SPEC §45.6, §2.4).

The probe runs a real child process against a stand-in `llama_cpp` package, so
every way a GPU build can fail to start is exercised with no GPU and no Vulkan.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from yurios.app.providers import gguf, gguf_fit, llama_build

CARD = gguf_fit.GPU("RTX Test", 16 << 30, 15 << 30)


def stand_in(tmp_path: Path, body: str) -> Path:
    """A folder holding a `llama_cpp` package whose __init__ is *body*."""
    folder = tmp_path / "llama-gpu"
    (folder / "llama_cpp").mkdir(parents=True)
    (folder / "llama_cpp" / "__init__.py").write_text(body)
    return folder


@pytest.fixture(autouse=True)
def fresh(monkeypatch):
    monkeypatch.delenv(llama_build.BUILD_ENV, raising=False)
    llama_build._reset_for_tests()
    yield
    llama_build._reset_for_tests()


def test_the_gpu_folder_is_named_by_the_build_record(tmp_path):
    folder = stand_in(tmp_path, "")
    program = tmp_path / "opt" / "yurios"
    program.mkdir(parents=True)
    info = {"llama_gpu": "../../llama-gpu"}
    assert llama_build.gpu_dir(info, program) == folder.resolve()
    assert llama_build.gpu_dir({}, program) is None                # a checkout
    assert llama_build.gpu_dir({"llama_gpu": "../../nowhere"}, program) is None


def test_a_build_that_loads_and_offloads_passes_the_probe(tmp_path):
    folder = stand_in(tmp_path, "def llama_supports_gpu_offload():\n    return True\n")
    assert llama_build.probe(folder) == ""


@pytest.mark.parametrize("body, said", [
    ("def llama_supports_gpu_offload():\n    return False\n", "found no GPU"),
    ("raise OSError('libvulkan.so.1: cannot open shared object file')\n",
     "no Vulkan loader"),
    ("import os\nos.abort()\n", "crashed"),
    ("raise RuntimeError('ggml_vulkan: bad driver')\n", "bad driver"),
])
def test_a_build_that_cannot_start_says_why(tmp_path, body, said):
    assert said in llama_build.probe(stand_in(tmp_path, body))


@pytest.mark.parametrize("loader, said", [
    (False, "no Vulkan loader (vulkan-1.dll"),
    (True, "Could not find module"),
])
def test_on_windows_a_build_with_no_vulkan_driver_says_so(tmp_path, monkeypatch, loader, said):
    """Windows names only the DLL it was opening, never vulkan-1.dll (SPEC §45.9)."""
    folder = stand_in(tmp_path, "raise RuntimeError(\"Failed to load shared library "
                                "'llama.dll': Could not find module 'llama.dll' "
                                "(or one of its dependencies).\")\n")
    monkeypatch.setattr(llama_build.sys, "platform", "win32")
    monkeypatch.setattr(llama_build, "vulkan_loader", lambda: loader)
    assert said in llama_build.probe(folder)


def test_a_probe_that_hangs_is_given_up_on(tmp_path):
    folder = stand_in(tmp_path, "import time\ntime.sleep(30)\n")
    assert "longer than" in llama_build.probe(folder, timeout=1)


def test_no_card_takes_the_cpu_build_without_trying_the_gpu_one(tmp_path):
    tried = []
    choice = llama_build.decide(tmp_path, card=None, tried=lambda f: tried.append(f) or "")
    assert choice.build == "cpu" and not tried and choice.failed == ""


def test_a_card_takes_the_gpu_build_only_once_it_starts(tmp_path):
    assert llama_build.decide(tmp_path, card=CARD, tried=lambda f: "").build == "gpu"
    choice = llama_build.decide(tmp_path, card=CARD, tried=lambda f: "it found no GPU")
    assert choice.build == "cpu" and "it found no GPU" in choice.failed


def test_a_checkout_keeps_whatever_is_installed():
    assert llama_build.decide(None, card=CARD).build == "installed"


def test_a_child_process_inherits_the_choice_without_asking(tmp_path):
    def never(folder):
        raise AssertionError("asked again")
    assert llama_build.decide(tmp_path, inherited="gpu", card=None, tried=never).build == "gpu"
    assert llama_build.decide(tmp_path, inherited="cpu", card=CARD, tried=never).build == "cpu"


def test_choosing_the_gpu_build_puts_it_first_and_tells_children(tmp_path, monkeypatch):
    folder = stand_in(tmp_path, "")
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: folder)
    monkeypatch.setattr(llama_build, "decide", lambda f, inherited=None: llama_build.Choice(
        "gpu", "Vulkan on the RTX Test"))
    monkeypatch.setattr(sys, "path", list(sys.path))
    monkeypatch.delitem(sys.modules, "llama_cpp", raising=False)
    assert llama_build.select().build == "gpu"
    assert sys.path[0] == str(folder)
    assert os.environ[llama_build.BUILD_ENV] == "gpu"
    assert llama_build.select() is llama_build.chosen()             # once per process
    assert sys.path.count(str(folder)) == 1


def test_a_gpu_choice_too_late_to_take_effect_says_so(tmp_path, monkeypatch):
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: tmp_path)
    monkeypatch.setattr(llama_build, "decide", lambda f, inherited=None: llama_build.Choice(
        "gpu", "Vulkan"))
    monkeypatch.setitem(sys.modules, "llama_cpp", object())
    monkeypatch.setattr(sys, "path", list(sys.path))
    choice = llama_build.select()
    assert choice.build == "cpu" and str(tmp_path) not in sys.path


def test_a_checkout_changes_nothing(monkeypatch):
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: None)
    before = list(sys.path)
    assert llama_build.select().build == "installed"
    assert sys.path == before and llama_build.BUILD_ENV not in os.environ


def test_the_readout_names_why_the_gpu_build_sat_out():
    options = gguf._Options(context_length=8192, gpu_layers=0, threads=4, flash_attn=False)
    found = gguf.place(options, asked="auto", offload=False, card=CARD,
                       no_gpu_build="the GPU build didn't start (it found no GPU through Vulkan)")
    assert found.warn and "found no GPU through Vulkan" in found.detail
    assert "RTX Test sits unused" in found.detail
