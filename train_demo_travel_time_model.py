import os
from datetime import datetime, timezone
from pathlib import Path

import joblib
import numpy as np
from sklearn.ensemble import RandomForestRegressor
from sklearn.metrics import mean_absolute_error, r2_score
from sklearn.model_selection import train_test_split


FEATURE_NAMES = (
    "roadDistanceMeters",
    "estimatedTravelSeconds",
    "straightLineKm",
)
DEMO_MODEL_PATH = Path(__file__).resolve().parent / "models" / "travel_time_demo_model.joblib"
GENUINE_MODEL_PATH = Path(__file__).resolve().parent / "models" / "travel_time_model.joblib"


def generate_synthetic_records(record_count=500):
    """Create clearly synthetic pickup records and synthetic travel durations."""
    if record_count < 100:
        raise ValueError("The prototype dataset must contain at least 100 records.")

    random = np.random.default_rng(42)

    road_distance_meters = random.uniform(500, 15000, record_count)
    straight_line_km = road_distance_meters / 1000 * random.uniform(0.55, 0.85, record_count)
    estimated_travel_seconds = road_distance_meters / random.uniform(8, 18, record_count)

    # A deterministic relationship with small synthetic variation.
    actual_duration = (
        road_distance_meters / random.uniform(7, 14, record_count)
        + straight_line_km * 22
        + estimated_travel_seconds * 0.18
        + random.normal(0, 35, record_count)
    )
    actual_duration = np.maximum(actual_duration, 60)

    feature_rows = np.column_stack((
        road_distance_meters,
        estimated_travel_seconds,
        straight_line_km,
    ))
    return feature_rows, actual_duration


def train_demo_model():
    if DEMO_MODEL_PATH.resolve() == GENUINE_MODEL_PATH.resolve():
        raise RuntimeError("The demo model path must not overwrite the genuine model.")

    feature_rows, targets = generate_synthetic_records()
    x_train, x_test, y_train, y_test = train_test_split(
        feature_rows,
        targets,
        test_size=0.20,
        random_state=42,
    )

    model = RandomForestRegressor(
        n_estimators=200,
        random_state=42,
        n_jobs=-1,
    )
    model.fit(x_train, y_train)

    predictions = model.predict(x_test)
    metrics = {
        "maeSeconds": float(mean_absolute_error(y_test, predictions)),
        "r2": float(r2_score(y_test, predictions)),
    }

    DEMO_MODEL_PATH.parent.mkdir(parents=True, exist_ok=True)
    artifact = {
        "model": model,
        "featureNames": FEATURE_NAMES,
        "trainingPopulation": "prototype-synthetic",
        "isRealWorldData": False,
        "syntheticData": True,
        "metrics": metrics,
        "trainingRecords": len(y_train),
        "testRecords": len(y_test),
        "trainedAt": datetime.now(timezone.utc).isoformat(),
    }
    joblib.dump(artifact, os.fspath(DEMO_MODEL_PATH))

    return {
        "modelPath": os.fspath(DEMO_MODEL_PATH),
        "trainingRecords": len(y_train),
        "testRecords": len(y_test),
        "metrics": metrics,
    }


def main():
    print("=" * 64)
    print("SAFER PROTOTYPE DEMONSTRATION TRAVEL-TIME MODEL")
    print("=" * 64)
    print("All training records are SYNTHETIC.")
    print("isRealWorldData = false")
    print("This evaluation does not represent real-world accuracy.")

    result = train_demo_model()
    print(f"Training records: {result['trainingRecords']}")
    print(f"Testing records:  {result['testRecords']}")
    print(f"MAE:              {result['metrics']['maeSeconds']:.2f} seconds")
    print(f"R2:               {result['metrics']['r2']:.4f}")
    print(f"Demo model saved: {DEMO_MODEL_PATH}")
    print("The genuine travel-time model was not read or overwritten.")
    print("=" * 64)


if __name__ == "__main__":
    main()
