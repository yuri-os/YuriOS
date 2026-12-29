"""The packaged program's choice of llama.cpp build (SPEC §45.6, §2.4).

The probe runs a real child process against a stand-in `llama_cpp` package, so
every way a GPU build can fail to start is exercised with no GPU and no Vulkan.
"""

from __future__ import annotations

import os
import signal
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from yurios.app.providers import gguf, gguf_fit, llama_build
from yurios.models import yuricore_choices

CARD = gguf_fit.GPU("RTX Test", 16 << 30, 15 << 30)
#: Before conftest puts a stand-in there for every test.
REAL_OFFLOAD = gguf._gpu_offload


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


def test_a_probe_windows_ended_is_called_a_crash(tmp_path, monkeypatch):
    """Its exit codes are positive there (SPEC §45.9)."""
    monkeypatch.setattr(llama_build.subprocess, "run", lambda *a, **k: SimpleNamespace(
        returncode=0xC0000409, stdout="", stderr=""))
    assert "crashed (0xc0000409)" in llama_build.probe(tmp_path)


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


def test_trouble_with_the_card_is_known_before_a_model_is_chosen(tmp_path, monkeypatch):
    """For the setup page: tried once, deciding nothing for this process and
    telling its children nothing (SPEC §45.6)."""
    folder = stand_in(tmp_path, "")
    tries = []
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: folder)
    monkeypatch.setattr(llama_build, "decide",
                        lambda f, card: tries.append(f) or llama_build.Choice("cpu", "x", failed="old driver"))
    assert llama_build.trouble(None) == "" and tries == []
    assert llama_build.trouble(CARD) == llama_build.trouble(CARD) == "old driver"
    assert tries == [folder]
    assert llama_build.chosen() is None and llama_build.BUILD_ENV not in os.environ


def test_a_choice_handed_over_without_its_reason_is_not_taken_as_no_trouble(tmp_path, monkeypatch):
    """"cpu" from the process that started this one, and the pages promised a
    card she wasn't using (SPEC §45.6)."""
    folder = stand_in(tmp_path, "def llama_supports_gpu_offload():\n    return False\n")
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: folder)
    monkeypatch.setenv(llama_build.BUILD_ENV, "cpu")
    assert llama_build.select().build == "cpu"
    why = llama_build.trouble(CARD)
    assert "found no GPU" in why
    picks = {c["quant"]: c["recommended"] for c in yuricore_choices(CARD, apple=False, trouble=why)}
    assert picks == {"Q8_0": False, "Q4_K_M": True}


@pytest.mark.parametrize("env", [None, "cpu"])
def test_a_card_seen_only_after_the_cpu_was_chosen_waits_for_a_restart(tmp_path, monkeypatch, env):
    """The driver didn't answer at start and did later: the pages promised Q8_0 on
    a card this process can't move to (SPEC §45.6)."""
    folder = stand_in(tmp_path, "def llama_supports_gpu_offload():\n    return True\n")
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: folder)
    monkeypatch.setattr(gguf_fit, "gpu", lambda: None)
    if env:
        monkeypatch.setenv(llama_build.BUILD_ENV, env)
    assert llama_build.select().build == "cpu"
    said = llama_build.trouble(CARD)
    assert said == llama_build.RESTART
    big = gguf_fit.GPU("RTX Test", 24 << 30, 23 << 30)
    first = yuricore_choices(big, apple=False, trouble=said)[0]
    assert first["quant"] == "Q4_K_M" and "Restart YuriOS to use it" in first["hardware"]
    assert "driver" not in first["hardware"]


@pytest.mark.parametrize("selected, expected", [
    (llama_build.Choice("cpu", "no NVIDIA card"), llama_build.RESTART),
    (llama_build.Choice("cpu", "probe failed", failed="old driver"), "old driver"),
    (llama_build.Choice("gpu", "Vulkan"), ""),
])
def test_model_load_decides_while_the_page_is_trying_the_card(monkeypatch, selected, expected):
    def trial(folder, card):
        # The page started its trial before a model load settled the process's choice.
        monkeypatch.setattr(llama_build, "_choice", selected)
        return llama_build.Choice("gpu", "Vulkan")

    monkeypatch.setattr(llama_build, "decide", trial)
    assert llama_build.trouble(CARD) == expected


def test_a_process_on_the_gpu_build_has_no_trouble(tmp_path, monkeypatch):
    monkeypatch.setattr(llama_build, "_choice", llama_build.Choice("gpu", llama_build.INHERITED))
    assert llama_build.trouble(CARD) == ""


def test_what_a_driver_prints_never_breaks_the_probe(tmp_path):
    body = "import sys\nsys.stderr.buffer.write(b'driver \\xff\\xfe')\nsys.stderr.flush()\nsys.exit(1)\n"
    assert "failed to load" in llama_build.probe(stand_in(tmp_path, body))


def test_a_probe_that_breaks_means_the_cpu_build(tmp_path):
    def broken(folder):
        raise UnicodeDecodeError("utf-8", b"\xff", 0, 1, "invalid start byte")

    choice = llama_build.decide(tmp_path, card=CARD, tried=broken)
    assert choice.build == "cpu" and "could not be tried" in choice.failed


def test_a_slow_card_doesnt_hold_the_setup_page(tmp_path, monkeypatch):
    """The probe may take a minute; the page says it's still looking, promises
    nothing, and the next look has the answer (SPEC §45.6)."""
    go, tries = threading.Event(), []

    def slow(folder, card):
        tries.append(folder)
        go.wait(10)
        return llama_build.Choice("cpu", "x", failed="old driver")

    monkeypatch.setattr(llama_build, "gpu_dir", lambda: tmp_path)
    monkeypatch.setattr(llama_build, "decide", slow)
    said = llama_build.trouble(CARD, wait=0.01)
    assert said == llama_build.CHECKING
    first = yuricore_choices(CARD, apple=False, trouble=said)[0]
    assert first["quant"] == "Q4_K_M" and "still checking" in first["hardware"]
    go.set()
    assert llama_build.trouble(CARD, wait=10) == "old driver" and len(tries) == 1


def test_a_checkout_has_no_gpu_build_to_be_in_trouble(monkeypatch):
    monkeypatch.setattr(llama_build, "gpu_dir", lambda: None)
    assert llama_build.trouble(CARD) == ""


def test_a_build_this_processor_cannot_run_is_asked_only_once(tmp_path, monkeypatch):
    """llama.cpp's first call was an illegal instruction, which Windows raises as
    an OSError, and it left a lock held: the second call never came back, and her
    model stayed at "checking it loads" (SPEC §45.9)."""
    calls = []

    def first_call():
        calls.append(1)
        assert len(calls) == 1, "the second call would wait for good"
        raise OSError("[WinError -1073741795] Windows Error 0xc000001d")

    monkeypatch.setitem(sys.modules, "llama_cpp",
                        SimpleNamespace(llama_supports_gpu_offload=first_call))
    monkeypatch.setattr(gguf, "_offload", None)
    monkeypatch.setattr(gguf, "_llama_failed", "")
    assert REAL_OFFLOAD() is False and REAL_OFFLOAD() is False
    assert calls == [1] and "AVX2" in gguf._llama_failed


def test_no_llama_cpp_yet_is_not_remembered(monkeypatch):
    monkeypatch.setattr(gguf, "_offload", None)
    monkeypatch.setitem(sys.modules, "llama_cpp", None)           # an import that fails
    assert REAL_OFFLOAD() is False
    monkeypatch.setitem(sys.modules, "llama_cpp",
                        SimpleNamespace(llama_supports_gpu_offload=lambda: True))
    assert REAL_OFFLOAD() is True


@pytest.mark.parametrize("output, code", [
    ("OSError: [WinError -1073741795] Windows Error 0xc000001d", 1),
    ("", 0xC000001D), ("", 0xC000001D - (1 << 32)), (None, -signal.SIGILL),
])
def test_a_processor_too_old_for_llama_cpp_is_named(output, code):
    said = gguf._process_detail(output, code)
    assert "processor" in said and "AVX2" in said and "0xc000001d" not in said
    assert "AVX2" not in gguf._process_detail("out of memory", 1)
