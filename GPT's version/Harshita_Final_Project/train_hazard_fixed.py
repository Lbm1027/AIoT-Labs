
"""
Hazard classifier: real-only baseline vs synthetic-augmented model.

Required files in the same folder:
    data.jsonl
    ev_0022_synthetic.jsonl
    ev_0023_synthetic.jsonl
    ev_0024_synthetic.jsonl

Run:
    python3 -u train_hazard_fixed.py

The original real data is split by session into approximately:
    75% real training data
    25% real-only final test data

Synthetic records are added ONLY to training.
"""

import argparse
import hashlib
import json
import re
from pathlib import Path

import joblib
import numpy as np
import pandas as pd
from sklearn.ensemble import RandomForestClassifier
from sklearn.impute import SimpleImputer
from sklearn.metrics import accuracy_score, classification_report, confusion_matrix
from sklearn.model_selection import GroupShuffleSplit
from sklearn.pipeline import Pipeline


EVENT_TO_CLASS = {
    9: "wall",
    13: "stationary_obstacle",
    15: "stationary_obstacle",
    19: "stationary_obstacle",
    20: "stationary_obstacle",
    22: "moving_obstacle",
    23: "moving_obstacle",
    24: "moving_obstacle",
    28: "noise",
    29: "noise",
    30: "noise",
}

SYNTHETIC_FILES = {
    "ev_0022_synthetic.jsonl": "moving_obstacle",
    "ev_0023_synthetic.jsonl": "moving_obstacle",
    "ev_0024_synthetic.jsonl": "moving_obstacle",
    "ev_0028_synthetic.jsonl": "noise",
}

CLASS_ORDER = [
    "wall",
    "stationary_obstacle",
    "moving_obstacle",
    "noise",
]

SENSORS = ("R_mm", "L_mm", "C_mm", "tilt")


def event_id_from_session(session):
    match = re.search(r"ev0*(\d+)", str(session))
    if not match:
        raise ValueError(f"Cannot find event ID in session: {session!r}")
    return int(match.group(1))


def numeric_values(items, key):
    values = []

    for item in items:
        value = item.get(key)

        if value is None:
            continue

        try:
            value = float(value)
        except (TypeError, ValueError):
            continue

        if np.isfinite(value):
            values.append(value)

    return np.asarray(values, dtype=float)


def add_stats(features, prefix, values):
    stats = ("mean", "std", "min", "max", "first", "last", "range")

    for stat in stats:
        features[f"{prefix}_{stat}"] = np.nan

    if len(values) == 0:
        return

    features[f"{prefix}_mean"] = float(np.mean(values))
    features[f"{prefix}_std"] = float(np.std(values))
    features[f"{prefix}_min"] = float(np.min(values))
    features[f"{prefix}_max"] = float(np.max(values))
    features[f"{prefix}_first"] = float(values[0])
    features[f"{prefix}_last"] = float(values[-1])
    features[f"{prefix}_range"] = float(np.max(values) - np.min(values))


def make_features(record):
    event = record["event"]
    window = event.get("window") or []

    features = {}

    value = event.get("dist_mm")

    try:
        features["dist_mm"] = (
            float(value) if value is not None else np.nan
        )
    except (TypeError, ValueError):
        features["dist_mm"] = np.nan

    features["dropoff_flag"] = float(
        bool(event.get("dropoff", False))
    )

    for sensor in SENSORS:
        values = numeric_values(window, sensor)
        add_stats(features, sensor, values)

    direction = str(event.get("dir", "unknown"))

    for category in ("L", "C", "R"):
        features[f"dir_{category}"] = float(
            direction == category
        )

    kind = str(event.get("kind", "unknown"))

    for category in ("approach", "obstacle"):
        features[f"kind_{category}"] = float(
            kind == category
        )

    features["window_length"] = len(window)

    return features


def read_jsonl(path):
    records = []

    with path.open("r", encoding="utf-8") as file:
        for line_number, line in enumerate(file, start=1):

            if not line.strip():
                continue

            try:
                record = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(
                    f"Invalid JSON in {path.name}, line "
                    f"{line_number}: {exc}"
                )

            if not isinstance(record, dict):
                raise ValueError(
                    f"{path.name}, line {line_number}: "
                    "expected a JSON object."
                )

            # Original real-data format already has an event object.
            # Synthetic format has the event fields at the top level.
            if "event" not in record:
                record = {"event": record}

            if not isinstance(record.get("event"), dict):
                raise ValueError(
                    f"{path.name}, line {line_number}: "
                    "invalid event object."
                )

            records.append(record)

    return records


def load_real_data(path):
    records = read_jsonl(path)
    rows = []
    skipped = 0

    for index, record in enumerate(records):

        session = record.get("session")
        event_id = event_id_from_session(session)

        if event_id not in EVENT_TO_CLASS:
            skipped += 1
            continue

        rows.append({
            **make_features(record),
            "label": EVENT_TO_CLASS[event_id],
            "group": str(session),
            "source_index": index,
        })

    if not rows:
        raise RuntimeError("No labelled real records found.")

    return pd.DataFrame(rows), len(records), skipped


def load_synthetic_data(folder):
    rows = []
    counts = {}

    for filename, label in SYNTHETIC_FILES.items():

        path = folder / filename

        if not path.exists():
            raise FileNotFoundError(
                f"Missing {filename}. Put it in the same folder "
                "as train_hazard_fixed.py."
            )

        records = read_jsonl(path)

        if not records:
            raise ValueError(f"{filename} is empty.")

        for index, record in enumerate(records):

            rows.append({
                **make_features(record),
                "label": label,
                "group": f"synthetic_{filename}_{index}",
            })

        counts[filename] = len(records)

    return pd.DataFrame(rows), counts


def file_hash(path):
    digest = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def create_or_load_split(real_df, data_path, split_path, test_size, seed,
                         new_split=False):

    current_hash = file_hash(data_path)

    if split_path.exists() and not new_split:

        saved = json.loads(
            split_path.read_text(encoding="utf-8")
        )

        if saved["data_hash"] != current_hash:
            raise RuntimeError(
                "Your data.jsonl has changed since the test split "
                "was saved. To deliberately create a new split, "
                "run with --new-split."
            )

        test_indices = saved["test_indices"]

        print("Reusing saved real-only test split.")

    else:

        splitter = GroupShuffleSplit(
            n_splits=2000,
            test_size=test_size,
            random_state=seed,
        )

        all_classes = set(CLASS_ORDER)
        best_indices = None
        best_score = float("inf")

        for train_idx, test_idx in splitter.split(
            real_df,
            real_df["label"],
            groups=real_df["group"],
        ):

            train_labels = set(
                real_df.iloc[train_idx]["label"]
            )

            test_labels = set(
                real_df.iloc[test_idx]["label"]
            )

            if train_labels != all_classes:
                continue

            if test_labels != all_classes:
                continue

            test_fraction = len(test_idx) / len(real_df)
            score = abs(test_fraction - test_size)

            if score < best_score:
                best_score = score
                best_indices = (
                    real_df.iloc[test_idx]["source_index"]
                    .astype(int)
                    .tolist()
                )

        if best_indices is None:
            raise RuntimeError(
                "Could not create a session-based split with "
                "all four classes in both training and testing. "
                "We need to inspect the session grouping."
            )

        test_indices = best_indices

        saved = {
            "data_hash": current_hash,
            "test_indices": test_indices,
            "test_size": test_size,
            "seed": seed,
        }

        split_path.write_text(
            json.dumps(saved, indent=2),
            encoding="utf-8",
        )

        print(f"Created and saved test split: {split_path.name}")

    is_test = real_df["source_index"].isin(test_indices)

    real_train = real_df.loc[~is_test].copy()
    real_test = real_df.loc[is_test].copy()

    return real_train, real_test


def make_model(seed):
    return Pipeline([
        ("imputer", SimpleImputer(strategy="median")),
        ("forest", RandomForestClassifier(
            n_estimators=400,
            max_depth=5,
            min_samples_leaf=2,
            class_weight="balanced",
            random_state=seed,
        )),
    ])


def evaluate_model(name, model, X_test, y_test):

    predictions = model.predict(X_test)

    print("\n" + "=" * 65)
    print(name)
    print("=" * 65)

    print(
        f"Accuracy: {accuracy_score(y_test, predictions):.3f}"
    )

    print("\nClassification report:")

    print(classification_report(
        y_test,
        predictions,
        labels=CLASS_ORDER,
        zero_division=0,
    ))

    print("Confusion matrix:")
    print("Class order:", CLASS_ORDER)

    print(confusion_matrix(
        y_test,
        predictions,
        labels=CLASS_ORDER,
    ))


def main():

    parser = argparse.ArgumentParser()

    parser.add_argument("--data", default="data.jsonl")
    parser.add_argument("--test-size", type=float, default=0.25)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--new-split", action="store_true")

    args = parser.parse_args()

    folder = Path.cwd()
    data_path = Path(args.data)

    if not data_path.is_absolute():
        data_path = folder / data_path

    if not data_path.exists():
        raise FileNotFoundError(
            f"Cannot find real data: {data_path.resolve()}"
        )

    print("STARTING TRAINING", flush=True)

    # Load real data.
    real_df, total_records, skipped = load_real_data(data_path)

    print(f"\nReal records read: {total_records}")
    print(f"Labelled real rows: {len(real_df)}")
    print(f"Skipped rows: {skipped}")

    print("\nReal class counts:")
    print(
        real_df["label"]
        .value_counts()
        .reindex(CLASS_ORDER, fill_value=0)
        .to_string()
    )

    # Create or reuse the real-only test split.
    split_path = folder / "real_test_split.json"

    real_train, real_test = create_or_load_split(
        real_df,
        data_path,
        split_path,
        args.test_size,
        args.seed,
        args.new_split,
    )

    print(f"\nReal training examples: {len(real_train)}")
    print(f"Real final test examples: {len(real_test)}")

    print("\nReal test class counts:")
    print(
        real_test["label"]
        .value_counts()
        .reindex(CLASS_ORDER, fill_value=0)
        .to_string()
    )

    # Load synthetic records.
    synthetic_df, synthetic_counts = load_synthetic_data(folder)

    print("\nSynthetic examples loaded:")

    for filename, count in synthetic_counts.items():
        print(f"{filename}: {count}")

    print(f"Total synthetic examples: {len(synthetic_df)}")

    # Select identical feature columns for both models.
    excluded = {
        "label",
        "group",
        "source_index",
    }

    feature_columns = [
        column for column in real_df.columns
        if column not in excluded
    ]

    X_test = real_test[feature_columns]
    y_test = real_test["label"]

    # MODEL A: real data only.
    baseline = make_model(args.seed)

    baseline.fit(
        real_train[feature_columns],
        real_train["label"],
    )

    evaluate_model(
        "MODEL A: REAL DATA ONLY",
        baseline,
        X_test,
        y_test,
    )

    # MODEL B: real training data plus synthetic data.
    augmented_train = pd.concat(
        [real_train, synthetic_df],
        ignore_index=True,
    )

    augmented = make_model(args.seed)

    augmented.fit(
        augmented_train[feature_columns],
        augmented_train["label"],
    )

    evaluate_model(
        "MODEL B: REAL + SYNTHETIC DATA",
        augmented,
        X_test,
        y_test,
    )

    # Save both models.
    joblib.dump(
        {
            "model": baseline,
            "feature_columns": feature_columns,
            "classes": CLASS_ORDER,
        },
        folder / "hazard_model_real_only.joblib",
    )

    joblib.dump(
        {
            "model": augmented,
            "feature_columns": feature_columns,
            "classes": CLASS_ORDER,
        },
        folder / "hazard_model_augmented.joblib",
    )

    print("\n" + "=" * 65)
    print("TRAINING FINISHED")
    print("=" * 65)

    print("Saved real-only model: hazard_model_real_only.joblib")
    print("Saved augmented model: hazard_model_augmented.joblib")
    print("Saved test split: real_test_split.json")

    print(
        "\nIMPORTANT: The test set contains real data only. "
        "Synthetic examples were used for training only. "
        "This model is experimental and is not safety-certified.",
        flush=True,
    )


if __name__ == "__main__":
    main()
