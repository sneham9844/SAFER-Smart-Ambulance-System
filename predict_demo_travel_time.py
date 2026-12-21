import os
from pathlib import Path

import joblib
import numpy as np


DEMO_MODEL_PATH = Path(__file__).resolve().parent / "models" / "travel_time_demo_model.joblib"


def predict_demo_travel_time(road_distance_meters, estimated_travel_seconds, straight_line_km):
    """Predict travel time using only the saved synthetic demo model."""
    if not DEMO_MODEL_PATH.is_file():
        raise FileNotFoundError(
            "Demo model not found. Run train_demo_travel_time_model.py first."
        )

    values = (road_distance_meters, estimated_travel_seconds, straight_line_km)
    if any(isinstance(value, bool) or not isinstance(value, (int, float)) for value in values):
        raise ValueError("All route features must be numeric.")
    if any(not np.isfinite(value) or value <= 0 for value in values):
        raise ValueError("All route features must be finite and greater than zero.")

    artifact = joblib.load(os.fspath(DEMO_MODEL_PATH))
    if artifact.get("trainingPopulation") != "prototype-synthetic":
        raise ValueError("The loaded model is not the SAFER synthetic demo model.")
    if artifact.get("isRealWorldData") is not False:
        raise ValueError("The loaded model is not explicitly marked as synthetic.")

    feature_names = artifact["featureNames"]
    feature_rows = np.asarray([[
        road_distance_meters,
        estimated_travel_seconds,
        straight_line_km,
    ]], dtype=float)
    predicted_seconds = float(artifact["model"].predict(feature_rows)[0])
    return max(predicted_seconds, 0.0), feature_names


def main():
    predicted, feature_names = predict_demo_travel_time(
        road_distance_meters=3000,
        estimated_travel_seconds=240,
        straight_line_km=2.1,
    )
    print("PROTOTYPE SYNTHETIC PREDICTION")
    print(f"Features: {', '.join(feature_names)}")
    print(f"Predicted synthetic travel time: {predicted:.2f} seconds")
    print("This prediction is for demonstration only and is not real-world accurate.")


if __name__ == "__main__":
    main()
