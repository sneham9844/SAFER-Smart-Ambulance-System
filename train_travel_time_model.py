import json

from app import assignments, client
from pymongo.errors import PyMongoError
from travel_time_model import TravelTimeModelError, train_and_save_model


def main():
    projection = {
        "status": 1,
        "enRouteAt": 1,
        "arrivedAt": 1,
        "arrivalConfirmed": 1,
        "pickupSource": 1,
        "pickupSimulationId": 1,
        "simulationEnRouteAt": 1,
        "simulationArrivedAt": 1,
        "roadDistanceMeters": 1,
        "straightLineKm": 1,
        "estimatedTravelSeconds": 1,
        "emergencyType": 1,
    }
    try:
        records = list(assignments.find(
            {
                "status": {
                    "$in": ["Picked Up", "Patient Picked Up", "Completed"],
                },
            },
            projection,
        ))
        report = train_and_save_model(records)
        print(json.dumps(report, indent=2))
        return 0
    except PyMongoError as exc:
        print(
            "Could not read assignment training records from MongoDB "
            f"({type(exc).__name__}). Check database connectivity and retry."
        )
        return 1
    except TravelTimeModelError as exc:
        print(str(exc))
        return 1
    finally:
        client.close()


if __name__ == "__main__":
    raise SystemExit(main())
