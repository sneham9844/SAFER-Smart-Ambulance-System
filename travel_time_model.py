import math
import os
import pickle
from datetime import datetime, timezone
from pathlib import Path


MIN_TRAINING_RECORDS = 30
MAX_TRAVEL_SECONDS = 24 * 60 * 60
TRAINING_POPULATION = "genuine-driver-only"
FEATURE_NAMES = (
    "roadDistanceMeters",
    "estimatedTravelSeconds",
    "straightLineKm",
)
MODEL_PATH = Path(__file__).resolve().parent / "models" / "travel_time_model.joblib"


class TravelTimeModelError(RuntimeError):
    pass


def _parse_utc_datetime(value):
    if isinstance(value, datetime):
        if value.tzinfo is None:
            # PyMongo decodes BSON UTC dates as naive datetimes by default.
            return value.replace(tzinfo=timezone.utc)
        return value.astimezone(timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return None
    return parsed.astimezone(timezone.utc)


def _finite_nonnegative_number(value):
    if isinstance(value, bool):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError, OverflowError):
        return None
    if not math.isfinite(number) or number < 0:
        return None
    return number


def _features_for_record(record):
    if not isinstance(record, dict):
        return None

    road_distance = _finite_nonnegative_number(record.get("roadDistanceMeters"))
    osrm_duration = _finite_nonnegative_number(record.get("estimatedTravelSeconds"))
    straight_line = _finite_nonnegative_number(record.get("straightLineKm"))
    if (
        road_distance is None
        or osrm_duration is None
        or straight_line is None
        or road_distance <= 0
        or osrm_duration <= 0
        or straight_line <= 0
    ):
        return None

    return {
        "roadDistanceMeters": road_distance,
        "estimatedTravelSeconds": osrm_duration,
        "straightLineKm": straight_line,
    }


def _is_completed_pickup(record):
    status = str(record.get("status", "")).strip().casefold()
    if status in {"picked up", "patient picked up"}:
        return True
    return status == "completed" and record.get("arrivalConfirmed") is True


def extract_training_example(record):
    if not isinstance(record, dict):
        return None
    pickup_source = str(record.get("pickupSource", "")).strip().casefold()
    if (
        pickup_source.endswith("-simulation")
        or record.get("pickupSimulationId") is not None
        or record.get("simulationEnRouteAt") is not None
        or record.get("simulationArrivedAt") is not None
    ):
        return None
    if not _is_completed_pickup(record):
        return None

    en_route_time = _parse_utc_datetime(record.get("enRouteAt"))
    arrived_time = _parse_utc_datetime(record.get("arrivedAt"))
    if en_route_time is None or arrived_time is None:
        return None

    actual_duration = (arrived_time - en_route_time).total_seconds()
    if (
        not math.isfinite(actual_duration)
        or actual_duration <= 0
        or actual_duration > MAX_TRAVEL_SECONDS
    ):
        return None

    features = _features_for_record(record)
    if features is None:
        return None
    return features, actual_duration


def eligible_training_examples(records):
    examples = []
    for record in records:
        example = extract_training_example(record)
        if example is not None:
            examples.append(example)
    return examples


def train_and_save_model(records, model_path=MODEL_PATH):
    examples = eligible_training_examples(records)
    eligible_count = len(examples)
    if eligible_count < MIN_TRAINING_RECORDS:
        return {
            "trained": False,
            "eligibleRecords": eligible_count,
            "requiredRecords": MIN_TRAINING_RECORDS,
            "reason": (
                "Not enough valid completed pickup records to train; "
                "no model was saved."
            ),
        }

    try:
        import joblib
        import numpy as np
        from sklearn.ensemble import RandomForestRegressor
        from sklearn.metrics import mean_absolute_error, r2_score
        from sklearn.model_selection import train_test_split
    except ImportError as exc:
        raise TravelTimeModelError(
            "Install the project dependencies before training the model."
        ) from exc

    feature_rows = [
        [example[0][name] for name in FEATURE_NAMES]
        for example in examples
    ]
    targets = [example[1] for example in examples]
    feature_matrix = np.asarray(feature_rows, dtype=float)
    target_values = np.asarray(targets, dtype=float)
    x_train, x_test, y_train, y_test = train_test_split(
        feature_matrix,
        target_values,
        test_size=0.2,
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
        "r2": float(r2_score(y_test, predictions)) if len(y_test) >= 2 else None,
    }

    path = Path(model_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    artifact = {
        "model": model,
        "featureNames": FEATURE_NAMES,
        "trainingPopulation": TRAINING_POPULATION,
        "metrics": metrics,
        "trainingRecords": len(y_train),
        "testRecords": len(y_test),
        "trainedAt": datetime.now(timezone.utc).isoformat(),
    }
    joblib.dump(artifact, os.fspath(path))
    return {
        "trained": True,
        "eligibleRecords": eligible_count,
        "trainingRecords": len(y_train),
        "testRecords": len(y_test),
        "metrics": metrics,
        "modelPath": os.fspath(path),
    }


def predict_travel_time(record, model_path=MODEL_PATH):
    path = Path(model_path)
    if not path.is_file():
        return {
            "available": False,
            "status": "unavailable",
            "reason": (
                "No trained model is available. Training requires at least "
                f"{MIN_TRAINING_RECORDS} valid completed pickup records."
            ),
        }

    features = _features_for_record(record)
    if features is None:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "Required route inputs are missing or invalid.",
        }

    try:
        import joblib
        import numpy as np
    except ImportError as exc:
        raise TravelTimeModelError(
            "Install the project dependencies before loading the model."
        ) from exc

    try:
        artifact = joblib.load(os.fspath(path))
    except (
        EOFError,
        ImportError,
        KeyError,
        OSError,
        pickle.UnpicklingError,
        ValueError,
    ) as exc:
        raise TravelTimeModelError("The saved travel-time model could not be loaded.") from exc

    if (
        not isinstance(artifact, dict)
        or tuple(artifact.get("featureNames", ())) != FEATURE_NAMES
        or artifact.get("trainingPopulation") != TRAINING_POPULATION
    ):
        raise TravelTimeModelError(
            "The saved travel-time model uses an incompatible feature schema "
            "or training population."
        )
    model = artifact.get("model")
    if model is None:
        raise TravelTimeModelError("The saved travel-time model is invalid.")

    try:
        row = np.asarray([[features[name] for name in FEATURE_NAMES]], dtype=float)
        prediction = float(model.predict(row)[0])
    except (TypeError, ValueError, IndexError, AttributeError) as exc:
        raise TravelTimeModelError("The saved travel-time model could not predict this route.") from exc

    if not math.isfinite(prediction) or prediction < 0:
        return {
            "available": False,
            "status": "unavailable",
            "reason": "The model returned an invalid prediction.",
        }

    return {
        "available": True,
        "status": "available",
        "predictedTravelSeconds": prediction,
        "trainingPopulation": artifact["trainingPopulation"],
        "metrics": artifact.get("metrics"),
        "trainingRecords": artifact.get("trainingRecords"),
    }
