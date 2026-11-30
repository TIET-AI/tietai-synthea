"""Installed-wheel/entry-point smoke check; run outside the source checkout."""

import json
import subprocess
import sys
import tempfile
from importlib import metadata
from pathlib import Path

import synthea


def run(*args):
    result = subprocess.run(
        [sys.executable, "-m", "synthea.cli", *map(str, args)], capture_output=True, text=True
    )
    if result.returncode:
        raise RuntimeError(result.stdout + result.stderr)
    return result.stdout


def files(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def main():
    assert "test-core" in run("--list-profiles")
    assert "Test Locale" in run("--list-locales")
    plugin_version = metadata.version("synthea-test-locale")
    with tempfile.TemporaryDirectory(prefix="profile-plugin-") as directory:
        root = Path(directory)
        config = root / "scenario.properties"
        config.write_text("generate.modules.enabled = allergies\n", encoding="utf-8")
        common = ["-p", "2", "-s", "138", "-r", "20200101", "-a", "0-1", "-c", config]
        run(*common, "--locale", "test", "--threads", "2", "-o", root / "default")
        run(*common, "--locale", "us", "--profile", "test-core", "-o", root / "explicit")
        for folder in ("default", "explicit"):
            bundles = list((root / folder / "fhir").glob("*.json"))
            assert len(bundles) == 2, bundles
            for path in bundles:
                bundle = json.loads(path.read_text(encoding="utf-8"))
                assert bundle["type"] == "collection"
                patient = next(
                    e["resource"]
                    for e in bundle["entry"]
                    if e["resource"]["resourceType"] == "Patient"
                )
                assert patient["meta"]["profile"] == [
                    "https://example.org/fhir/StructureDefinition/test-Patient"
                ]
        manifest = json.loads((root / "default/manifest.json").read_text(encoding="utf-8"))
        assert (
            manifest["export_profile"]["package_versions"]["synthea-test-locale"] == plugin_version
        )
        assert manifest["environment"]["packages"]["synthea-test-locale"] == plugin_version
        run("regenerate", root / "default/manifest.json", "-o", root / "replay", "--threads", "1")
        original = files(root / "default")
        assert original == files(root / "replay")
        print(
            json.dumps(
                {
                    "module": synthea.__file__,
                    "plugin_version": plugin_version,
                    "locale_default": "test-core",
                    "explicit_profile": "test-core",
                    "replay_workers": [2, 1],
                    "files_verified": len(original),
                },
                indent=2,
            )
        )


if __name__ == "__main__":
    main()
