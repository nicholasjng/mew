# /// script
# requires-python = ">=3.11"
# dependencies = ["packaging>=24"]
# ///

"""Check the merged cibuildwheel artifacts before publishing."""

import os
import re
from pathlib import Path

from packaging.tags import Tag
from packaging.utils import parse_sdist_filename, parse_wheel_filename

ABIS = (("cp311", "cp311"), ("cp312", "abi3"), ("cp314", "cp314t"), ("cp315", "cp315t"))
PLATFORMS = (
    "manylinux_x86_64",
    "manylinux_aarch64",
    "musllinux_x86_64",
    "musllinux_aarch64",
    "macosx_arm64",
    "win_amd64",
    "win_arm64",
)


def check_wheels(dist: Path, release_tag: str = "") -> None:
    for artifact in dist.iterdir():
        if not artifact.is_file() or not artifact.name.endswith((".whl", ".tar.gz")):
            raise ValueError(f"unexpected artifact: {artifact.name}")

    archives = list(dist.glob("*.tar.gz"))

    if len(archives) != 1:
        raise ValueError("expected exactly one source distribution")

    project, version = parse_sdist_filename(archives[0].name)
    if project != "mew-bench":
        raise ValueError(f"unexpected source distribution: {archives[0].name}")

    if release_tag and release_tag != f"v{version}":
        raise ValueError(f"distribution version {version} does not match release tag {release_tag}")

    missing = {Tag(py, abi, platform) for py, abi in ABIS for platform in PLATFORMS}
    for wheel in sorted(dist.glob("*.whl")):
        name, wheel_version, build, tags = parse_wheel_filename(wheel.name)
        if name != project or str(wheel_version) != str(version) or build:
            raise ValueError(f"unexpected distribution: {wheel.name}")

        # Count multiple deployment targets for the same platform as one wheel.
        targets = {
            Tag(
                tag.interpreter,
                tag.abi,
                re.sub(r"^(manylinux|musllinux|macosx)_\d+_\d+_", r"\1_", tag.platform),
            )
            for tag in tags
        }
        if len(targets) != 1 or not targets <= missing:
            raise ValueError(f"unexpected or duplicate wheel: {wheel.name}")
        missing -= targets

    if missing:
        raise ValueError("missing wheels: " + ", ".join(sorted(map(str, missing))))


if __name__ == "__main__":
    try:
        tag = os.environ.get("RELEASE_TAG", "")
        if os.environ.get("GITHUB_EVENT_NAME") == "release" and not tag:
            raise ValueError("missing release tag")
        check_wheels(Path("dist"), tag)
    except OSError as error:
        reason = error.strerror.lower() if error.strerror else str(error)
        raise SystemExit(f"check_wheels.py: error: {error.filename}: {reason}") from None
    except ValueError as error:
        # Packaging's filename errors start with a capital letter.
        message = str(error)
        raise SystemExit(f"check_wheels.py: error: {message[:1].lower()}{message[1:]}") from None
