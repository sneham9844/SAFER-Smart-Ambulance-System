import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock, Mock, patch

import app as safer
from bson import ObjectId


class HospitalNavigationTests(unittest.TestCase):
    def setUp(self):
        self.previous_testing = safer.app.config.get("TESTING", False)
        safer.app.config["TESTING"] = True
        self.client = safer.app.test_client()
        with self.client.session_transaction() as session:
            session["role"] = "admin"
            session["username"] = "test-admin"

    def tearDown(self):
        safer.app.config["TESTING"] = self.previous_testing

    def test_ambulance_directory_includes_all_records_but_recommends_only_available_unassigned(self):
        vehicles = [
            {
                "_id": ObjectId("1" * 24),
                "vehicleNumber": "KA-17-A-1001",
                "driverName": "Available Driver",
                "status": "Available",
                "active": True,
                "latitude": 14.46,
                "longitude": 75.92,
            },
            {
                "_id": ObjectId("2" * 24),
                "vehicleNumber": "KA-17-A-1002",
                "driverName": "Busy Driver",
                "status": "Available",
                "active": True,
                "latitude": 14.45,
                "longitude": 75.91,
            },
            {
                "_id": ObjectId("3" * 24),
                "vehicleNumber": "KA-17-A-1003",
                "driverName": "Unavailable Driver",
                "status": "Maintenance",
                "active": True,
                "latitude": 14.47,
                "longitude": 75.93,
            },
            {
                "_id": ObjectId("4" * 24),
                "vehicleNumber": "KA-17-A-1004",
                "driverName": "Inactive Driver",
                "status": "Available",
                "active": False,
                "latitude": 14.48,
                "longitude": 75.94,
            },
        ]
        vehicle_cursor = Mock()
        vehicle_cursor.sort.return_value = vehicles
        assignment_cursor = Mock()
        assignment_cursor.sort.return_value = [{
            "_id": ObjectId("5" * 24),
            "ambulanceId": str(vehicles[1]["_id"]),
            "status": "Assigned",
            "emergencyType": "Medical",
            "emergencyName": "Existing Reporter",
            "pickupLocation": "Davanagere",
        }]
        ambulances = Mock()
        ambulances.find.return_value = vehicle_cursor
        assignments = Mock()
        assignments.find.return_value = assignment_cursor
        table = [
            {"distanceMeters": 1000, "durationSeconds": 180},
            {"distanceMeters": 500, "durationSeconds": 120},
            {"distanceMeters": 700, "durationSeconds": 150},
            {"distanceMeters": 900, "durationSeconds": 160},
        ]
        route = {
            "geometry": [[75.92, 14.46], [75.921, 14.461]],
            "distanceMeters": 1000,
            "durationSeconds": 180,
        }
        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "osrm_table_many_to_one", return_value=(table, None)),
            patch.object(safer, "osrm_route", return_value=(route, None)) as routing,
        ):
            directory, candidates, recommended_id = safer.ambulance_allocation_directory(
                (14.461, 75.921)
            )

        self.assertEqual(len(directory), 4)
        self.assertEqual(
            [item["vehicleNumber"] for item in directory],
            [vehicle["vehicleNumber"] for vehicle in vehicles],
        )
        self.assertEqual([item["id"] for item in candidates], [str(vehicles[0]["_id"])])
        self.assertEqual(recommended_id, str(vehicles[0]["_id"]))
        self.assertEqual(directory[1]["existingAssignments"][0]["id"], "5" * 24)
        self.assertFalse(directory[2]["eligibleForAssignment"])
        self.assertFalse(directory[3]["eligibleForAssignment"])
        routing.assert_called_once()

    def test_optional_report_hospital_is_saved_as_null(self):
        reports = Mock()
        reports.insert_one.return_value.inserted_id = ObjectId("a" * 24)
        with patch.object(safer, "reports", reports):
            response = self.client.post("/submit-emergency", data={
                "reporterRole": "witness",
                "name": "Test Reporter",
                "phone": "5550100",
                "emergencyType": "Medical",
                "location": "Davanagere",
            })

        self.assertEqual(response.status_code, 201)
        self.assertIsNone(reports.insert_one.call_args.args[0]["preferredHospital"])

    def test_selected_report_hospital_is_resolved_from_saved_directory(self):
        hospital_id = ObjectId("a" * 24)
        reports = Mock()
        reports.insert_one.return_value.inserted_id = ObjectId("b" * 24)
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Verified Hospital",
            "address": "Verified address, Davanagere",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
            "contactNumber": None,
        }
        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
        ):
            directory.find_one.return_value = hospital_record
            response = self.client.post("/submit-emergency", data={
                "reporterRole": "affected",
                "name": "Test Reporter",
                "phone": "5550100",
                "emergencyType": "Medical",
                "location": "Davanagere",
                "preferredHospitalId": str(hospital_id),
            })

        self.assertEqual(response.status_code, 201)
        saved = reports.insert_one.call_args.args[0]
        self.assertEqual(saved["preferredHospitalId"], str(hospital_id))
        self.assertEqual(saved["preferredHospital"]["name"], "Verified Hospital")
        self.assertEqual(saved["preferredHospital"]["hospitalId"], str(hospital_id))
        self.assertEqual(saved["preferredHospital"]["address"], "Verified address, Davanagere")
        self.assertEqual(saved["preferredHospital"]["latitude"], 14.46)
        self.assertEqual(saved["preferredHospital"]["longitude"], 75.92)

    def test_admin_can_add_verified_hospital_without_duplicate_record(self):
        directory = Mock()
        directory.find_one.return_value = None
        directory.insert_one.return_value.inserted_id = ObjectId("c" * 24)
        with patch.object(safer, "hospitals", directory):
            response = self.client.post("/api/admin/hospitals", json={
                "officialName": "Verified Hospital",
                "address": "Verified address, Davanagere",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
                "contactNumber": None,
                "facilities": [],
                "sourceUrl": "https://example.gov.in/hospitals",
            })

        self.assertEqual(response.status_code, 201)
        record = directory.insert_one.call_args.args[0]
        self.assertEqual(record["officialName"], "Verified Hospital")
        self.assertEqual(record["facilities"], [])
        self.assertIsNone(record["contactNumber"])

        directory.find_one.return_value = {"_id": ObjectId("c" * 24)}
        with patch.object(safer, "hospitals", directory):
            duplicate_response = self.client.post("/api/admin/hospitals", json={
                "officialName": "Verified Hospital",
                "address": "Verified address, Davanagere",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
                "facilities": [],
                "sourceUrl": "https://example.gov.in/hospitals",
            })

        self.assertEqual(duplicate_response.status_code, 409)
        directory.insert_one.assert_called_once()

    def test_admin_can_add_hospital_without_coordinates(self):
        directory = Mock()
        directory.find_one.return_value = None
        directory.insert_one.return_value.inserted_id = ObjectId("e" * 24)
        with patch.object(safer, "hospitals", directory):
            response = self.client.post("/api/admin/hospitals", json={
                "officialName": "Location Pending Hospital",
                "address": "Verified address, Davanagere",
                "latitude": "",
                "longitude": "",
                "hospitalType": "Government",
                "facilities": [],
                "sourceUrl": "https://example.gov.in/hospitals",
            })

        self.assertEqual(response.status_code, 201)
        saved = directory.insert_one.call_args.args[0]
        self.assertIsNone(saved["latitude"])
        self.assertIsNone(saved["longitude"])

    def test_admin_can_add_coordinates_to_existing_locationless_hospital(self):
        hospital_id = ObjectId("f" * 24)
        existing = {
            "_id": hospital_id,
            "officialName": "Location Pending Hospital",
            "nameKey": "location pending hospital",
            "address": "Verified address, Davanagere",
            "latitude": None,
            "longitude": None,
            "hospitalType": "Government",
            "active": True,
            "createdAt": "existing-created-at",
        }
        directory = Mock()
        directory.find_one.side_effect = [existing, None]
        directory.update_one.return_value.matched_count = 1
        with patch.object(safer, "hospitals", directory):
            response = self.client.patch(
                f"/api/admin/hospitals/{hospital_id}",
                json={
                    "officialName": "Location Pending Hospital",
                    "address": "Verified address, Davanagere",
                    "latitude": 14.46,
                    "longitude": 75.92,
                    "hospitalType": "Government",
                    "active": True,
                    "facilities": [],
                    "sourceUrl": "https://example.gov.in/hospitals",
                },
            )

        self.assertEqual(response.status_code, 200)
        updated = directory.update_one.call_args.args[1]["$set"]
        self.assertEqual(updated["latitude"], 14.46)
        self.assertEqual(updated["longitude"], 75.92)
        self.assertEqual(updated["createdAt"], "existing-created-at")
        directory.insert_one.assert_not_called()

    def test_optional_hospital_coordinates_require_a_pair_and_davanagere_bounds(self):
        required_fields = {
            "officialName": "Range Test Hospital",
            "address": "Verified address",
            "hospitalType": "Private",
            "sourceUrl": "https://example.gov.in/hospitals",
            "facilities": [],
        }
        blank, blank_error = safer.hospital_payload({
            **required_fields,
            "latitude": "",
            "longitude": "",
        })
        self.assertIsNone(blank_error)
        self.assertIsNone(blank["latitude"])
        self.assertIsNone(blank["longitude"])

        boundary, boundary_error = safer.hospital_payload({
            **required_fields,
            "latitude": 14.35,
            "longitude": 76.05,
        })
        self.assertIsNone(boundary_error)
        self.assertEqual((boundary["latitude"], boundary["longitude"]), (14.35, 76.05))

        partial, partial_error = safer.hospital_payload({
            **required_fields,
            "latitude": 14.46,
            "longitude": "",
        })
        self.assertIsNone(partial)
        self.assertIn("both latitude and longitude", partial_error)

        out_of_range, range_error = safer.hospital_payload({
            **required_fields,
            "latitude": 90.01,
            "longitude": 75.92,
        })
        self.assertIsNone(out_of_range)
        self.assertIn("between -90 and 90", range_error)

        outside_area, area_error = safer.hospital_payload({
            **required_fields,
            "latitude": 14.6,
            "longitude": 75.92,
        })
        self.assertIsNone(outside_area)
        self.assertIn("supported Davanagere routing area", area_error)

        duplicate_coordinates, duplicate_error = safer.hospital_payload({
            **required_fields,
            "latitude": 14.46,
            "longitude": 14.46,
        })
        self.assertIsNone(duplicate_coordinates)
        self.assertIn("distinct", duplicate_error)

    def test_google_maps_url_coordinate_extraction_uses_paired_pin_coordinates(self):
        point = safer.maps_url_coordinate_pair(
            "https://www.google.com/maps/place/Verified+Hospital/"
            "data=!3d14.46123!4d75.92145"
        )
        self.assertEqual(point, (14.46123, 75.92145))
        self.assertIsNone(safer.maps_url_coordinate_pair(
            "https://www.google.com/maps/@14.46123,75.92145,17z"
        ))
        self.assertTrue(safer.valid_google_maps_url(
            "https://maps.app.goo.gl/example"
        ))
        self.assertTrue(safer.valid_google_maps_url(
            "https://www.google.com/maps/place/Verified+Hospital"
        ))
        self.assertFalse(safer.valid_google_maps_url(
            "https://example.com/maps/place/Verified+Hospital"
        ))
        self.assertEqual(
            safer.maps_url_coordinate_pair(
                "https://maps.google.com/?q=14.46123%2C75.92145"
            ),
            (14.46123, 75.92145),
        )
        self.assertEqual(
            safer.maps_url_coordinate_pair(
                "https://www.google.com/maps/embed?pb=!2d75.92145!3d14.46123"
            ),
            (14.46123, 75.92145),
        )

    def test_short_google_maps_link_is_expanded_before_coordinate_extraction(self):
        response = MagicMock()
        response.__enter__.return_value = response
        response.geturl.return_value = (
            "https://www.google.com/maps/place/Verified+Hospital/"
            "data=!3d14.46123!4d75.92145"
        )
        opener = Mock()
        opener.open.return_value = response
        with patch.object(safer.urllib.request, "build_opener", return_value=opener):
            with patch.object(safer, "is_public_http_url", return_value=True):
                expanded, expansion_error = safer.expand_google_maps_url(
                    "https://maps.app.goo.gl/short-link"
                )

        self.assertIsNone(expansion_error)
        self.assertIn("!3d14.46123!4d75.92145", expanded)
        opener.open.assert_called_once()

    def test_google_maps_place_link_uses_bounded_hospital_geocoding(self):
        result = [{
            "type": "hospital",
            "name": "Verified Hospital",
            "lat": "14.46123",
            "lon": "75.92145",
        }]
        with (
            patch.object(
                safer,
                "expand_google_maps_url",
                return_value=(
                    "https://www.google.com/maps/place/Verified+Hospital",
                    None,
                ),
            ),
            patch.object(safer, "external_json", return_value=(result, None)) as geocoding,
        ):
            location, resolution_error = safer.resolve_google_maps_location(
                "https://maps.app.goo.gl/short-link"
            )

        self.assertIsNone(resolution_error)
        self.assertEqual(location["latitude"], 14.46123)
        self.assertEqual(location["longitude"], 75.92145)
        self.assertEqual(location["source"], "OpenStreetMap Nominatim")
        request_url = geocoding.call_args.args[0].full_url
        self.assertIn("bounded=1", request_url)
        self.assertIn("Davanagere", request_url)

    def test_public_url_validation_blocks_private_and_internal_targets(self):
        for value in (
            "http://127.0.0.1/",
            "http://10.0.0.8/",
            "http://169.254.169.254/latest/meta-data/",
            "http://[::1]/",
            "http://localhost/",
            "http://example.org:8080/",
        ):
            with self.subTest(value=value):
                self.assertFalse(safer.is_public_http_url(value))

        with patch.object(
            safer.socket,
            "getaddrinfo",
            return_value=[(safer.socket.AF_INET, safer.socket.SOCK_STREAM, 6, "", ("127.0.0.1", 443))],
        ):
            self.assertFalse(safer.is_public_http_url("https://hospital.example/"))

        with self.assertRaises(safer.urllib.error.HTTPError):
            safer.PublicUrlRedirectHandler().redirect_request(
                safer.urllib.request.Request("https://public.example"),
                Mock(),
                302,
                "Found",
                {},
                "http://127.0.0.1/admin",
            )

        imported, import_error = safer.import_hospital_source(
            "http://127.0.0.1/?lat=14.46&lon=75.92"
        )
        self.assertIsNone(imported)
        self.assertIn("public HTTP or HTTPS", import_error)

    def test_api_cors_allows_local_preview_ports_but_not_remote_origins(self):
        for origin, expected_origin in (
            ("http://127.0.0.1:5500", "http://127.0.0.1:5500"),
            ("http://127.0.0.1:5501", "http://127.0.0.1:5501"),
            ("http://localhost:3000", "http://localhost:3000"),
            ("https://example.com", None),
        ):
            with self.subTest(origin=origin):
                response = self.client.options(
                    "/api/admin/hospitals/import-source",
                    headers={
                        "Origin": origin,
                        "Access-Control-Request-Method": "POST",
                        "Access-Control-Request-Headers": "content-type",
                    },
                )
                self.assertEqual(
                    response.headers.get("Access-Control-Allow-Origin"),
                    expected_origin,
                )

    def test_hospital_source_fetch_reports_timeout(self):
        with (
            patch.object(safer, "is_public_http_url", return_value=True),
            patch.object(
                safer.urllib.request.OpenerDirector,
                "open",
                side_effect=safer.urllib.error.URLError(TimeoutError("timed out")),
            ),
        ):
            page, fetch_error = safer.fetch_public_hospital_page(
                "https://hospital.example/about"
            )

        self.assertIsNone(page)
        self.assertIn("timed out", fetch_error)

    def test_supported_non_google_location_urls_extract_only_explicit_coordinate_pairs(self):
        self.assertEqual(
            safer.location_url_coordinate_pair(
                "https://www.openstreetmap.org/?mlat=14.46&mlon=75.92"
            ),
            (14.46, 75.92),
        )
        self.assertEqual(
            safer.location_url_coordinate_pair(
                "https://www.openstreetmap.org/#map=16/14.46/75.92"
            ),
            (14.46, 75.92),
        )
        self.assertEqual(
            safer.location_url_coordinate_pair(
                "https://maps.apple.com/?ll=14.46%2C75.92"
            ),
            (14.46, 75.92),
        )
        self.assertIsNone(safer.location_url_coordinate_pair(
            "https://directory.example/hospital?address=Davanagere"
        ))

    def test_public_http_connection_uses_the_prevalidated_ip_address(self):
        connection = safer.PublicHTTPConnection(
            "directory.example",
            resolved_address="93.184.216.34",
            timeout=3,
        )
        socket = Mock()
        with patch.object(safer.socket, "create_connection", return_value=socket) as connect:
            connection.connect()

        connect.assert_called_once_with(("93.184.216.34", 80), 3, None)
        self.assertIs(connection.sock, socket)

    def test_public_url_handlers_pin_http_and_https_connections(self):
        test_cases = (
            (safer.PublicHTTPHandler(), "http://directory.example/"),
            (safer.PublicHTTPSHandler(), "https://directory.example/"),
        )
        for handler, url in test_cases:
            with self.subTest(url=url):
                request = safer.urllib.request.Request(url)
                with (
                    patch.object(safer, "_public_address_for_url", return_value="93.184.216.34"),
                    patch.object(handler, "do_open", return_value="response") as do_open,
                ):
                    if url.startswith("https:"):
                        handler.https_open(request)
                    else:
                        handler.http_open(request)
                connection_factory = do_open.call_args.args[0]
                connection = connection_factory("directory.example", timeout=5)
                self.assertEqual(connection.resolved_address, "93.184.216.34")

    def test_hospital_page_json_ld_fields_are_extracted_as_draft_details(self):
        page = """<!doctype html><html><head><title>Official site</title>
        <script type="application/ld+json">
        {
          "@context": "https://schema.org",
          "@type": "Hospital",
          "name": "Verified Hospital",
          "hospitalType": "Government",
          "telephone": "+91 8192 123456",
          "address": {
            "@type": "PostalAddress",
            "streetAddress": "Main Road",
            "addressLocality": "Davanagere",
            "addressRegion": "Karnataka"
          },
          "amenityFeature": [{"@type": "LocationFeatureSpecification", "name": "ICU"}],
          "geo": {"@type": "GeoCoordinates", "latitude": 14.461, "longitude": 75.921}
        }
        </script></head><body></body></html>"""

        fields, extraction_error = safer.extract_hospital_page_fields(page)

        self.assertIsNone(extraction_error)
        self.assertEqual(fields["officialName"], "Verified Hospital")
        self.assertEqual(fields["hospitalType"], "Government")
        self.assertEqual(fields["address"], "Main Road, Davanagere, Karnataka")
        self.assertEqual(fields["contactNumber"], "+91 8192 123456")
        self.assertEqual(fields["facilities"], ["ICU"])
        self.assertEqual((fields["latitude"], fields["longitude"]), (14.461, 75.921))

    def test_import_from_other_public_hospital_directory_keeps_source_unverified(self):
        page = """<html><head><script type="application/ld+json">
        {"@type":"Hospital","name":"Directory Hospital",
         "address":{"streetAddress":"Main Road","addressLocality":"Davanagere"},
         "geo":{"latitude":14.46,"longitude":75.92}}
        </script></head></html>"""
        source_url = "https://health-directory.example/hospitals/directory-hospital"
        with (
            patch.object(safer, "is_public_http_url", return_value=True),
            patch.object(
                safer,
                "fetch_public_hospital_page",
                return_value=((source_url, page), None),
            ),
        ):
            imported, import_error = safer.import_hospital_source(source_url)

        self.assertIsNone(import_error)
        self.assertEqual(imported["sourceUrl"], source_url)
        self.assertEqual(imported["suggestions"]["officialName"], "Directory Hospital")
        self.assertEqual(imported["suggestions"]["latitude"], 14.46)
        self.assertTrue(any("unverified suggestions" in warning for warning in imported["warnings"]))

    def test_google_maps_source_import_returns_unverified_location_suggestions(self):
        destination = (
            "https://www.google.com/maps/place/Verified+Hospital/"
            "data=!3d14.46123!4d75.92145"
        )
        location = {
            "officialName": "Verified Hospital",
            "latitude": 14.46123,
            "longitude": 75.92145,
            "source": "Google Maps link",
        }
        with (
            patch.object(safer, "expand_google_maps_url", return_value=(destination, None)),
            patch.object(
                safer,
                "resolve_expanded_google_maps_location",
                return_value=(location, None),
            ),
        ):
            imported, import_error = safer.import_hospital_source(
                "https://maps.app.goo.gl/short-link"
            )

        self.assertIsNone(import_error)
        self.assertEqual(imported["suggestions"]["officialName"], "Verified Hospital")
        self.assertEqual(imported["suggestions"]["latitude"], 14.46123)
        self.assertIn("not verified", imported["warnings"][0])

    def test_admin_can_request_hospital_source_import_suggestions(self):
        imported = {
            "sourceUrl": "https://directory.example/hospital",
            "suggestions": {"officialName": "Draft Hospital"},
            "locationSource": None,
            "warnings": ["Unverified suggestions."],
        }
        with patch.object(safer, "import_hospital_source", return_value=(imported, None)):
            response = self.client.post(
                "/api/admin/hospitals/import-source",
                json={"sourceUrl": imported["sourceUrl"]},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), imported)

    def test_imported_details_require_admin_review_before_save(self):
        payload = {
            "officialName": "Imported Hospital",
            "address": "Verified address",
            "hospitalType": "Private",
            "sourceUrl": "https://hospital.example/source",
            "facilities": [],
            "latitude": 14.46,
            "longitude": 75.92,
            "importedFromUrl": True,
            "sourceReviewed": False,
        }

        record, validation_error = safer.hospital_payload(payload)

        self.assertIsNone(record)
        self.assertIn("confirm the source", validation_error)

    def test_admin_google_maps_resolver_returns_manual_selection_error(self):
        with patch.object(
            safer,
            "resolve_google_maps_location",
            return_value=(None, "Could not resolve link."),
        ):
            response = self.client.post(
                "/api/admin/hospitals/resolve-location",
                json={"mapUrl": "https://maps.app.goo.gl/short-link"},
            )

        self.assertEqual(response.status_code, 422)
        self.assertIn("Could not resolve link.", response.get_json()["message"])

    def test_admin_google_maps_resolver_returns_resolved_coordinates(self):
        resolved = {
            "latitude": 14.46123,
            "longitude": 75.92145,
            "source": "Google Maps link",
        }
        with patch.object(
            safer,
            "resolve_google_maps_location",
            return_value=(resolved, None),
        ):
            response = self.client.post(
                "/api/admin/hospitals/resolve-location",
                json={"mapUrl": "https://maps.app.goo.gl/short-link"},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json(), resolved)

    def test_public_hospital_search_returns_saved_active_directory_records(self):
        directory = Mock()
        cursor = Mock()
        cursor.sort.return_value = cursor
        cursor.limit.return_value = [{
            "_id": ObjectId("d" * 24),
            "officialName": "Verified Hospital",
            "address": "Verified address, Davanagere",
            "latitude": 14.46,
            "longitude": 75.92,
            "active": True,
        }]
        directory.find.return_value = cursor
        with patch.object(safer, "hospitals", directory):
            response = self.client.get("/api/hospitals/search?q=Verified")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()["hospitals"]
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["hospitalId"], "d" * 24)

    def test_admin_hospital_directory_returns_all_records_with_normalized_coordinates(self):
        records = [
            {
                "_id": ObjectId(f"{index:024x}"),
                "officialName": f"Saved Hospital {index}",
                "address": "Verified address",
                "latitude": "14.46",
                "longitude": "75.92",
                "active": index % 2 == 0,
            }
            for index in range(251)
        ]
        cursor = Mock()
        cursor.sort.return_value = records
        directory = Mock()
        directory.find.return_value = cursor
        with patch.object(safer, "hospitals", directory):
            response = self.client.get(
                "/api/admin/hospitals?includeInactive=true"
            )

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(len(result), 251)
        self.assertEqual(result[0]["latitude"], 14.46)
        self.assertEqual(result[0]["longitude"], 75.92)
        directory.find.assert_called_once_with({})

    def test_selected_report_hospital_is_saved_with_osm_details(self):
        reports = Mock()
        reports.insert_one.return_value.inserted_id = ObjectId("b" * 24)
        with patch.object(safer, "reports", reports):
            response = self.client.post("/submit-emergency", data={
                "reporterRole": "affected",
                "name": "Test Reporter",
                "phone": "5550100",
                "emergencyType": "Medical",
                "location": "Davanagere",
                "preferredHospitalName": "Mapped Hospital",
                "preferredHospitalAddress": "Mapped address",
                "preferredHospitalLatitude": "14.46",
                "preferredHospitalLongitude": "75.92",
                "preferredHospitalOsmType": "way",
                "preferredHospitalOsmId": "12345",
            })

        self.assertEqual(response.status_code, 201)
        saved = reports.insert_one.call_args.args[0]["preferredHospital"]
        self.assertEqual(saved["name"], "Mapped Hospital")
        self.assertEqual(saved["address"], "Mapped address")
        self.assertEqual(saved["latitude"], 14.46)
        self.assertEqual(saved["longitude"], 75.92)
        self.assertEqual(saved["osmId"], "12345")

    def test_overpass_hospital_parser_uses_named_hospital_tags_and_real_address(self):
        elements = {
            "elements": [
                {
                    "type": "node",
                    "id": 12345,
                    "lat": 14.46,
                    "lon": 75.92,
                    "tags": {
                        "amenity": "hospital",
                        "name": "Mapped Hospital",
                        "addr:street": "Verified OSM Road",
                    },
                },
                {
                    "type": "node",
                    "id": 67890,
                    "lat": 14.46,
                    "lon": 75.92,
                    "tags": {"amenity": "clinic", "name": "Not a hospital"},
                },
                {
                    "type": "node",
                    "id": 22222,
                    "lat": 13.0,
                    "lon": 77.0,
                    "tags": {"amenity": "hospital", "name": "Outside Davanagere"},
                },
            ],
        }
        with patch.object(safer, "external_json", return_value=(elements, None)):
            hospitals, error = safer.nearby_osm_hospitals((14.46, 75.92))

        self.assertIsNone(error)
        self.assertEqual(len(hospitals), 1)
        self.assertEqual(hospitals[0]["name"], "Mapped Hospital")
        self.assertEqual(hospitals[0]["address"], "Verified OSM Road")

    def test_osm_name_search_matches_all_query_terms(self):
        hospitals = [
            {"name": "Bapuji Hospital", "osmType": "way", "osmId": "123"},
            {"name": "City Care Hospital", "osmType": "node", "osmId": "456"},
        ]
        with patch.object(
            safer,
            "search_nominatim_hospitals",
            return_value=([], None),
        ), patch.object(
            safer,
            "nearby_osm_hospitals",
            return_value=(hospitals, None),
        ):
            matches, error = safer.search_osm_hospitals("Bapuji hospi")

        self.assertIsNone(error)
        self.assertEqual([item["name"] for item in matches], ["Bapuji Hospital"])

    def test_nominatim_search_filter_rejects_road_features(self):
        hospital = safer.hospital_from_nominatim({
            "type": "hospital",
            "name": "Bapuji Hospital",
            "display_name": "Bapuji Hospital, Davanagere",
            "lat": "14.4552624",
            "lon": "75.9173751",
            "osm_type": "way",
            "osm_id": 12345,
        })
        road = safer.hospital_from_nominatim({
            "type": "residential",
            "name": "Bapuji Hospital Road",
            "display_name": "Bapuji Hospital Road, Davanagere",
            "lat": "14.4561403",
            "lon": "75.9172498",
            "osm_type": "way",
            "osm_id": 67890,
        })

        self.assertEqual(hospital["name"], "Bapuji Hospital")
        self.assertIsNone(road)

    def test_nominatim_search_deduplicates_same_hospital(self):
        response_data = [
            {
                "type": "hospital",
                "name": "Bapuji Hospital",
                "display_name": "Bapuji Hospital, Davanagere",
                "lat": "14.4552624",
                "lon": "75.9173751",
                "osm_type": "way",
                "osm_id": 12345,
            },
            {
                "type": "hospital",
                "name": "Bapuji Hospital",
                "display_name": "Bapuji Hospital, Davanagere",
                "lat": "14.4553",
                "lon": "75.9174",
                "osm_type": "node",
                "osm_id": 67890,
            },
        ]
        with patch.object(safer, "external_json", return_value=(response_data, None)):
            hospitals, error = safer.search_nominatim_hospitals("Bapuji Hospital")

        self.assertIsNone(error)
        self.assertEqual(len(hospitals), 1)

    def test_unpreferred_hospitals_are_recommended_by_osrm_eta(self):
        assignment_id = "c" * 24
        emergency_id = "d" * 24
        hospital_ids = [ObjectId("1" * 24), ObjectId("2" * 24)]
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.46,
            "longitude": 75.92,
            "preferredHospital": None,
        }
        hospital_records = [
            {
                "_id": hospital_ids[0],
                "officialName": "Longer Road",
                "hospitalType": "Government",
                "address": "Directory address",
                "latitude": 14.47,
                "longitude": 75.93,
                "contactNumber": "1234567890",
            },
            {
                "_id": hospital_ids[1],
                "officialName": "Faster Road",
                "hospitalType": "Private",
                "address": "Directory address",
                "latitude": 14.45,
                "longitude": 75.91,
            },
            {
                "_id": ObjectId("3" * 24),
                "officialName": "Inactive Hospital",
                "hospitalType": "Private",
                "address": "Directory address",
                "latitude": 14.44,
                "longitude": 75.90,
                "active": False,
            },
            {
                "_id": ObjectId("4" * 24),
                "officialName": "Location Pending Hospital",
                "hospitalType": "Government",
                "address": "Verified address",
                "latitude": None,
                "longitude": None,
                "active": True,
            },
        ]
        table = [
            {"distanceMeters": 1800, "durationSeconds": 420},
            {"distanceMeters": 2400, "durationSeconds": 300},
        ]
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_table", return_value=(table, None)),
        ):
            directory.find.return_value = hospital_records
            response = self.client.get(f"/api/assignments/{assignment_id}/hospitals")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["recommendedHospitalId"], str(hospital_ids[1]))
        self.assertEqual(result["candidates"][0]["name"], "Faster Road")
        self.assertEqual(result["candidates"][0]["estimatedTravelSeconds"], 300)
        self.assertEqual(len(result["hospitalDirectory"]), 4)
        self.assertEqual(result["hospitalDirectory"][0]["contactNumber"], "1234567890")
        self.assertFalse(result["hospitalDirectory"][2]["active"])
        self.assertIn("Location not added", result["hospitalDirectory"][3]["routeUnavailableReason"])
        self.assertNotIn(
            str(ObjectId("4" * 24)),
            [item["hospitalId"] for item in result["candidates"]],
        )

    def test_picked_up_assignment_uses_saved_snapshot_when_emergency_report_is_missing(self):
        assignment_id = "a" * 24
        emergency_id = "b" * 24
        hospital_id = ObjectId("c" * 24)
        assignment = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "emergencyType": "Accident",
            "emergencyName": "Chitra",
            "pickupLocation": "Davanagere",
            "emergencyLatitude": 14.44,
            "emergencyLongitude": 75.90,
            "preferredHospital": None,
            "preferredHospitalId": None,
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Central Hospital",
            "address": "Verified address",
            "latitude": 14.45,
            "longitude": 75.91,
            "hospitalType": "Government",
            "active": True,
        }
        osrm_route = {
            "routeId": "osrm-route-1",
            "routeNumber": 1,
            "distanceMeters": 1800,
            "durationSeconds": 300,
            "geometry": [[75.90, 14.44], [75.91, 14.45]],
            "intersections": [],
            "description": "OSRM road route",
            "isShortestDistance": True,
            "isFastestTime": True,
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1
        reports = Mock()
        reports.find_one.return_value = None
        table = [{"distanceMeters": 1800, "durationSeconds": 300}]

        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_table", return_value=(table, None)) as osrm_table,
            patch.object(
                safer,
                "osrm_alternative_routes",
                return_value=([osrm_route], None),
            ) as route_service,
        ):
            directory.find.return_value = [hospital_record]
            directory.find_one.return_value = hospital_record

            options_response = self.client.get(
                f"/api/assignments/{assignment_id}/hospitals"
            )
            self.assertEqual(options_response.status_code, 200)
            options = options_response.get_json()
            self.assertEqual(
                options["recommendedHospitalId"],
                str(hospital_id),
            )
            self.assertEqual(
                options["candidates"][0]["estimatedTravelSeconds"],
                300,
            )
            osrm_table.assert_called_once_with(
                (14.44, 75.90),
                [(14.45, 75.91)],
            )

            destination_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-destination",
                json={"hospitalId": str(hospital_id)},
            )
            self.assertEqual(destination_response.status_code, 200)
            assignment["destinationHospitalId"] = str(hospital_id)
            assignment["destinationHospital"] = (
                destination_response.get_json()["destinationHospital"]
            )

            routes_response = self.client.get(
                f"/api/assignments/{assignment_id}/hospital-routes"
                f"?hospitalId={hospital_id}"
            )
            self.assertEqual(routes_response.status_code, 200)
            self.assertEqual(
                routes_response.get_json()["routes"][0]["durationSeconds"],
                300,
            )

            confirm_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={"routeId": "osrm-route-1"},
            )
            self.assertEqual(confirm_response.status_code, 200)
            self.assertEqual(
                assignments.update_one.call_args.args[1]["$set"]["hospitalRoute"]["routeId"],
                "osrm-route-1",
            )
            route_service.assert_called()

    def test_emergency_supporting_facilities_are_prioritized_before_osrm_eta(self):
        assignment_id = "a" * 24
        emergency_id = "b" * 24
        hospital_ids = [ObjectId("1" * 24), ObjectId("2" * 24)]
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "emergencyType": "Accident",
            "latitude": 14.46,
            "longitude": 75.92,
            "preferredHospital": None,
        }
        hospital_records = [
            {
                "_id": hospital_ids[0],
                "officialName": "Fast General Hospital",
                "address": "Verified address",
                "latitude": 14.47,
                "longitude": 75.93,
                "facilities": [{"name": "General medicine"}],
            },
            {
                "_id": hospital_ids[1],
                "officialName": "Trauma Support Hospital",
                "address": "Verified address",
                "latitude": 14.45,
                "longitude": 75.91,
                "facilities": [{"name": "Trauma care"}],
                "capacity": "120 beds",
            },
        ]
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_table", return_value=([
                {"distanceMeters": 900, "durationSeconds": 180},
                {"distanceMeters": 1800, "durationSeconds": 420},
            ], None)),
        ):
            directory.find.return_value = hospital_records
            response = self.client.get(f"/api/assignments/{assignment_id}/hospitals")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(
            result["recommendedHospitalId"],
            str(hospital_ids[1]),
        )
        self.assertEqual(
            [item["name"] for item in result["candidates"]],
            ["Trauma Support Hospital", "Fast General Hospital"],
        )
        self.assertTrue(result["candidates"][0]["supportsEmergency"])
        self.assertEqual(result["candidates"][0]["matchingFacilities"], ["Trauma care"])
        self.assertEqual(result["candidates"][0]["capacity"], "120 beds")

    def test_preferred_directory_hospital_is_not_replaced_by_recommendations(self):
        assignment_id = "e" * 24
        emergency_id = "f" * 24
        hospital_id = ObjectId("3" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospitalId": str(hospital_id),
            "preferredHospital": {
                "hospitalId": str(hospital_id),
                "name": "Stale reporter snapshot",
                "address": "Old address",
                "latitude": 14.45,
                "longitude": 75.91,
            },
        }
        directory_record = {
            "_id": hospital_id,
            "officialName": "Reporter Choice",
            "address": "Saved directory address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
            "facilities": [{"name": "Trauma care"}],
            "capacity": 120,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_table") as table,
        ):
            directory.find_one.return_value = directory_record
            directory.find.return_value = [directory_record]
            response = self.client.get(f"/api/assignments/{assignment_id}/hospitals")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["preferredHospital"]["hospitalId"], str(hospital_id))
        self.assertEqual(result["preferredHospital"]["name"], "Reporter Choice")
        self.assertEqual(result["preferredHospital"]["facilities"], [{"name": "Trauma care"}])
        self.assertEqual(result["preferredHospital"]["capacity"], 120)
        self.assertEqual(result["hospitalDirectory"][0]["hospitalId"], str(hospital_id))
        self.assertEqual(result["candidates"], [])
        table.assert_not_called()

    def test_missing_pickup_coordinates_still_returns_hospital_directory(self):
        assignment_id = "e" * 24
        emergency_id = "f" * 24
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "preferredHospital": None,
        }
        hospital_record = {
            "_id": ObjectId("3" * 24),
            "officialName": "Saved Hospital",
            "address": "Verified address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
            "contactNumber": "1234567890",
            "active": True,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_table") as table,
        ):
            directory.find.return_value = [hospital_record]
            response = self.client.get(f"/api/assignments/{assignment_id}/hospitals")

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(len(payload["hospitalDirectory"]), 1)
        self.assertIn("coordinates are missing", payload["emergencyLocationError"])
        self.assertEqual(payload["candidates"], [])
        table.assert_not_called()

    def test_reporter_preference_is_not_replaced_by_nearby_recommendations(self):
        assignment_id = "e" * 24
        emergency_id = "f" * 24
        preferred = {
            "osmType": "way",
            "osmId": "987",
            "name": "Reporter Choice",
            "address": "OSM address",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": preferred,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "nearby_osm_hospitals") as nearby,
        ):
            response = self.client.get(f"/api/assignments/{assignment_id}/hospitals")

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertEqual(result["preferredHospital"]["name"], "Reporter Choice")
        self.assertEqual(result["candidates"], [])
        nearby.assert_not_called()

    def test_confirmed_hospital_route_is_saved_without_changing_assignment_status(self):
        assignment_id = "1" * 24
        emergency_id = "2" * 24
        hospital_id = ObjectId("4" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Confirmed Hospital",
                "address": "Saved directory address",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Private",
            },
        }
        assignments.update_one.return_value.matched_count = 1
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": None,
        }
        route = {
            "routeId": "confirmed-route",
            "routeNumber": 1,
            "distanceMeters": 2500,
            "durationSeconds": 360,
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "intersections": [{"latitude": 14.455, "longitude": 75.915, "direction": "Eastbound"}],
            "description": "OSRM route",
            "isShortestDistance": True,
            "isFastestTime": True,
        }
        destination = {
            "_id": hospital_id,
            "officialName": "Confirmed Hospital",
            "hospitalType": "Private",
            "address": "Saved directory address",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_alternative_routes", return_value=([route], None)),
        ):
            directory.find_one.return_value = destination
            response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={"routeId": "confirmed-route"},
            )

        self.assertEqual(response.status_code, 200)
        update = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(update["hospitalRoute"]["geometry"], route["geometry"])
        self.assertEqual(update["hospitalRoute"]["intersections"], route["intersections"])
        self.assertNotIn("status", update)
        self.assertNotIn("destinationHospital", update)
        self.assertNotIn("status", response.get_json())

    def test_journey_start_saves_one_destination_specific_osrm_notification(self):
        assignment_id = ObjectId("1" * 24)
        hospital_id = ObjectId("2" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Central Hospital",
                "address": "Central Hospital, Davanagere",
                "latitude": 14.47,
                "longitude": 75.93,
            },
            "hospitalRoute": {
                "routeId": "osrm-route-1",
                "geometry": [[75.91, 14.45], [75.93, 14.47]],
                "durationSeconds": 420,
            },
            "emergencyType": "Medical",
            "vehicleNumber": "KA-17-A-1001",
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1

        request_started_at = datetime.now(timezone.utc)
        with patch.object(safer, "assignments", assignments):
            response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={},
            )
            notification = response.get_json()["notification"]
            assignments.find_one.return_value = {
                **assignment,
                "hospitalNotification": notification,
            }
            repeated_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={},
            )
            assignments.find_one.return_value = {
                **assignment,
                "status": "Completed",
                "hospitalNotification": notification,
            }
            replay_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={},
            )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["alreadySent"])
        self.assertEqual(notification["hospitalId"], str(hospital_id))
        self.assertEqual(notification["hospitalName"], "Central Hospital")
        self.assertEqual(notification["emergencyType"], "Medical")
        self.assertEqual(notification["ambulanceRegistration"], "KA-17-A-1001")
        self.assertEqual(notification["status"], "En Route")
        self.assertEqual(notification["estimatedTravelSecondsRemaining"], 420)
        estimated_arrival = datetime.fromisoformat(notification["estimatedArrivalAt"])
        estimate_delta = (estimated_arrival - request_started_at).total_seconds()
        self.assertGreaterEqual(estimate_delta, 419)
        self.assertLessEqual(estimate_delta, 422)
        self.assertEqual(repeated_response.status_code, 200)
        self.assertTrue(repeated_response.get_json()["alreadySent"])
        self.assertEqual(
            repeated_response.get_json()["notification"]["notificationId"],
            notification["notificationId"],
        )
        self.assertEqual(replay_response.status_code, 200)
        self.assertTrue(replay_response.get_json()["alreadySent"])
        self.assertEqual(assignments.update_one.call_count, 1)

    def test_journey_notification_requires_pickup_and_a_confirmed_osrm_route(self):
        assignment_id = ObjectId("3" * 24)
        hospital_id = ObjectId("4" * 24)
        base_assignment = {
            "_id": assignment_id,
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Central Hospital",
                "address": "Central Hospital, Davanagere",
                "latitude": 14.47,
                "longitude": 75.93,
            },
            "hospitalRoute": {
                "routeId": "osrm-route-1",
                "geometry": [[75.91, 14.45], [75.93, 14.47]],
                "durationSeconds": 420,
            },
        }
        cases = (
            ({**base_assignment, "status": "Assigned"}, "pickup"),
            ({**base_assignment, "status": "Picked Up", "hospitalRoute": None}, "route"),
        )

        for assignment, expected_message in cases:
            with self.subTest(expected_message=expected_message):
                assignments = Mock()
                assignments.find_one.return_value = assignment
                with patch.object(safer, "assignments", assignments):
                    response = self.client.post(
                        f"/api/assignments/{assignment_id}/hospital-notification",
                        json={},
                    )

                self.assertEqual(response.status_code, 409)
                self.assertIn(expected_message, response.get_json()["message"].lower())
                assignments.update_one.assert_not_called()

    def test_started_journey_cannot_be_retargeted_or_rerouted(self):
        assignment_id = ObjectId("7" * 24)
        hospital_id = ObjectId("8" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "hospitalNotification": {
                "hospitalId": str(hospital_id),
                "status": "En Route",
            },
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment

        with patch.object(safer, "assignments", assignments):
            destination_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-destination",
                json={"hospitalId": "9" * 24},
            )
            route_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={"routeId": "different-route"},
            )

        self.assertEqual(destination_response.status_code, 409)
        self.assertEqual(route_response.status_code, 409)
        assignments.update_one.assert_not_called()

    def test_journey_notification_eta_can_be_updated_during_en_route(self):
        assignment_id = ObjectId("5" * 24)
        hospital_id = ObjectId("6" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "hospitalNotification": {
                "notificationId": str(assignment_id),
                "hospitalId": str(hospital_id),
                "status": "En Route",
                "estimatedArrivalAt": "2025-01-01T00:00:00+00:00",
            },
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1

        with patch.object(safer, "assignments", assignments):
            response = self.client.patch(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={"remainingSeconds": 90},
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()["notification"]["estimatedTravelSecondsRemaining"],
            90,
        )
        update = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(
            update["hospitalNotification.estimatedTravelSecondsRemaining"],
            90,
        )
        self.assertIn("hospitalNotification.estimatedArrivalAt", update)

    def test_journey_arrival_is_saved_without_completing_assignment(self):
        assignment_id = ObjectId("1" * 24)
        hospital_id = ObjectId("2" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "hospitalNotification": {
                "hospitalId": str(hospital_id),
                "status": "En Route",
            },
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1

        with patch.object(safer, "assignments", assignments):
            response = self.client.patch(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={"remainingSeconds": 0, "arrivedAtHospital": True},
            )

        self.assertEqual(response.status_code, 200)
        notification = response.get_json()["notification"]
        self.assertEqual(notification["status"], "Arrived")
        self.assertEqual(notification["estimatedTravelSecondsRemaining"], 0)
        self.assertEqual(notification["arrivedAt"], notification["estimatedArrivalAt"])
        arrived_at = datetime.fromisoformat(notification["arrivedAt"])
        self.assertIsNotNone(arrived_at.tzinfo)
        updates = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(updates["hospitalNotification.status"], "Arrived")
        self.assertIn("hospitalNotification.arrivedAt", updates)
        self.assertNotIn("status", updates)

    def test_hospital_arrival_confirmation_is_idempotent(self):
        assignment_id = ObjectId("3" * 24)
        hospital_id = ObjectId("4" * 24)
        arrived_at = (datetime.now(timezone.utc) - timedelta(seconds=2)).isoformat()
        notification = {
            "hospitalId": str(hospital_id),
            "status": "Arrived",
            "arrivedAt": arrived_at,
        }
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": assignment_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "hospitalNotification": notification,
        }

        with patch.object(safer, "assignments", assignments):
            response = self.client.patch(
                f"/api/assignments/{assignment_id}/hospital-notification",
                json={"remainingSeconds": 0, "arrivedAtHospital": True},
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["alreadyArrived"])
        self.assertEqual(response.get_json()["notification"]["arrivedAt"], arrived_at)
        assignments.update_one.assert_not_called()

    def test_assignment_refresh_returns_persisted_hospital_notification(self):
        notification = {
            "hospitalId": "a" * 24,
            "hospitalName": "Central Hospital",
            "status": "En Route",
        }
        assignments = Mock()
        assignments.find.return_value.sort.return_value = [{
            "_id": ObjectId("b" * 24),
            "status": "Picked Up",
            "hospitalNotification": notification,
        }]

        with patch.object(safer, "assignments", assignments):
            response = self.client.get("/api/assignments")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response.get_json()[0]["hospitalNotification"],
            notification,
        )
        self.assertEqual(response.headers["Cache-Control"], "no-store")

    def test_assignment_hospital_routes_returns_osrm_options_and_route_badges(self):
        assignment_id = "9" * 24
        emergency_id = "8" * 24
        hospital_id = ObjectId("7" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Reporter Choice",
                "address": "Saved directory address",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
            },
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospitalId": str(hospital_id),
            "preferredHospital": {
                "hospitalId": str(hospital_id),
                "name": "Stale Reporter Snapshot",
                "address": "Old address",
                "latitude": 14.45,
                "longitude": 75.91,
            },
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Reporter Choice",
            "address": "Saved directory address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
            "facilities": [{"name": "Emergency department"}],
        }
        options = [
            {
                "routeId": "shortest",
                "routeNumber": 1,
                "distanceMeters": 1800,
                "durationSeconds": 420,
                "geometry": [[75.91, 14.45], [75.92, 14.46]],
                "intersections": [],
                "description": "First road",
                "isShortestDistance": True,
                "isFastestTime": False,
            },
            {
                "routeId": "fastest",
                "routeNumber": 2,
                "distanceMeters": 2400,
                "durationSeconds": 300,
                "geometry": [[75.91, 14.45], [75.915, 14.455], [75.92, 14.46]],
                "intersections": [],
                "description": "Second road",
                "isShortestDistance": False,
                "isFastestTime": True,
            },
        ]
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(
                safer,
                "osrm_alternative_routes",
                return_value=(options, None),
            ) as route_service,
        ):
            directory.find_one.return_value = hospital_record
            response = self.client.get(
                f"/api/assignments/{assignment_id}/hospital-routes"
                f"?hospitalId={hospital_id}"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertTrue(payload["reporterSelected"])
        self.assertEqual(payload["hospital"]["name"], "Reporter Choice")
        self.assertEqual(
            payload["hospital"]["facilities"],
            [{"name": "Emergency department"}],
        )
        self.assertEqual(len(payload["routes"]), 2)
        self.assertTrue(payload["routes"][0]["isShortestDistance"])
        self.assertTrue(payload["routes"][1]["isFastestTime"])
        route_service.assert_called_once_with(
            (14.45, 75.91),
            (14.46, 75.92),
        )

    def test_osrm_alternative_routes_labels_shortest_and_fastest_and_handles_sparse_steps(self):
        osrm_response = {
            "code": "Ok",
            "routes": [
                {
                    "distance": 1200,
                    "duration": 300,
                    "geometry": {
                        "coordinates": [[75.91, 14.45], [75.92, 14.46]],
                    },
                    "legs": [{"summary": "Fast road", "steps": None}],
                },
                {
                    "distance": 900,
                    "duration": 450,
                    "geometry": {
                        "coordinates": [
                            [75.91, 14.45],
                            [75.915, 14.455],
                            [75.92, 14.46],
                        ],
                    },
                    "legs": None,
                },
                {
                    "distance": 1200,
                    "duration": 300,
                    "geometry": {
                        "coordinates": [[75.91, 14.45], [75.92, 14.46]],
                    },
                    "legs": [{"summary": "Duplicate path", "steps": []}],
                },
            ],
        }

        def external_json(request_object, timeout):
            self.assertIn("alternatives=true", request_object.full_url)
            self.assertIn("geometries=geojson", request_object.full_url)
            self.assertEqual(timeout, 12)
            return osrm_response, None

        with patch.object(safer, "external_json", side_effect=external_json):
            routes, error = safer.osrm_alternative_routes(
                (14.45, 75.91),
                (14.46, 75.92),
            )

        self.assertIsNone(error)
        self.assertEqual(len(routes), 2)
        self.assertTrue(routes[0]["isFastestTime"])
        self.assertFalse(routes[0]["isShortestDistance"])
        self.assertTrue(routes[1]["isShortestDistance"])
        self.assertFalse(routes[1]["isFastestTime"])
        self.assertEqual(routes[0]["description"], "Fast road")
        self.assertEqual(routes[1]["intersections"], [])

    def test_hospital_route_options_use_a_real_single_osrm_route_as_fallback(self):
        single_route = {
            "distanceMeters": 2100,
            "durationSeconds": 360,
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "intersections": [],
        }
        with (
            patch.object(
                safer,
                "osrm_alternative_routes",
                return_value=(None, "OSRM alternatives unavailable."),
            ),
            patch.object(safer, "osrm_route", return_value=(single_route, None)),
        ):
            routes, message, error = safer.osrm_hospital_route_options(
                (14.45, 75.91),
                (14.46, 75.92),
            )

        self.assertIsNone(error)
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0]["routeId"], safer.route_identifier(single_route["geometry"]))
        self.assertEqual(routes[0]["geometry"], single_route["geometry"])
        self.assertEqual(routes[0]["distanceMeters"], 2100)
        self.assertEqual(routes[0]["durationSeconds"], 360)
        self.assertTrue(routes[0]["isFallback"])
        self.assertFalse(routes[0]["isShortestDistance"])
        self.assertFalse(routes[0]["isFastestTime"])
        self.assertIn("single OSRM route", message)

    def test_hospital_route_api_keeps_the_saved_route_when_osrm_is_unavailable(self):
        assignment_id = "1" * 24
        emergency_id = "2" * 24
        hospital_id = ObjectId("3" * 24)
        saved_route = {
            "routeId": "saved-osrm-route",
            "routeNumber": 1,
            "distanceMeters": 2100,
            "durationSeconds": 360,
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "intersections": [],
        }
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Saved Hospital",
                "address": "Saved address",
                "latitude": 14.46,
                "longitude": 75.92,
            },
            "hospitalRoute": saved_route,
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": None,
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Saved Hospital",
            "address": "Saved address",
            "latitude": 14.46,
            "longitude": 75.92,
            "active": True,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(
                safer,
                "osrm_hospital_route_options",
                return_value=(None, None, "OSRM routing unavailable."),
            ),
        ):
            directory.find_one.return_value = hospital_record
            response = self.client.get(
                f"/api/assignments/{assignment_id}/hospital-routes"
                f"?hospitalId={hospital_id}"
            )

        self.assertEqual(response.status_code, 200)
        payload = response.get_json()
        self.assertEqual(payload["routes"][0]["routeId"], "saved-osrm-route")
        self.assertIn("previously confirmed", payload["message"])

    def test_hospital_route_comparison_and_confirmation_require_patient_pickup(self):
        assignment_id = "9" * 24
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "status": "Arrived",
        }
        with patch.object(safer, "assignments", assignments):
            comparison = self.client.get(
                f"/api/assignments/{assignment_id}/hospital-routes"
                "?hospitalId=" + "8" * 24
            )
            confirmation = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={
                    "hospitalId": "8" * 24,
                    "routeId": "selected-route",
                },
            )

        self.assertEqual(comparison.status_code, 409)
        self.assertIn("picked up", comparison.get_json()["message"].lower())
        self.assertEqual(confirmation.status_code, 409)
        self.assertIn("picked up", confirmation.get_json()["message"].lower())
        assignments.update_one.assert_not_called()

    def test_hospital_destination_requires_explicit_confirmation_before_routes(self):
        assignment_id = "a" * 24
        emergency_id = "b" * 24
        hospital_id = ObjectId("c" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        assignments.update_one.return_value.matched_count = 1
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": None,
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Saved Hospital",
            "address": "Verified address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
            "contactNumber": "1234567890",
            "active": True,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
        ):
            directory.find_one.return_value = hospital_record
            destination_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-destination",
                json={"hospitalId": str(hospital_id)},
            )

        self.assertEqual(destination_response.status_code, 200)
        saved = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(saved["destinationHospitalId"], str(hospital_id))
        self.assertEqual(saved["destinationHospital"]["contactNumber"], "1234567890")
        self.assertIn("route", destination_response.get_json()["message"].lower())

        assignments.find_one.return_value["destinationHospitalId"] = str(hospital_id)
        assignments.find_one.return_value["destinationHospital"] = (
            destination_response.get_json()["destinationHospital"]
        )
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
        ):
            route_response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={},
            )

        self.assertEqual(route_response.status_code, 400)
        self.assertIn("route", route_response.get_json()["message"].lower())
        self.assertEqual(assignments.update_one.call_count, 1)

    def test_admin_selected_osrm_route_geometry_is_saved_exactly(self):
        assignment_id = "6" * 24
        emergency_id = "5" * 24
        hospital_id = ObjectId("4" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Saved Hospital",
                "address": "Verified address",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
            },
        }
        assignments.update_one.return_value.matched_count = 1
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": None,
            "preferredHospitalId": None,
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Saved Hospital",
            "address": "Verified address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
        }
        selected_route = {
            "routeId": "selected-route",
            "routeNumber": 2,
            "distanceMeters": 2400,
            "durationSeconds": 300,
            "geometry": [[75.91, 14.45], [75.915, 14.455], [75.92, 14.46]],
            "intersections": [{"latitude": 14.455, "longitude": 75.915}],
            "description": "Selected road",
            "isShortestDistance": False,
            "isFastestTime": True,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(
                safer,
                "osrm_alternative_routes",
                return_value=([selected_route], None),
            ),
        ):
            directory.find_one.return_value = hospital_record
            response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={"routeId": "selected-route"},
            )

        self.assertEqual(response.status_code, 200)
        saved = assignments.update_one.call_args.args[1]["$set"]["hospitalRoute"]
        self.assertEqual(saved["routeId"], "selected-route")
        self.assertEqual(saved["routeNumber"], 2)
        self.assertEqual(saved["geometry"], selected_route["geometry"])
        self.assertEqual(saved["description"], "Selected road")
        self.assertTrue(saved["isFastestTime"])
        self.assertNotIn("status", assignments.update_one.call_args.args[1]["$set"])

    def test_unavailable_selected_osrm_route_is_not_replaced(self):
        assignment_id = "3" * 24
        emergency_id = "2" * 24
        hospital_id = ObjectId("1" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Saved Hospital",
                "address": "Verified address",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
            },
        }
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospital": None,
            "preferredHospitalId": None,
        }
        hospital_record = {
            "_id": hospital_id,
            "officialName": "Saved Hospital",
            "address": "Verified address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
            patch.object(safer, "osrm_alternative_routes", return_value=([], None)),
        ):
            directory.find_one.return_value = hospital_record
            response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-route",
                json={"routeId": "not-returned-by-osrm"},
            )

        self.assertEqual(response.status_code, 409)
        assignments.update_one.assert_not_called()

    def test_confirmation_cannot_override_reporter_selected_hospital(self):
        assignment_id = "5" * 24
        emergency_id = "6" * 24
        selected_id = ObjectId("7" * 24)
        other_id = ObjectId("8" * 24)
        selected = {
            "hospitalId": str(selected_id),
            "name": "Reporter-selected Hospital",
            "address": "Saved address",
            "latitude": 14.46,
            "longitude": 75.92,
            "hospitalType": "Government",
        }
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": ObjectId(assignment_id),
            "emergencyId": emergency_id,
            "status": "Picked Up",
        }
        assignments.update_one.return_value.matched_count = 1
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId(emergency_id),
            "latitude": 14.45,
            "longitude": 75.91,
            "preferredHospitalId": str(selected_id),
            "preferredHospital": selected,
        }
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "hospitals") as directory,
        ):
            directory.find_one.return_value = {
                "_id": selected_id,
                "officialName": "Reporter-selected Hospital",
                "address": "Saved address",
                "latitude": 14.46,
                "longitude": 75.92,
                "hospitalType": "Government",
            }
            response = self.client.post(
                f"/api/assignments/{assignment_id}/hospital-destination",
                json={"hospitalId": str(other_id)},
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("reporter-selected", response.get_json()["message"].lower())
        assignments.update_one.assert_not_called()

    def test_route_intersections_keep_osrm_direction_and_ignore_non_junctions(self):
        intersections = safer.route_intersections({
            "legs": [{
                "steps": [{
                    "intersections": [
                        {
                            "location": [75.92, 14.46],
                            "bearings": [0, 90, 180],
                            "out": 1,
                        },
                        {
                            "location": [75.93, 14.47],
                            "bearings": [0, 180],
                            "out": 1,
                        },
                    ],
                }],
            }],
        })

        self.assertEqual(len(intersections), 1)
        self.assertEqual(intersections[0]["direction"], "Eastbound")


if __name__ == "__main__":
    unittest.main()
