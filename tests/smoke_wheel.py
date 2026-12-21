"""Assert an installed wheel is usable, for cibuildwheel's test step.

Not a pytest module: it runs against the *installed* package from outside the
source tree, checking that the repaired extension loads and that the declared
package data shipped. Behaviour is covered by the regular suite.
"""

import sys
import sysconfig
from importlib import metadata, resources
from pathlib import Path

import mew
from mew import _core

# Not the source tree, as a stray `src/mew` on sys.path would hide a broken wheel.
here = Path(mew.__file__).resolve()
assert "site-packages" in here.parts, f"mew imported from {here}, not an install"

# Importing _core proves that the repaired extension still resolves its libraries.
# A botched RPATH rewrite fails here.
assert _core.BENCHMARK_VERSION, "Google Benchmark version missing from _core"
assert mew.__version__, "mew.__version__ is empty"  # ty: ignore[redundant-condition]

# Declared package data, which the wheel lacks if wheel.packages ever drifts.
for data in ("py.typed", "_core.pyi", "results.sql"):
    assert (resources.files("mew") / data).is_file(), f"{data} missing from wheel"
# `mew report` inlines its page's files into every page it writes.
for data in ("page.html", "report.css", "report.js", "uPlot.iife.min.js", "uPlot.min.css"):
    assert (resources.files("mew._report") / data).is_file(), f"_report/{data} missing from wheel"

# The extension links in Google Benchmark and nanobind, and report pages inline uPlot.
# Their licenses must ship.
dist = metadata.distribution("mew-bench")
shipped = set(dist.metadata.get_all("License-File") or [])
bundled = {
    f"licenses/{name}.txt" for name in ("google-benchmark", "nanobind", "robin-map", "uplot")
}
assert bundled <= shipped, f"license files missing from metadata: {bundled - shipped}"
for name in shipped:
    assert dist.read_text(f"licenses/{name}"), f"{name} missing from wheel"

# On a free-threaded build, `import mew._core` above would have made CPython
# re-enable the GIL had the wheel been built without Py_MOD_GIL_NOT_USED.
if sysconfig.get_config_var("Py_GIL_DISABLED"):
    # mew supports 3.11, but the probe only exists on 3.13+.
    gil_enabled = getattr(sys, "_is_gil_enabled", lambda: True)()
    assert not gil_enabled, "importing mew._core re-enabled the GIL"

print(f"ok: mew {mew.__version__}, Google Benchmark {_core.BENCHMARK_VERSION}, {here.name}")
