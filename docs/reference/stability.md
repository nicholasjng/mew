# Stability

mew follows [semantic versioning](https://semver.org/) for its documented Python API, command-line flags and exit codes, and `[tool.mew]` configuration.
The [changelog](../changelog.md) lists every breaking change.

mew is a small project, so this is a best effort rather than a guarantee.
A major release can come whenever a breaking change is worth it, and may remove things without deprecating them first.
Fixes go into the next release, not into older ones.

These can change in any release:

- Names and modules that start with an underscore.
- Printed text, such as tables, warnings and error messages, and the pages `mew report` and the profilers write.
- Measured times, as Google Benchmark and mew's own loop change.
  Compare results from the same mew version.
- The hash in a benchmark's [`version`](results.md), after which `mew compare` treats the benchmark as changed and doesn't gate it.
- Supported Python versions.
- Behavior that was a bug.

The [result format](results.md) has its own version, the `schema` field, and a minor release can change it.
mew reads only the current format, so keep the mew version that wrote an archive if you need to read it later.
New fields can appear without a new `schema`.
