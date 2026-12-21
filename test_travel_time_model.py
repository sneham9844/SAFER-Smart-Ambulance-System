import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

from bson import BSON

from travel_time_model import (
    FEATURE_NAMES,
    MIN_TRAINING_RECORDS,
    extract_training_example,
    predict_travel_time,
    train_and_save_model,
)


class TravelTimeModelTests(unittest.TestCase):
    def setUp(self):
        self.record = {
            "enRouteAt": "2026-03-04T12:00:00+00:00",
            "arrivedAt": "2026-03-04T12:04:00+00:00",
            "roadDistanceMeters": 1200,
            "straightLineKm": 1.1,
            "estimatedTravelSeconds": 999,
            "emergencyType": "Medical",
            "status": "Picked Up",
        }

    def test_actual_target_uses_driver_timestamps_not_osrm_estimate(self):
        example = extract_training_example(self.record)

        self.assertIsNotNone(example)
        features, target = example
        self.assertEqual(target, 240)
        self.assertEqual(tuple(features), FEATURE_NAMES)
        self.assertEqual(
            [features[name] for name in FEATURE_NAMES],
            [1200, 999, 1.1],
        )

    def test_bson_datetime_values_produce_a_positive_seconds_duration(self):
        encoded_record = BSON.encode({
            **self.record,
            "enRouteAt": datetime(2026, 3, 4, 12, 0, tzinfo=timezone.utc),
            "arrivedAt": datetime(2026, 3, 4, 12, 4, tzinfo=timezone.utc),
        })
        record = BSON(encoded_record).decode()

        example = extract_training_example(record)

        self.assertIsNotNone(example)
        self.assertEqual(example[1], 240)
        self.assertIsInstance(record["enRouteAt"], datetime)
        self.assertIsInstance(record["arrivedAt"], datetime)

    def test_only_completed_pickups_are_eligible_training_records(self):
        self.assertIsNone(extract_training_example({
            **self.record,
            "status": "Arrived",
        }))
        self.assertIsNone(extract_training_example({
            **self.record,
            "status": "Completed",
        }))
        completed_assignment = extract_training_example({
            **self.record,
            "status": "Completed",
            "arrivalConfirmed": True,
        })
        self.assertIsNotNone(completed_assignment)

    def test_admin_simulation_pickups_are_excluded_from_training(self):
        simulation_records = (
            {**self.record, "pickupSource": "admin-simulation"},
            {**self.record, "pickupSource": "driver-simulation"},
            {**self.record, "pickupSimulationId": "simulation-123"},
            {
                **self.record,
                "simulationEnRouteAt": datetime(2026, 3, 4, 12, 0, tzinfo=timezone.utc),
            },
            {
                **self.record,
                "simulationArrivedAt": datetime(2026, 3, 4, 12, 4, tzinfo=timezone.utc),
            },
            {
                **self.record,
                "simulationEnRouteAt": datetime(2026, 3, 4, 12, 0, tzinfo=timezone.utc),
                "simulationArrivedAt": datetime(2026, 3, 4, 12, 4, tzinfo=timezone.utc),
            },
        )
        for record in simulation_records:
            with self.subTest(record=record):
                self.assertIsNone(extract_training_example(record))
    def test_missing_invalid_or_reversed_timestamps_are_not_training_labels(self):
        self.assertIsNone(extract_training_example({
            **self.record,
            "arrivedAt": None,
        }))
        self.assertIsNone(extract_training_example({
            **self.record,
            "enRouteAt": "2026-03-04T12:00:00",
        }))
        self.assertIsNone(extract_training_example({
            **self.record,
            "arrivedAt": "2026-03-04T11:59:00+00:00",
        }))
        self.assertIsNone(extract_training_example({
            **self.record,
            "status": "Cancelled",
        }))
        for invalid_value in (True, float("nan"), float("inf"), -1, 0):
            with self.subTest(invalid_value=invalid_value):
                self.assertIsNone(extract_training_example({
                    **self.record,
                    "roadDistanceMeters": invalid_value,
                }))

    def test_insufficient_real_records_do_not_save_a_model(self):
        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "model.joblib"
            report = train_and_save_model([], model_path)

            self.assertFalse(report["trained"])
            self.assertEqual(report["eligibleRecords"], 0)
            self.assertEqual(report["requiredRecords"], MIN_TRAINING_RECORDS)
            self.assertIn("completed pickup", report["reason"])
            self.assertFalse(model_path.exists())

    def test_prediction_is_explicitly_unavailable_without_a_model_file(self):
        with tempfile.TemporaryDirectory() as directory:
            prediction = predict_travel_time(
                self.record,
                Path(directory) / "missing.joblib",
            )

        self.assertFalse(prediction["available"])
        self.assertEqual(prediction["status"], "unavailable")
        self.assertIn(str(MIN_TRAINING_RECORDS), prediction["reason"])

    def test_model_training_evaluates_and_persists_a_loadable_random_forest(self):
        records = []
        for index in range(MIN_TRAINING_RECORDS):
            records.append({
                **self.record,
                "roadDistanceMeters": 1000 + index * 100,
                "estimatedTravelSeconds": 300 + index * 20,
                "straightLineKm": 0.8 + index * 0.05,
                "enRouteAt": f"2026-03-04T12:{index:02d}:00+00:00",
                "arrivedAt": f"2026-03-04T12:{index:02d}:05+00:00",
            })

        with tempfile.TemporaryDirectory() as directory:
            model_path = Path(directory) / "model.joblib"
            report = train_and_save_model(records, model_path)
            prediction = predict_travel_time(self.record, model_path)

        self.assertTrue(report["trained"])
        self.assertEqual(report["eligibleRecords"], MIN_TRAINING_RECORDS)
        self.assertEqual(report["trainingRecords"] + report["testRecords"], MIN_TRAINING_RECORDS)
        self.assertGreaterEqual(report["metrics"]["maeSeconds"], 0)
        self.assertIsInstance(report["metrics"]["r2"], float)
        self.assertTrue(prediction["available"])
        self.assertEqual(prediction["trainingPopulation"], "genuine-driver-only")
        self.assertGreater(prediction["predictedTravelSeconds"], 0)


if __name__ == "__main__":
    unittest.main()
