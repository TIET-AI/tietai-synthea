"""Seeded Gaussian-process Bayesian optimization of population discrepancies.

An engineering optimizer, not a posterior estimate or a clinical certification.
Targets, parameter bounds and sample/coverage requirements remain fixed.
"""

import copy
import hashlib
import io
import json
import tempfile
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stdout
from pathlib import Path

import numpy as np
from scipy.linalg import cho_factor, cho_solve
from scipy.special import ndtr

from synthea.engine.calibration_parameters import (
    CalibrationError,
    catalog,
    load_overlay,
    make_overlay,
    module_path,
    validate_values,
)
from synthea.export.targets import ReferenceTargets, load_reference


def encoded(value):
    return json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + "\n"


def propose(points, losses, rng):
    """Expected improvement on a bounded candidate pool with local exploration."""
    x = np.asarray(points, dtype=float)
    y = np.asarray(losses, dtype=float)
    d = x.shape[1]
    pool = rng.uniform(0, 1, size=(1024, d))
    best = x[int(np.argmin(y))]
    pool = np.vstack([pool, np.clip(best + rng.normal(0, 0.12, (512, d)), 0, 1)])
    # Never waste a simulation on an already evaluated point.
    keep = np.min(np.sum((pool[:, None, :] - x[None, :, :]) ** 2, axis=2), axis=1) > 1e-12
    pool = pool[keep]
    if len(x) < max(4, 2 * d):
        # Maximin initial design after the user-supplied starting point.
        distance = np.min(np.sum((pool[:, None, :] - x[None, :, :]) ** 2, axis=2), axis=1)
        return pool[int(np.argmax(distance))]
    scale = max(float(np.std(y)), 1e-6)
    centered = (y - np.mean(y)) / scale

    def kernel(a, b):
        return np.exp(-0.5 * np.sum(((a[:, None, :] - b[None, :, :]) / 0.3) ** 2, axis=2))

    factor = cho_factor(kernel(x, x) + np.eye(len(x)) * 1e-6, lower=True)
    cross = kernel(x, pool)
    mean = cross.T @ cho_solve(factor, centered)
    variance = np.maximum(1e-12, 1 - np.sum(cross * cho_solve(factor, cross), axis=0))
    sigma = np.sqrt(variance)
    improvement = np.min(centered) - mean - 0.01
    z = improvement / sigma
    acquisition = improvement * ndtr(z) + sigma * np.exp(-0.5 * z**2) / np.sqrt(2 * np.pi)
    if len(x) % 3 == 0:
        return pool[int(np.argmin(mean))]
    return pool[int(np.argmax(acquisition))]


_generator = _reference = None


def _initialize_evaluation(options, config, targets):
    global _generator, _reference
    from synthea.engine.generator import Generator

    with redirect_stdout(io.StringIO()):
        _generator = Generator(options, config)
    _reference = ReferenceTargets(targets, "calibration")


def _sample(index):
    person = _generator.generate_person(index)
    if person is None:
        raise CalibrationError("Calibration rejected a patient; fix the generation recipe")
    return _reference.sample(person, _generator.options.resolved_end_date)


def evaluate(options, config, targets):
    reference = ReferenceTargets(targets, "calibration")
    # map preserves patient index order, hence floating-point aggregation order.
    if options.threads > 1:
        with ProcessPoolExecutor(
            max_workers=options.threads,
            initializer=_initialize_evaluation,
            initargs=(options, config, targets),
        ) as pool:
            for sample in pool.map(
                _sample,
                range(options.population_size),
                chunksize=max(1, options.population_size // (options.threads * 4)),
            ):
                reference.add(sample)
    else:
        _initialize_evaluation(options, config, targets)
        for index in range(options.population_size):
            reference.add(_sample(index))
    return reference.result()


def discrepancies(rows):
    distances = []
    for row in rows:
        if row["status"] == "insufficient_data" or row["observed"] is None:
            return None
        margin = row["upper"] - row["expected"]
        if margin <= 0:
            raise CalibrationError("Calibration requires positive target tolerances")
        distances.append(abs(row["observed"] - row["expected"]) / margin)
    return distances


def calibrate(
    targets,
    modules,
    output,
    options,
    config,
    *,
    evaluations=40,
    parameters=None,
    initial_overlay=None,
    validation_seed=None,
    validation_population=None,
    progress=None,
):
    """Fit bounded parameters, then assess a seed never used by the optimizer."""
    from synthea.helpers.rng import resolve_seed
    from synthea import __version__

    if options.seed is None or evaluations < 1 or options.population_size < 1:
        raise CalibrationError(
            "Calibration requires a seed and positive population/evaluation budgets"
        )
    if (
        not 0 <= options.min_age <= options.max_age <= 149
        or options.threads < 1
        or (validation_population is not None and validation_population < 1)
    ):
        raise CalibrationError("Invalid calibration cohort options")
    locale = options.locale or config.get("generate.locale") or "us"
    document, target_sha = load_reference(targets)
    if document["locale"] != locale:
        raise CalibrationError("Calibration target locale does not match the requested population")
    for t in document["targets"]:
        if t["tolerance"]["value"] <= 0 or (
            t["tolerance"]["type"] == "relative" and t["value"] == 0
        ):
            raise CalibrationError("Calibration requires positive target tolerances")
    modules = list(dict.fromkeys(modules))
    if "diabetes" in modules:
        modules.remove("diabetes")
        modules += ["metabolic_syndrome_disease", "metabolic_syndrome_care"]
    directory = config.get("generate.modules.directory")
    declared = []
    for name in modules:
        if name == "lifecycle":
            declared.append(name)
        else:
            try:
                definition = json.loads(module_path(name, directory).read_text(encoding="utf-8"))
            except (OSError, ValueError) as error:
                raise CalibrationError("Unknown simulation module: " + name) from error
            if definition.get("calibration"):
                declared.append(name)
    declarations = catalog(declared, directory)
    baseline = {
        m + "." + p: s["initial"]
        for m, item in declarations.items()
        for p, s in item["parameters"].items()
    }
    if initial_overlay:
        initial, _ = load_overlay(initial_overlay, locale, directory)
        if set(initial["parameters"]) - set(baseline):
            raise CalibrationError("Initial overlay contains parameters outside selected modules")
        baseline.update(initial["parameters"])
    names = sorted(parameters or baseline)
    if not names or len(names) != len(set(names)) or set(names) - set(baseline):
        raise CalibrationError("Select declared parameters from the requested modules")
    validate_values(baseline, declarations)
    bounds = np.asarray(
        [
            declarations[n.rpartition(".")[0]]["parameters"][n.rpartition(".")[2]]["bounds"]
            for n in names
        ]
    )
    low, span = bounds[:, 0], bounds[:, 1] - bounds[:, 0]
    initial = (np.array([baseline[n] for n in names]) - low) / span
    validation_seed = (
        validation_seed
        if validation_seed is not None
        else resolve_seed(options.seed, 0, "calibration-validation")
    )
    if validation_seed == options.seed:
        raise CalibrationError("Validation seed must differ from the fitting seed")
    output = Path(output)
    if output.exists() and any(output.iterdir()):
        raise CalibrationError("Calibration output directory must be empty")
    output.mkdir(parents=True, exist_ok=True)
    recipe = {
        "seed": options.seed,
        "validation_seed": validation_seed,
        "population": options.population_size,
        "validation_population": validation_population or options.population_size,
        "reference_date": options.resolved_end_date.isoformat(),
        "age": [options.min_age, options.max_age],
        "locale": locale,
        "modules": sorted(modules),
        "target_sha256": target_sha,
        "engine_version": __version__,
        "parameters": names,
        "evaluation_budget": evaluations,
        "gender": options.gender,
        "state": options.state,
        "city": options.city,
    }
    from synthea import locale as locale_registry
    from synthea.export.dataset_manifest import fingerprints, inventory, SECRET
    import scipy

    provenance = fingerprints(locale_registry.get(locale), config)
    recipe["provenance_sha256"] = hashlib.sha256(encoded(provenance).encode()).hexdigest()
    recipe["numpy_version"] = np.__version__
    recipe["scipy_version"] = scipy.__version__
    recipe["module_sha256"] = {n: d["sha256"] for n, d in declarations.items()}
    recipe["custom_modules"] = inventory(directory) if directory else None
    recipe["simulation_settings"] = {
        k: v
        for k, v in sorted(config.settings.items())
        if k.startswith(("generate.", "calibration.", "lifecycle."))
        and k not in {"generate.modules.directory", "generate.calibration.overlay"}
        and not SECRET.search(k)
    }
    report = {
        "schema": "tietai.calibration-report/v1",
        "recipe": recipe,
        "method": "Gaussian-process Bayesian optimization with expected improvement",
        "scope": "Seeded simulation fit and independent-seed validation; not clinical certification or a parameter posterior.",
        "history": [],
        "status": "running",
    }
    (output / "targets.yml").write_bytes(Path(targets).read_bytes())

    def save():
        (output / "report.json").write_text(encoded(report), encoding="utf-8")

    def checked_evaluate(cohort_options, cohort_settings):
        try:
            return evaluate(cohort_options, cohort_settings, targets)
        except Exception as error:
            report.update(status="simulation_error", reason=str(error))
            save()
            raise CalibrationError("Calibration simulation failed: " + str(error)) from error

    rng = np.random.RandomState(options.seed % (2**32))
    points, losses = [], []
    best_values = dict(baseline)
    best_loss = float("inf")
    best_rows = None
    with tempfile.TemporaryDirectory(prefix="synthea-calibration-") as temporary:
        settings = copy.deepcopy(config)
        # Evaluation never exports patients, injects corruption, or contacts services.
        for key in list(settings.settings):
            if key.startswith("exporter.") and (
                key.endswith(".export") or key.endswith(".enabled")
            ):
                settings.set(key, False)
        for key in (
            "exporter.report.targets",
            "exporter.fhir.server_url",
            "generate.module_patches",
        ):
            if settings.get(key):
                raise CalibrationError("Remove incompatible calibration setting: " + key)
        settings.set("exporter.report.export", False)
        settings.set("exporter.baseDirectory", str(Path(temporary) / "evaluation"))
        settings.set("generate.clinical_notes", False)
        settings.set("generate.fail_on_module_error", True)
        settings.set("generate.modules.enabled", ",".join(modules))
        overlay_path = Path(temporary) / "candidate.json"
        settings.set("generate.calibration.overlay", str(overlay_path))
        for iteration in range(evaluations):
            point = initial if iteration == 0 else propose(points, losses, rng)
            values = dict(baseline)
            values.update(
                {name: float(round(value, 10)) for name, value in zip(names, low + point * span)}
            )
            overlay_path.write_text(
                encoded(make_overlay(locale, values, declarations)), encoding="utf-8"
            )
            rows = checked_evaluate(copy.deepcopy(options), copy.deepcopy(settings))
            distances = discrepancies(rows)
            if distances is None:
                report.update(
                    status="insufficient_data",
                    failed_evaluation=rows,
                    reason="Increase the cohort or select adequately covered measurements; tolerances were not changed.",
                )
                save()
                return report
            loss = float(np.mean(np.square(distances)))
            points.append(point)
            losses.append(loss)
            report["history"].append(
                {"evaluation": iteration, "parameters": values, "distance": loss, "targets": rows}
            )
            if iteration == 0:
                report["before"] = rows
            rank = (not all(row["passed"] for row in rows), loss)
            previous_rank = (
                (not all(row["passed"] for row in best_rows), best_loss)
                if best_rows
                else (True, float("inf"))
            )
            if rank < previous_rank:
                best_loss, best_values, best_rows = loss, values, rows
            if progress:
                progress(iteration + 1, loss, max(distances))
            save()
            # Aim inside the acceptance interval, not just across its boundary.
            # The holdout remains unseen until search ends.
            if max(distances) <= 0.5:
                best_loss, best_values, best_rows = loss, values, rows
                break
        overlay_path.write_text(
            encoded(make_overlay(locale, best_values, declarations)), encoding="utf-8"
        )
        validation_options = copy.deepcopy(options)
        validation_options.seed = validation_seed
        validation_options.population_size = validation_population or options.population_size
        validation = checked_evaluate(validation_options, copy.deepcopy(settings))
    fit_passed = all(r["passed"] for r in best_rows)
    validated = all(r["passed"] for r in validation)
    report.update(
        after=best_rows,
        validation=validation,
        parameters=best_values,
        fit_passed=fit_passed,
        validation_passed=validated,
        status="converged" if fit_passed and validated else "not_converged",
    )
    origin = dict(
        recipe, fit_passed=fit_passed, validation_passed=validated, status=report["status"]
    )
    overlay = make_overlay(locale, best_values, declarations, origin)
    (output / "overlay.yml").write_text(encoded(overlay), encoding="utf-8")
    report["overlay_sha256"] = hashlib.sha256((output / "overlay.yml").read_bytes()).hexdigest()
    save()
    return report
