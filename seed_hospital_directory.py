import argparse
import re
import sys

from pymongo.errors import PyMongoError

from app import ensure_hospital_directory, hospitals, hospital_payload


SEED_HOSPITALS = [
    {
        "officialName": "Chigateri General Hospital",
        "address": (
            "Davanagere MCC B Block, PJ Extension, Near CG Hospital, "
            "Davanagere, Karnataka 577001"
        ),
        "latitude": 14.4573717,
        "longitude": 75.9168998,
        "contactNumber": None,
        "hospitalType": "Government",
        "facilities": [],
        "sourceUrl": (
            "https://davanagere.nic.in/en/public-utility-category/hospitals/"
        ),
        "osmReference": {
            "type": "node",
            "id": "1472217311",
            "url": "https://www.openstreetmap.org/node/1472217311",
        },
        "active": True,
    },
]


def main():
    parser = argparse.ArgumentParser(
        description="Safely seed verified Davanagere hospitals without overwriting records."
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        help="Insert missing seed records. Existing matching records are left unchanged.",
    )
    args = parser.parse_args()

    if not args.apply:
        print(f"Dry run: {len(SEED_HOSPITALS)} hospital record(s) would be checked.")
        print("Run with --apply to insert only records that are not already present.")
        return 0

    try:
        ensure_hospital_directory()
        inserted = 0
        unchanged = 0
        for item in SEED_HOSPITALS:
            record, validation_error = hospital_payload(item)
            if validation_error:
                print(
                    f"Refusing to seed {item['officialName']}: {validation_error}",
                    file=sys.stderr,
                )
                return 1
            match = {
                "$or": [
                    {"nameKey": record["nameKey"]},
                    {
                        "officialName": {
                            "$regex": f"^{re.escape(record['officialName'])}$",
                            "$options": "i",
                        },
                    },
                ],
            }
            existing = hospitals.find_one(match)
            if existing:
                unchanged += 1
                print(f"Unchanged existing record: {record['officialName']}")
                continue
            record["osmReference"] = item["osmReference"]
            hospitals.insert_one(record)
            inserted += 1
            print(f"Inserted verified record: {record['officialName']}")

        print(f"Complete: {inserted} inserted, {unchanged} left unchanged.")
        return 0
    except PyMongoError as exc:
        print(f"Could not seed hospital directory: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
