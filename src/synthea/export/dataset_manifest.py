"""Portable run recipes and checksum-verified regeneration (issue #74)."""

import dataclasses
import hashlib
import inspect
import json
import os
import platform
import re
import shutil
import tempfile
from contextlib import contextmanager
from datetime import datetime, timezone
from importlib import metadata
from pathlib import Path, PurePosixPath

from packaging.requirements import Requirement
from packaging.utils import canonicalize_name

SCHEMA = "tietai.dataset/v1"
ARCHIVE = ".synthea-inputs"
FILE_INPUTS = {"generate.module_patches", "exporter.report.targets", "generate.missingness.rules",
               "generate.calibration.overlay"}
DIR_INPUTS = {"exporter.genomics.reference_dir", "generate.modules.directory"}
TRANSIENT = {"exporter.baseDirectory", "exporter.run_stage", "exporter.fhir.server_url"}
SECRET = re.compile(r"password|passwd|secret|token|api[_-]?key|credential", re.I)


class ManifestError(ValueError):
    """A recipe cannot be recorded or reproduced faithfully."""


@contextmanager
def reference_cache(directory):
    """Replay against the archived cache; worker processes inherit this path."""
    from synthea.helpers.optional_data import CACHE_ENV

    previous = os.environ.get(CACHE_ENV)
    os.environ[CACHE_ENV] = str(directory)
    try:
        yield
    finally:
        if previous is None:
            os.environ.pop(CACHE_ENV, None)
        else:
            os.environ[CACHE_ENV] = previous


def digest(path):
    h = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def encoded(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, indent=2, allow_nan=False) + "\n"


def relative_path(value):
    if not isinstance(value, str) or not value or "\\" in value or ":" in value:
        raise ManifestError("Invalid relative path in manifest")
    path = PurePosixPath(value)
    if path.is_absolute() or any(p in {"", ".", ".."} for p in value.split("/")):
        raise ManifestError("Invalid relative path in manifest: " + value)
    return Path(*path.parts)


def inventory(root, exclude_manifest=False):
    root = Path(root)
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_symlink():
            raise ManifestError("Dataset manifests do not follow symlinks: " + str(path))
        if path.is_file():
            name = path.relative_to(root).as_posix()
            if exclude_manifest and name == "manifest.json":
                continue
            result[name] = {"sha256": digest(path), "size": path.stat().st_size}
    return result


def distribution_map():
    if hasattr(metadata, "packages_distributions"):
        return metadata.packages_distributions()
    result = {}
    for distribution in metadata.distributions():
        for name in (distribution.read_text("top_level.txt") or "").splitlines():
            result.setdefault(name, []).append(distribution.metadata["Name"])
    return result


def fingerprints(pack, config):
    import synthea
    from synthea.helpers.resources import resources_root

    root = Path(synthea.__file__).parent
    code = {p.relative_to(root).as_posix(): digest(p) for p in sorted(root.rglob("*.py"))}
    resources = inventory(resources_root())
    callable_files = {}
    behavior_modules = set()

    def normalize(value):
        if dataclasses.is_dataclass(value) and not isinstance(value, type):
            return {
                f.name: normalize(getattr(value, f.name))
                for f in dataclasses.fields(value)
                if f.name != "resource_root"
            }
        if isinstance(value, dict):
            return {str(k): normalize(v) for k, v in value.items()}
        if isinstance(value, (tuple, list)):
            return [normalize(v) for v in value]
        if callable(value):
            behavior_modules.add(value.__module__.split(".")[0])
            path = inspect.getsourcefile(value)
            if path and Path(path).is_file():
                callable_files.setdefault(path, digest(path))
            return {
                "callable": value.__module__ + "." + value.__qualname__,
                "source_sha256": callable_files.get(path),
            }
        if isinstance(value, Path):
            return str(value)
        if hasattr(value, "__dict__"):
            return {"class": normalize(type(value)), "state": normalize(vars(value))}
        return value

    locale = normalize(pack)
    locale["resources"] = inventory(pack.resource_root) if pack.resource_root else resources
    packages = distribution_map()
    locale["package_versions"] = {"tietai-synthea": synthea.__version__}
    for module in behavior_modules:
        for name in packages.get(module, []):
            locale["package_versions"][name] = metadata.version(name)
    from synthea.export import profiles

    selected = profiles.resolve(config, pack)
    origin = profiles.origin(selected.code)
    profile_versions = {}
    profile_modules = {type(selected).__module__.split(".")[0]}
    if origin:
        # Python 3.9 entry points have no distribution attribute. Map their
        # import package as well, including profiles using the base class.
        profile_modules.add(origin["value"].split(":")[0].strip().split(".")[0])
    for module in profile_modules:
        for name in packages.get(module, []):
            profile_versions[name] = metadata.version(name)
    if origin and origin["distribution"]:
        profile_versions[origin["distribution"]] = metadata.version(origin["distribution"])
    return {
        "engine": {"version": synthea.__version__, "source_files": code},
        "resources": resources,
        "modules": {k: v for k, v in resources.items() if k.startswith("modules/")},
        "locale": locale,
        "export_profile": {
            "definition": normalize(selected),
            "implementation": normalize(type(selected)),
            "entry_point": origin,
            "package_versions": profile_versions,
        },
    }


def environment(config, locale_versions):
    extras = [""]
    if config.get_bool("exporter.companions.ecg", False) or config.get_bool(
        "exporter.companions.dicom", False
    ):
        extras.append("companions")
    queue = [("tietai-synthea", extras)]
    # Include distributions supplying third-party pack behavior.
    queue.extend((name, [""]) for name in locale_versions if name != "tietai-synthea")
    versions, visited = {}, set()
    while queue:
        name, active_extras = queue.pop()
        name = canonicalize_name(name)
        key = name, tuple(sorted(active_extras))
        if key in visited:
            continue
        visited.add(key)
        try:
            versions[name] = metadata.version(name)
            requirements = metadata.requires(name) or []
        except metadata.PackageNotFoundError as error:
            raise ManifestError(
                f"Install {name} before generating a reproducible dataset"
            ) from error
        for raw in requirements:
            req = Requirement(raw)
            if req.marker is None or any(
                req.marker.evaluate({"extra": extra}) for extra in active_extras
            ):
                queue.append((req.name, sorted(req.extras) or [""]))
    return {
        "python": platform.python_version(),
        "implementation": platform.python_implementation(),
        "packages": versions,
    }


class DatasetManifest:
    def __init__(self, generator):
        self.generator = generator
        self.root = Path(generator.config.get("exporter.baseDirectory", "./output")).resolve()
        self.document = None

    def _archive(self, path):
        path = Path(path)
        if path.is_symlink():
            raise ManifestError("Input archive cannot contain a symlink: " + str(path))
        sha = digest(path)
        target = self.root / ARCHIVE / sha
        target.parent.mkdir(exist_ok=True)
        if target.is_symlink():
            raise ManifestError("Input archive cannot contain a symlink")
        if not target.exists():
            shutil.copyfile(path, target)
        if digest(target) != sha:
            raise ManifestError("Input archive checksum mismatch: " + sha)
        self.document["inputs"][sha] = {"size": target.stat().st_size}
        return {"input_sha256": sha}

    def begin(self):
        g = self.generator
        self.root.mkdir(parents=True, exist_ok=True)
        if (self.root / ARCHIVE).is_symlink():
            raise ManifestError("Input archive directory cannot be a symlink")
        initial = inventory(self.root, exclude_manifest=True)
        # A previous success marker must not survive a failed replacement run.
        (self.root / "manifest.json").unlink(missing_ok=True)
        provenance = fingerprints(g.locale, g.config)
        self.document = {
            "schema": SCHEMA,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            **provenance,
            "environment": environment(g.config, {
                **provenance["locale"]["package_versions"],
                **provenance["export_profile"]["package_versions"],
            }),
            "inputs": {},
            "initial_files": {},
            "cached_inputs": {},
            "configuration": {},
            "redacted_keys": [],
            "options": {},
            "enabled_modules": list(g.module_list),
            "side_effects": {"fhir_server_push": bool(g.config.get("exporter.fhir.server_url"))},
            "features": {
                "dirty_data": {
                    "enabled": g.config.get_bool("exporter.dirty_data.enabled", False),
                    "manifest": (
                        "dirty/manifest.json"
                        if g.config.get_bool("exporter.dirty_data.enabled", False)
                        else None
                    ),
                },
                "missingness": {
                    "enabled": g.config.get_bool("generate.missingness.enabled", False),
                    "manifest": ("truth/missingness/manifest.json"
                                 if g.config.get_bool("generate.missingness.enabled", False) else None),
                },
                "truth_export": ("missingness only; full latent truth export not implemented"
                                 if g.config.get_bool("generate.missingness.enabled", False)
                                 else "not implemented"),
                "scorecard": "not implemented",
            },
        }
        # Capture previous outputs, including the append index. Content-addressed
        # storage deduplicates prior blobs instead of nesting old manifests.
        for name in initial:
            self.document["initial_files"][name] = self._archive(self.root / name)["input_sha256"]
        from synthea.helpers.optional_data import cache_dir

        cached = cache_dir()
        for name in inventory(cached):
            self.document["cached_inputs"][name] = self._archive(cached / name)["input_sha256"]
        for key, value in sorted(g.config.settings.items()):
            if key in TRANSIENT or key.startswith("exporter.manifest."):
                continue
            if SECRET.search(key):
                self.document["redacted_keys"].append(key)
                continue
            if key in FILE_INPUTS and value:
                value = self._archive(value)
            elif key in DIR_INPUTS and value:
                value = {
                    "input_directory": {
                        name: self._archive(Path(value) / name)["input_sha256"]
                        for name in inventory(value)
                    }
                }
            self.document["configuration"][key] = value
        for key, value in vars(g.options).items():
            if isinstance(value, datetime):
                value = {"datetime": value.isoformat()}
            elif key == "keep_patients_path" and value:
                value = self._archive(value)
            self.document["options"][key] = value
        # Fail early for nonportable custom Python configuration values.
        encoded(self.document)

    def finish(self):
        self.document["outputs"] = inventory(self.root, exclude_manifest=True)
        self.document["dataset_id"] = (
            "sha256:" + hashlib.sha256(encoded(self.document["outputs"]).encode()).hexdigest()
        )
        self.document["statistics"] = dict(self.generator.stats)
        report = self.root / "report/population.json"
        self.document["population_report"] = (
            {"path": "report/population.json", "sha256": digest(report)}
            if report.is_file()
            else None
        )
        temporary = self.root / ".manifest.tmp"
        try:
            with temporary.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(encoded(self.document))
            temporary.replace(self.root / "manifest.json")
        finally:
            temporary.unlink(missing_ok=True)


def read_manifest(path):
    try:
        raw = Path(path).read_bytes()
        document = json.loads(raw)
        if not isinstance(document, dict) or document.get("schema") != SCHEMA:
            raise ManifestError("Unsupported dataset manifest schema")
        for key in (
            "engine",
            "resources",
            "modules",
            "locale",
            "environment",
            "configuration",
            "inputs",
            "initial_files",
            "cached_inputs",
            "options",
            "outputs",
            "statistics",
        ):
            if not isinstance(document.get(key), dict):
                raise ManifestError("Invalid or missing manifest field: " + key)
        for name, sha in document["initial_files"].items():
            relative_path(name)
            if sha not in document["inputs"] or name == "manifest.json":
                raise ManifestError("Invalid initial-file archive reference")
        for name in document["outputs"]:
            relative_path(name)
            if name == "manifest.json":
                raise ManifestError("Manifest cannot include itself in outputs")
        for name, sha in document["cached_inputs"].items():
            relative_path(name)
            if sha not in document["inputs"]:
                raise ManifestError("Invalid cached-input archive reference")
        expected = "sha256:" + hashlib.sha256(encoded(document["outputs"]).encode()).hexdigest()
        if expected != document["dataset_id"]:
            raise ManifestError("Dataset identifier does not match output inventory")
        return document, raw
    except (OSError, KeyError, TypeError, json.JSONDecodeError) as error:
        raise ManifestError(f"Invalid dataset manifest: {error}") from error


def regenerate(manifest_path, output_dir, threads=None):
    from synthea.engine.generator import Generator, GeneratorOptions
    from synthea.helpers.config import Config
    from synthea import locale as locales

    source = Path(manifest_path).resolve()
    document, raw = read_manifest(source)
    target = Path(output_dir).absolute()
    if target.exists() or target.is_symlink():
        raise ManifestError("Regeneration output directory must not already exist")
    pack = locales.get(document["locale"]["code"])
    config = Config()
    config.settings = dict(document["configuration"])
    config.explicit_keys = set(config.settings)
    current = fingerprints(pack, config)
    if current["engine"]["version"] != document["engine"].get("version"):
        raise ManifestError(
            f"Cannot regenerate: engine version {document['engine'].get('version')} required; current version is {current['engine']['version']}"
        )
    for key in ("engine", "resources", "modules", "locale", "export_profile"):
        if current[key] != document[key]:
            raise ManifestError(
                f"Cannot regenerate: {key} version or content differs from the manifest"
            )
    config.set("exporter.fhir.server_url", "")
    config.set("exporter.manifest.export", False)
    if environment(config, {
        **current["locale"]["package_versions"],
        **current["export_profile"]["package_versions"],
    }) != document["environment"]:
        raise ManifestError(
            "Cannot regenerate: Python or dependency versions differ from the manifest"
        )
    inputs = {}
    if (source.parent / ARCHIVE).is_symlink():
        raise ManifestError("Input archive directory cannot be a symlink")
    for sha in document["inputs"]:
        if not re.fullmatch(r"[a-f0-9]{64}", sha):
            raise ManifestError("Invalid input checksum")
        path = source.parent / ARCHIVE / sha
        if not path.is_file() or path.is_symlink() or digest(path) != sha:
            raise ManifestError("Missing or changed archived input: " + sha)
        inputs[sha] = path
    target.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".synthea-regenerate-", dir=target.parent) as work:
        root = Path(work) / "dataset"
        root.mkdir()
        for sha, path in inputs.items():
            destination = root / ARCHIVE / sha
            destination.parent.mkdir(exist_ok=True)
            shutil.copyfile(path, destination)
        for name, sha in document["initial_files"].items():
            destination = root / relative_path(name)
            if name == "manifest.json":
                raise ManifestError("Initial files cannot contain the manifest")
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(inputs[sha], destination)

        def restore(value, label):
            if isinstance(value, dict) and set(value) == {"input_sha256"}:
                sha = value["input_sha256"]
                if sha not in inputs:
                    raise ManifestError("Unknown archived input")
                return str(root / ARCHIVE / sha)
            if isinstance(value, dict) and set(value) == {"input_directory"}:
                directory = Path(work) / label
                directory.mkdir(parents=True)
                for name, sha in value["input_directory"].items():
                    path = directory / relative_path(name)
                    path.parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(inputs[sha], path)
                return str(directory)
            return value

        for key, value in list(config.settings.items()):
            config.settings[key] = restore(value, "reference-inputs")
        config.set("exporter.baseDirectory", str(root))
        options = GeneratorOptions()
        for key, value in document["options"].items():
            if key not in vars(options):
                raise ManifestError("Unknown generator option: " + key)
            if isinstance(value, dict) and set(value) == {"datetime"}:
                value = datetime.fromisoformat(value["datetime"])
            else:
                value = restore(value, "option-inputs")
            setattr(options, key, value)
        if threads is not None:
            options.threads = threads
        options.locale = pack.code
        # The captured date is already resolved; do not apply a year override twice.
        options.reference_date_explicit = True
        cached = restore({"input_directory": document["cached_inputs"]}, "cached-inputs")
        with reference_cache(cached):
            generator = Generator(options, config)
            from synthea.engine.module import Module

            if not isinstance(document.get("enabled_modules"), list) or any(
                name not in Module.get_all_modules() for name in document["enabled_modules"]
            ):
                raise ManifestError("Unknown enabled module in manifest")
            generator.module_list = document["enabled_modules"]
            generator.run()
        actual = inventory(root, exclude_manifest=True)
        if actual != document["outputs"]:
            changed = sorted(
                k
                for k in set(actual) | set(document["outputs"])
                if actual.get(k) != document["outputs"].get(k)
            )
            raise ManifestError("Regenerated output differs: " + ", ".join(changed[:5]))
        (root / "manifest.json").write_bytes(raw)
        if target.exists() or target.is_symlink():
            raise ManifestError(
                "Regeneration output appeared during the run; refusing to overwrite"
            )
        root.rename(target)
    return document["dataset_id"]


def citation(manifest_path, doi=None, registrar=None):
    document, _ = read_manifest(manifest_path)
    if registrar:
        try:
            points = metadata.entry_points(group="synthea.doi_registrars")
        except TypeError:  # Python 3.9
            points = metadata.entry_points().get("synthea.doi_registrars", [])
        selected = [point for point in points if point.name == registrar]
        if len(selected) != 1:
            raise ManifestError("Unknown or ambiguous DOI registrar: " + registrar)
        doi = selected[0].load()(document)
    if doi is not None and (not isinstance(doi, str) or not re.fullmatch(r"10\.\d{4,9}/\S+", doi)):
        raise ManifestError("DOI must have the form 10.<registrant>/<suffix>")
    date = document["generated_at"].split("T")[0]
    result = (
        f"PySynthea contributors ({date}). Synthetic patient dataset {document['dataset_id']}. "
        f"PySynthea {document['engine']['version']}; locale {document['locale']['code']}; "
        f"population seed {document['options']['seed']}; "
        f"{document['statistics']['total_generated']} generated patients."
    )
    return result + (f" https://doi.org/{doi}" if doi else "")
