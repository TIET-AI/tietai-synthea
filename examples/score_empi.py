"""Score EMPI cluster predictions against dirty/linkage.csv without pair expansion.

Usage: python examples/score_empi.py output/dirty/linkage.csv predictions.csv
Predictions must contain exactly one record_id,cluster_id row per Patient.
"""

import argparse
import csv
import json
from collections import Counter
from pathlib import Path


def score(linkage, predictions):
    truth = {}
    with Path(linkage).open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"resource_type", "record_id", "true_patient_id"} <= set(reader.fieldnames or []):
            raise ValueError("Linkage CSV is missing required columns")
        for row in reader:
            if row["resource_type"] != "Patient":
                continue
            if not row["record_id"] or row["record_id"] in truth or not row["true_patient_id"]:
                raise ValueError("Linkage requires unique Patient records and nonempty truth IDs")
            truth[row["record_id"]] = row["true_patient_id"]
    predicted = {}
    with Path(predictions).open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream)
        if not {"record_id", "cluster_id"} <= set(reader.fieldnames or []):
            raise ValueError("Predictions CSV is missing required columns")
        for row in reader:
            if not row["record_id"] or row["record_id"] in predicted or not row["cluster_id"]:
                raise ValueError("Predictions require unique record IDs and nonempty cluster IDs")
            predicted[row["record_id"]] = row["cluster_id"]
    if set(truth) != set(predicted):
        raise ValueError("Predictions must cover exactly the Patient record IDs in linkage.csv")

    def pairs(counts):
        return sum(n * (n - 1) // 2 for n in counts.values())

    true_pairs = pairs(Counter(truth.values()))
    predicted_pairs = pairs(Counter(predicted.values()))
    true_positive = pairs(Counter((truth[key], predicted[key]) for key in truth))
    precision = true_positive / predicted_pairs if predicted_pairs else 1.0
    recall = true_positive / true_pairs if true_pairs else 1.0
    return {
        "records": len(truth),
        "true_pairs": true_pairs,
        "predicted_pairs": predicted_pairs,
        "true_positive_pairs": true_positive,
        "false_positive_pairs": predicted_pairs - true_positive,
        "false_negative_pairs": true_pairs - true_positive,
        "precision": precision,
        "recall": recall,
        "f1": 2 * precision * recall / (precision + recall) if precision + recall else 0.0,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("linkage")
    parser.add_argument("predictions")
    args = parser.parse_args()
    try:
        print(json.dumps(score(args.linkage, args.predictions), indent=2, sort_keys=True))
    except (OSError, KeyError, ValueError) as error:
        parser.error(str(error))
