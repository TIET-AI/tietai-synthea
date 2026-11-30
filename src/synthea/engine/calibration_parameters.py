"""Declared, bounded module parameters and portable calibration overlays."""

import copy
import hashlib
import json
import math
from pathlib import Path, PurePosixPath

import yaml

from synthea.helpers.resources import resource_path

SCHEMA = "tietai.calibration-overlay/v1"


class CalibrationError(ValueError):
    pass


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def module_path(name, directory=None):
    path = PurePosixPath(name)
    if (
        not name
        or path.is_absolute()
        or any(p in ("", ".", "..") for p in name.split("/"))
        or "\\" in name
    ):
        raise CalibrationError("Invalid module name: " + name)
    return Path(directory or resource_path("modules")) / (name + ".json")


def leaf(document, pointer):
    if not isinstance(pointer, str) or not pointer.startswith("/states/"):
        raise CalibrationError("Parameter paths must name fields under /states/")
    parts = [p.replace("~1", "/").replace("~0", "~") for p in pointer[1:].split("/")]
    node = document
    try:
        for key in parts[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        key = int(parts[-1]) if isinstance(node, list) else parts[-1]
        if not number(node[key]):
            raise CalibrationError("Parameter path is not a finite numeric field: " + pointer)
        return node, key
    except (KeyError, IndexError, ValueError, TypeError) as error:
        raise CalibrationError("Invalid parameter path: " + pointer) from error


def catalog(names, directory=None):
    """Return declarations and hashes of the exact source modules being tuned."""
    core_path = resource_path("calibration/core.json")
    core_raw = core_path.read_bytes()
    core = json.loads(core_raw)
    result = {}
    for name in sorted(set(names)):
        if name in core:
            raw, definition = core_raw, core[name]
        else:
            try:
                raw = module_path(name, directory).read_bytes()
                definition = json.loads(raw)
            except (OSError, ValueError) as error:
                raise CalibrationError(f"Cannot read calibration module {name}: {error}") from error
        declarations = definition.get("calibration", {}).get("parameters", {})
        if not isinstance(declarations, dict) or not declarations:
            raise CalibrationError("No calibration parameters declared by module " + name)
        paths = set()
        for key, spec in declarations.items():
            if not isinstance(key, str) or not key or "." in key or not isinstance(spec, dict):
                raise CalibrationError("Invalid parameter declaration in " + name)
            if set(spec) - {"bounds", "initial", "mode", "paths", "config_key", "description"}:
                raise CalibrationError("Unknown parameter declaration fields")
            bounds = spec.get("bounds")
            if (
                not isinstance(bounds, list)
                or len(bounds) != 2
                or not all(number(x) for x in bounds)
                or bounds[0] >= bounds[1]
                or not number(spec.get("initial"))
                or not bounds[0] <= spec["initial"] <= bounds[1]
            ):
                raise CalibrationError("Invalid bounds/initial value for " + name + "." + key)
            if name in core:
                if spec.get("mode") != "config" or not str(spec.get("config_key", "")).startswith(
                    "calibration."
                ):
                    raise CalibrationError("Core parameters require a calibration.* config key")
            else:
                if spec.get("mode") not in ("set", "scale") or not spec.get("paths"):
                    raise CalibrationError("Module parameters require set/scale paths")
                for pointer in spec["paths"]:
                    leaf(definition, pointer)
                    if pointer in paths:
                        raise CalibrationError("Overlapping calibration parameter paths")
                    paths.add(pointer)
        result[name] = {
            "sha256": hashlib.sha256(raw).hexdigest(),
            "parameters": declarations,
            "definition": definition,
        }
    return result


def validate_values(parameters, declarations):
    if not isinstance(parameters, dict) or not parameters:
        raise CalibrationError("An overlay needs parameter values")
    for name, value in parameters.items():
        module, separator, parameter = name.rpartition(".")
        if (
            not separator
            or module not in declarations
            or parameter not in declarations[module]["parameters"]
        ):
            raise CalibrationError("Unknown calibration parameter: " + name)
        low, high = declarations[module]["parameters"][parameter]["bounds"]
        if not number(value) or not low <= value <= high:
            raise CalibrationError("Out-of-bounds calibration parameter: " + name)


def patch_definition(name, definition, parameters):
    """Patch numeric leaves on a copy; never modify modules or cached originals."""
    result = copy.deepcopy(definition)
    declarations = definition.get("calibration", {}).get("parameters", {})
    for parameter, spec in declarations.items():
        identifier = name + "." + parameter
        if identifier not in parameters:
            continue
        value = parameters[identifier]
        for pointer in spec["paths"]:
            node, key = leaf(result, pointer)
            node[key] = node[key] * value if spec["mode"] == "scale" else value

    # GMF uses face-value probabilities; the final branch takes the remainder.
    # Reject invalid combinations rather than silently clipping or renormalizing.
    def check(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if key in ("distributed_transition", "distributions") and isinstance(value, list):
                    probabilities = [x.get("distribution") for x in value[:-1]]
                    if any(number(p) and not 0 <= p <= 1 for p in probabilities):
                        raise CalibrationError("Invalid probability after calibration in " + name)
                    if all(number(p) for p in probabilities) and sum(probabilities) > 1 + 1e-12:
                        raise CalibrationError(
                            "Calibrated transition probabilities exceed one in " + name
                        )
                check(value)
        elif isinstance(node, list):
            for value in node:
                check(value)

    check(result)
    return result


def make_overlay(locale, parameters, declarations, origin=None):
    validate_values(parameters, declarations)
    used = {name.rpartition(".")[0] for name in parameters}
    document = {
        "schema": SCHEMA,
        "locale": locale,
        "parameters": dict(sorted(parameters.items())),
        "module_sha256": {name: declarations[name]["sha256"] for name in sorted(used)},
        "origin": origin or {},
    }
    document["version"] = hashlib.sha256(
        json.dumps(document, sort_keys=True, allow_nan=False).encode()
    ).hexdigest()[:16]
    return document


def load_overlay(path, locale, directory=None):
    try:
        document = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
        if (
            not isinstance(document, dict)
            or document.get("schema") != SCHEMA
            or set(document)
            != {"schema", "locale", "version", "parameters", "module_sha256", "origin"}
            or document["locale"] != locale
            or not isinstance(document["version"], str)
            or not isinstance(document["module_sha256"], dict)
        ):
            raise CalibrationError("Invalid calibration overlay schema or locale")
        declarations = catalog(document["module_sha256"], directory)
        validate_values(document["parameters"], declarations)
        if {k.rpartition(".")[0] for k in document["parameters"]} != set(declarations):
            raise CalibrationError("Overlay module hashes do not match its parameters")
        for name, item in declarations.items():
            if document["module_sha256"][name] != item["sha256"]:
                raise CalibrationError("Calibration module changed: " + name)
            if name != "lifecycle":
                patch_definition(name, item["definition"], document["parameters"])
        return document, declarations
    except (OSError, yaml.YAMLError, TypeError) as error:
        raise CalibrationError("Invalid calibration overlay: " + str(error)) from error


def prepare_overlay(config, locale):
    path = config.get("generate.calibration.overlay")
    if not path and getattr(locale, "calibration_overlay_file", None):
        path = locale.data_path(locale.calibration_overlay_file)
        if path is None:
            raise CalibrationError("Missing declared locale calibration overlay")
        config.set("generate.calibration.overlay", str(path))
    if not path:
        return {}
    if config.get("generate.module_patches"):
        raise CalibrationError("Calibration overlays cannot be combined with module state patches")
    document, declarations = load_overlay(
        path, locale.code, config.get("generate.modules.directory")
    )
    for name, value in document["parameters"].items():
        module, _, parameter = name.rpartition(".")
        spec = declarations[module]["parameters"][parameter]
        if spec["mode"] == "config":
            config.set(spec["config_key"], value)
    return document["parameters"]
