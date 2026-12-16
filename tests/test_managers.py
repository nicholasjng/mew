"""Loading the managers `mew run --cpu-profiler` and `--memory-profiler` name: presets, specs,
slots."""

from __future__ import annotations

import textwrap
from contextlib import ExitStack
from pathlib import Path

import pytest

from mew import _managers
from mew._managers import Preset

_MANAGERS = '''
from mew import MemoryManager, ProfilerManager

class Mem(MemoryManager):
    """A context manager, so mew enters it for the run."""

    def __init__(self, peak=1):
        self.peak, self.entered = peak, False

    def __enter__(self):
        self.entered = True
        return None  # mew keeps the instance, not this

    def __exit__(self, *exc):
        self.entered = False

    def start(self): ...
    def stop(self): ...

class Prof(ProfilerManager):
    def after_setup_start(self): ...
    def before_teardown_stop(self): ...

class Both(Mem, ProfilerManager):
    """Fits either slot."""

    def after_setup_start(self): ...
    def before_teardown_stop(self): ...

class Half(MemoryManager):
    def start(self): ...

class Duck:
    """Has the methods, but not the class."""

    def start(self): ...
    def stop(self): ...

class Needs(MemoryManager):
    def __init__(self, peak):
        self.peak = peak

    def start(self): ...
    def stop(self): ...

class Bare(MemoryManager):
    """Its signature takes any option, so only construction can reject one."""

    def __init__(self, **options):
        super().__init__(**options)

    def start(self): ...
    def stop(self): ...

def not_a_class(): ...
'''


@pytest.fixture
def root(tmp_path: Path) -> Path:
    (tmp_path / "managers.py").write_text(textwrap.dedent(_MANAGERS))
    return tmp_path


def _load(value: str, root: Path, presets: dict[str, Preset] | None = None, *, slot="memory"):
    (loaded,) = _load_all({slot: value}, root, presets).values()
    return loaded


def _load_all(values: dict, root: Path, presets: dict[str, Preset] | None = None):
    with ExitStack() as stack:
        return _managers.load_all(values, presets or {}, root=root, stack=stack)


def test_parse_presets_turns_kebab_keys_into_keyword_arguments():
    presets = _managers.parse_presets(
        {"fine": {"class": "m:C", "sample-rate": 20, "interval": 1e-3}}
    )
    assert presets == {"fine": Preset("m:C", {"sample_rate": 20, "interval": 1e-3}, name="fine")}


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ({"sample": {"class": "m:C"}}, "'sample' is a built-in preset"),
        ({"x": {"func": "m:f"}}, "'func' is reserved"),
        ({"x": {"interval": 1}}, "'class' must be"),
        ({"x y": {"class": "m:C"}}, "a preset name takes"),
        ({"x": "m:C"}, "must be a table"),
    ],
)
def test_parse_presets_rejects(raw, message):
    with pytest.raises(ValueError, match=message):
        _managers.parse_presets(raw)


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("mew.cpu:manager,interval=1", "--cpu-profiler .*: ',' and '=' are reserved"),
        ("smaple", "did you mean 'sample'"),
        ("zzz", "hint: presets are memray, sample"),
    ],
)
def test_resolve_rejects(value, message):
    with pytest.raises(ValueError, match=message):
        _managers.resolve(value, {}, flag="--cpu-profiler")


def test_preset_constructs_the_class_with_its_options_and_enters_it(root):
    """A preset's class is built with its options, entered for the run as a context manager,
    and exited with the run's stack."""
    presets = {"mine": Preset("managers.py:Mem", {"peak": 7}, name="mine")}
    with ExitStack() as stack:
        loaded = _managers.load(
            _managers.resolve("mine", presets, flag="-"), "memory", root=root, stack=stack
        )
        assert loaded.manager.entered is True
    assert loaded.manager.entered is False
    assert loaded.slot == "memory"
    assert loaded.manager.peak == 7
    # A path spec as written, as its module is a hashed internal name.
    assert loaded.record == {"preset": "mine", "class": "managers.py:Mem", "options": {"peak": 7}}


def test_each_flag_fills_its_slot(root):
    """A run takes one manager per slot, each named by its flag; a slot without one stays empty.
    A subclass of both slots' classes fits either."""
    loaded = _load_all({"cpu": "managers.py:Both", "memory": "managers.py:Mem"}, root)
    assert {slot: type(m.manager).__name__ for slot, m in loaded.items()} == {
        "cpu": "Both",
        "memory": "Mem",
    }
    assert _load_all({"cpu": None, "memory": None}, root) == {}


def test_builtin_records_the_class_its_function_chose(root, monkeypatch):
    """A built-in preset may name a function that picks the class; the run records the class.
    The function is stubbed: on free-threaded 3.14, `sample` has no sampler that can run."""
    import mew.cpu

    class Chosen(mew.ProfilerManager):
        def after_setup_start(self): ...
        def before_teardown_stop(self): ...

    monkeypatch.setattr(mew.cpu, "manager", lambda: Chosen())
    loaded = _load("sample", root, slot="cpu")
    assert loaded.slot == "cpu"
    assert loaded.record["class"] == f"{Chosen.__module__}:{Chosen.__qualname__}"


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("managers.py:not_a_class", "is a function, not a class"),
        ("managers.py:Missing", "has no attribute 'Missing'"),
        ("nowhere.py:Mem", "no file nowhere.py"),
        ("managers.py:Prof", "Prof is not a mew.MemoryManager\nhint: pass it to --cpu-profiler"),
        ("managers.py:Half", "managers.py:Half: .*abstract method '?stop"),
        ("managers.py:Duck", "Duck is not a mew.MemoryManager$"),
        (
            "managers.py:Needs",
            "managers.py:Needs: .*missing 1 required positional argument: 'peak'",
        ),
    ],
)
def test_load_rejects(root, value, message):
    with pytest.raises(ValueError, match=message):
        _load(value, root)


def test_unknown_option_suggests_the_close_one(root):
    with pytest.raises(ValueError, match="unknown option 'peek'\nhint: did you mean 'peak'"):
        _load("m", root, {"m": Preset("managers.py:Mem", {"peek": 1}, name="m")})


def test_option_that_only_construction_rejects_fails_as_a_value_error(root):
    # The signature takes any option, so there is nothing to check this one against.
    with pytest.raises(ValueError, match=r"^m: .*__init__"):
        _load("m", root, {"m": Preset("managers.py:Bare", {"bogus": 1}, name="m")})


def test_a_memory_profiler_named_for_the_cpu_slot_points_to_its_flag(root):
    with pytest.raises(
        ValueError, match=r"Mem is not a mew\.ProfilerManager\nhint: pass it to --memory-profiler"
    ):
        _load("managers.py:Mem", root, slot="cpu")
