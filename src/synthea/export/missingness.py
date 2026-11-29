"""Run-level truth and coverage for declared missingness scenarios."""

import json
import os
from collections import Counter

from synthea.export.dataset_manifest import encoded, inventory
from synthea.world.missingness import load_rules


class MissingnessWriter:
    def __init__(self, config, base_dir, locale):
        self.config, self.base_dir = config, base_dir
        self.rules, self.sources = load_rules(config, locale)
        self.directory = base_dir / "truth" / "missingness"
        if config.get_bool("exporter.csv.append_mode", False):
            raise ValueError("Missingness requires a new dataset; CSV append mode is unsupported")

    def preflight(self):
        # A previous unmasked bundle or CSV must not survive alongside masked
        # output. Parent-only preflight runs before invalidating any manifest.
        if (self.base_dir / "truth").is_symlink():
            raise ValueError("Missingness truth output must not follow a symlink")
        for name in ("fhir", "csv", "json", "notes", "truth/missingness"):
            path = self.base_dir / name
            if path.is_symlink() or (path.exists() and any(p.is_file() for p in path.rglob("*"))):
                raise ValueError(
                    "Missingness requires a new output directory; existing data in " + name
                )

    def write(self, stage):
        self.directory.mkdir(parents=True, exist_ok=True)
        totals, counts = Counter(), {r["id"]: Counter() for r in self.rules}
        temporary = stage / "missingness.ndjson"
        with temporary.open("w", encoding="utf-8", newline="\n") as stream:
            for path in sorted(stage.glob("*.json")):
                data = json.loads(path.read_text(encoding="utf-8"))
                if "missingness_summary" not in data:
                    continue
                totals["patients"] += 1
                summary = data["missingness_summary"]
                for key in ("original_observations", "removed_observations"):
                    totals[key] += summary[key]
                for rule, values in summary["rules"].items():
                    counts[rule].update(values)
                for row in data["missingness_truth"]:
                    stream.write(
                        json.dumps(row, sort_keys=True, ensure_ascii=False, allow_nan=False) + "\n"
                    )
        os.replace(temporary, self.directory / "observations.ndjson")
        manifest = {
            "schema": "tietai.missingness-manifest/v1",
            "enabled": True,
            "scope": "Observation documentation only; disease state and latent vital signs remain simulated.",
            "truth_scope": "Removed observations only; not the full latent-state truth export (#62).",
            "seed": int(self.config.get("generate.missingness.seed", 0)),
            "rule_sources": self.sources,
            **{
                key: totals[key]
                for key in ("patients", "original_observations", "removed_observations")
            },
            "rules": [
                {
                    **r,
                    "eligible": counts[r["id"]]["eligible"],
                    "removed": counts[r["id"]]["removed"],
                    "observed_rate": (
                        counts[r["id"]]["removed"] / counts[r["id"]]["eligible"]
                        if counts[r["id"]]["eligible"]
                        else None
                    ),
                }
                for r in self.rules
            ],
            "outputs": inventory(self.directory),
        }
        temporary = stage / "missingness-manifest.tmp"
        temporary.write_text(encoded(manifest), encoding="utf-8")
        os.replace(temporary, self.directory / "manifest.json")
