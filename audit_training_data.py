import math

from pymongo.errors import PyMongoError

import app as safer
import travel_time_model


def _has_simulation_marker(record):
    pickup_source = str(record.get("pickupSource", "")).strip().casefold()
    return (
        pickup_source.endswith("-simulation")
        or record.get("pickupSimulationId") is not None
        or record.get("simulationEnRouteAt") is not None
        or record.get("simulationArrivedAt") is not None
    )


def _has_invalid_timestamp(record):
    en_route_time = travel_time_model._parse_utc_datetime(record.get("enRouteAt"))
    arrived_time = travel_time_model._parse_utc_datetime(record.get("arrivedAt"))
    if en_route_time is None or arrived_time is None:
        return True

    actual_duration = (arrived_time - en_route_time).total_seconds()
    return (
        not math.isfinite(actual_duration)
        or actual_duration <= 0
        or actual_duration > travel_time_model.MAX_TRAVEL_SECONDS
    )


def audit_assignment_training_data():
    counts = {
        "total": 0,
        "eligible": 0,
        "simulation": 0,
        "invalid_timestamp": 0,
        "invalid_route": 0,
        "ineligible_status": 0,
    }

    records = list(safer.assignments.find({}))
    counts["total"] = len(records)

    for record in records:
        if travel_time_model.extract_training_example(record) is not None:
            counts["eligible"] += 1
            continue

        if _has_simulation_marker(record):
            counts["simulation"] += 1
        elif not travel_time_model._is_completed_pickup(record):
            counts["ineligible_status"] += 1
        elif _has_invalid_timestamp(record):
            counts["invalid_timestamp"] += 1
        elif travel_time_model._features_for_record(record) is None:
            counts["invalid_route"] += 1

    needed = max(travel_time_model.MIN_TRAINING_RECORDS - counts["eligible"], 0)
    return counts, needed


def print_summary(counts, needed):
    print("=" * 52)
    print("ASSIGNMENT TRAINING DATA AUDIT")
    print("=" * 52)
    print(f"Total assignment records:                  {counts['total']}")
    print(f"Eligible genuine training records:         {counts['eligible']}")
    print(f"Excluded by simulation markers:            {counts['simulation']}")
    print(f"Excluded by missing/invalid timestamps:    {counts['invalid_timestamp']}")
    print(f"Excluded by missing/invalid route features:{counts['invalid_route']:>4}")
    print(f"Records with ineligible statuses:          {counts['ineligible_status']}")
    print(f"Genuine records still needed for 30:       {needed}")
    print("=" * 52)


def main():
    try:
        counts, needed = audit_assignment_training_data()
        print_summary(counts, needed)
    except PyMongoError as exc:
        print(f"Audit failed because MongoDB could not be accessed: {exc}")
        return 1
    finally:
        safer.client.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
