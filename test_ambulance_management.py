import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock, patch

import app as safer
from bson import BSON
from bson import ObjectId


class MockCursor:
    def __init__(self, items):
        self.items = items

    def sort(self, *args):
        return self

    def __iter__(self):
        return iter(self.items)


class MockTransaction:
    def __enter__(self):
        return self

    def __exit__(self, *_args):
        return False

    def with_transaction(self, callback):
        return callback(self)


class AmbulanceManagementTests(unittest.TestCase):
    def setUp(self):
        self.previous_testing = safer.app.config.get("TESTING", False)
        safer.app.config["TESTING"] = True
        self.client = safer.app.test_client()
        with self.client.session_transaction() as session:
            session["role"] = "admin"
            session["username"] = "test-admin"

    def tearDown(self):
        safer.app.config["TESTING"] = self.previous_testing

    def test_public_page_is_reporting_only_and_admin_pages_require_authentication(self):
        with self.client.session_transaction() as session:
            session.clear()

        homepage = self.client.get("/")
        ambulance_page = self.client.get("/ambulance.html")
        hospital_page = self.client.get("/hospital-navigation.html")
        directory_page = self.client.get("/hospital-management.html")
        dashboard_page = self.client.get("/admin-dashboard.html")
        login_page = self.client.get("/admin-login.html")
        style = self.client.get("/ambulance.css")
        private_file = self.client.get("/.env")

        self.assertEqual(homepage.status_code, 200)
        public_html = homepage.get_data(as_text=True)
        self.assertIn("Submit Emergency Report", public_html)
        self.assertIn("Admin Login", public_html)
        self.assertNotIn("Ambulance Management</a>", public_html)
        self.assertNotIn("Hospital Navigation</a>", public_html)
        self.assertNotIn("Hospital Directory</a>", public_html)
        self.assertNotIn("Ambulance Driver Login", public_html)
        self.assertEqual(ambulance_page.status_code, 302)
        self.assertEqual(hospital_page.status_code, 302)
        self.assertEqual(directory_page.status_code, 302)
        self.assertEqual(dashboard_page.status_code, 302)
        self.assertEqual(login_page.status_code, 200)
        self.assertEqual(style.status_code, 200)
        self.assertEqual(private_file.status_code, 404)
        for response in (
            homepage, ambulance_page, hospital_page, directory_page,
            dashboard_page, login_page, style, private_file,
        ):
            response.close()

        for path in (
            "/api/dashboard",
            "/api/ambulances",
            "/api/assignments",
            "/api/admin/hospitals",
            "/emergency-reports",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.client.get(path).status_code, 401)

        with self.client.session_transaction() as session:
            session["role"] = "driver"
        driver_page = self.client.get("/ambulance.html")
        driver_hospital_page = self.client.get("/hospital-navigation.html")
        self.assertEqual(driver_page.status_code, 200)
        self.assertEqual(driver_hospital_page.status_code, 302)
        driver_page.close()
        driver_hospital_page.close()

        with self.client.session_transaction() as session:
            session["role"] = "admin"
        for path in (
            "/admin-dashboard.html",
            "/ambulance.html",
            "/hospital-navigation.html",
            "/hospital-management.html",
        ):
            with self.subTest(authenticated_path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_admin_login_restores_a_session_for_management_pages(self):
        with self.client.session_transaction() as session:
            session.clear()

        with patch.dict(
            "os.environ",
            {"ADMIN_USERNAME": "test-admin", "ADMIN_PASSWORD": "test-password"},
        ):
            login = self.client.post("/api/login", json={
                "role": "admin",
                "username": "test-admin",
                "password": "test-password",
            })

        self.assertEqual(login.status_code, 200)
        self.assertEqual(login.get_json()["role"], "admin")
        for path in (
            "/admin-dashboard.html",
            "/ambulance.html",
            "/hospital-navigation.html",
            "/hospital-management.html",
        ):
            with self.subTest(authenticated_path=path):
                response = self.client.get(path)
                self.assertEqual(response.status_code, 200)
                response.close()

    def test_assignment_saves_ids_and_synchronizes_ambulance_status(self):
        emergency_id = "1" * 24
        ambulance_id = "2" * 24
        assignment_id = ObjectId("3" * 24)
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.46,
            "longitude": 75.92,
            "emergencyType": "Medical",
            "name": "Reporter",
            "location": "Davanagere",
        }
        ambulance = {
            "_id": ObjectId(ambulance_id),
            "active": True,
            "status": "Available",
            "driverId": "DRV001",
            "driverName": "Assigned Driver",
            "vehicleNumber": "KA-17-A-1001",
            "latitude": 14.45,
            "longitude": 75.91,
        }
        reports = Mock()
        reports.find_one.return_value = emergency
        reports.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.find_one.side_effect = [ambulance, ambulance]
        ambulances.update_one.return_value.matched_count = 1
        assignments = Mock()
        assignments.find_one.return_value = None
        assignments.insert_one.return_value.inserted_id = assignment_id
        transaction = MockTransaction()
        route = {
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "distanceMeters": 1200,
            "durationSeconds": 240,
        }
        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "osrm_route", return_value=(route, None)),
        ):
            response = self.client.post("/api/assignments", json={
                "emergencyId": emergency_id,
                "ambulanceId": ambulance_id,
            })

        self.assertEqual(response.status_code, 201)
        saved = response.get_json()["assignment"]
        self.assertEqual(saved["id"], str(assignment_id))
        self.assertEqual(saved["emergencyId"], emergency_id)
        self.assertEqual(saved["ambulanceId"], ambulance_id)
        self.assertEqual(saved["driverId"], "DRV001")
        self.assertEqual(saved["driverName"], "Assigned Driver")
        ambulance_update = ambulances.update_one.call_args.args[1]["$set"]
        self.assertEqual(ambulance_update["status"], "Assigned")
        self.assertEqual(ambulance_update["dutyStatus"], "On Duty")
        self.assertEqual(ambulance_update["availabilityStatus"], "Assigned / Busy")

    def test_public_emergency_submission_saves_pending_without_allocating(self):
        report_id = ObjectId("a" * 24)
        reports = Mock()
        reports.insert_one.return_value.inserted_id = report_id
        ambulances = Mock()
        assignments = Mock()
        with self.client.session_transaction() as session:
            session.clear()

        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulance_allocation_directory") as allocation,
            patch.object(safer, "osrm_route") as route_request,
        ):
            response = self.client.post("/submit-emergency", data={
                "reporterRole": "witness",
                "name": "Public Reporter",
                "phone": "5550100",
                "emergencyType": "Medical",
                "location": "14.46, 75.92",
            })

        self.assertEqual(response.status_code, 201)
        saved_report = reports.insert_one.call_args.args[0]
        self.assertEqual(saved_report["status"], "Pending")
        self.assertEqual(response.get_json()["id"], str(report_id))
        self.assertEqual(
            response.get_json()["dispatch"]["status"],
            "pending-allocation",
        )
        self.assertIn("no ambulance has been assigned", response.get_json()["dispatch"]["reason"])
        assignments.insert_one.assert_not_called()
        ambulances.update_one.assert_not_called()
        allocation.assert_not_called()
        route_request.assert_not_called()

    def test_active_assignment_overrides_stale_available_fields_in_dashboard_and_fleet_api(self):
        ambulance_id = ObjectId("4" * 24)
        ambulance = {
            "_id": ambulance_id,
            "vehicleNumber": "KA-17-A-1002",
            "status": "Available",
            "availabilityStatus": "Available",
            "dutyStatus": "On Duty",
            "active": True,
        }
        active_assignment = {
            "_id": ObjectId("5" * 24),
            "ambulanceId": str(ambulance_id),
            "status": "En Route",
        }
        ambulances = Mock()
        ambulances.find.return_value = MockCursor([ambulance])
        assignments = Mock()
        assignments.find.return_value = MockCursor([active_assignment])

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            dashboard = self.client.get("/api/dashboard")
            fleet = self.client.get("/api/ambulances")

        self.assertEqual(dashboard.status_code, 200)
        self.assertEqual(dashboard.get_json()["available"], 0)
        self.assertEqual(dashboard.get_json()["onDuty"], 1)
        self.assertEqual(dashboard.get_json()["activeAssignments"], 1)
        self.assertEqual(fleet.status_code, 200)
        self.assertEqual(fleet.get_json()[0]["status"], "Assigned / Busy")
        self.assertEqual(fleet.get_json()[0]["assignmentStatus"], "En Route")
        self.assertEqual(fleet.get_json()[0]["availabilityStatus"], "Assigned / Busy")

    def test_cancelled_assignment_does_not_keep_ambulance_busy(self):
        ambulance_id = ObjectId("6" * 24)
        ambulance = {
            "_id": ambulance_id,
            "vehicleNumber": "KA-17-A-1004",
            "status": "En Route",
            "active": True,
        }
        cancelled_assignment = {
            "_id": ObjectId("7" * 24),
            "ambulanceId": str(ambulance_id),
            "status": "Cancelled",
        }
        ambulances = Mock()
        ambulances.find.return_value = MockCursor([ambulance])
        assignments = Mock()
        assignments.find.return_value = MockCursor([cancelled_assignment])

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            dashboard = self.client.get("/api/dashboard")
            fleet = self.client.get("/api/ambulances")

        self.assertEqual(dashboard.get_json()["available"], 1)
        self.assertEqual(dashboard.get_json()["onDuty"], 0)
        self.assertEqual(dashboard.get_json()["activeAssignments"], 0)
        self.assertEqual(fleet.get_json()[0]["status"], "Available")
        self.assertIsNone(fleet.get_json()[0]["assignmentStatus"])

    def test_dashboard_fleet_and_allocation_use_the_same_ambulance_statuses(self):
        busy_id = ObjectId("1" * 24)
        available_id = ObjectId("2" * 24)
        maintenance_id = ObjectId("3" * 24)
        emergency_id = "4" * 24
        vehicles = [
            {
                "_id": busy_id,
                "vehicleNumber": "KA25AB158",
                "status": "Available",
                "active": True,
                "latitude": 14.45,
                "longitude": 75.91,
            },
            {
                "_id": available_id,
                "vehicleNumber": "KA25AB780",
                "status": "Available",
                "active": True,
                "latitude": 14.46,
                "longitude": 75.92,
            },
            {
                "_id": maintenance_id,
                "vehicleNumber": "KA25AB999",
                "status": "Maintenance",
                "active": True,
                "latitude": 14.47,
                "longitude": 75.93,
            },
        ]
        active_assignment = {
            "_id": ObjectId("5" * 24),
            "ambulanceId": str(busy_id),
            "status": "En Route",
        }
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.48,
            "longitude": 75.94,
        }
        ambulances = Mock()
        ambulances.find.return_value = MockCursor(vehicles)
        assignments = Mock()
        assignments.find.return_value = MockCursor([active_assignment])
        reports = Mock()
        reports.find_one.return_value = emergency
        route = {
            "geometry": [[75.92, 14.46], [75.94, 14.48]],
            "distanceMeters": 1200,
            "durationSeconds": 240,
        }
        travel = [{
            "distanceMeters": 1200,
            "durationSeconds": 240,
        }] * 3

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "reports", reports),
            patch.object(safer, "osrm_table_many_to_one", return_value=(travel, None)),
            patch.object(safer, "osrm_route", return_value=(route, None)),
        ):
            dashboard = self.client.get("/api/dashboard")
            fleet = self.client.get("/api/ambulances")
            allocation = self.client.get(
                f"/api/emergency-reports/{emergency_id}/recommendation"
            )

        self.assertEqual(dashboard.get_json()["total"], 3)
        self.assertEqual(dashboard.get_json()["available"], 1)
        self.assertEqual(dashboard.get_json()["onDuty"], 1)
        self.assertEqual(dashboard.get_json()["activeAssignments"], 1)
        fleet_by_id = {item["id"]: item for item in fleet.get_json()}
        directory_by_id = {
            item["id"]: item for item in allocation.get_json()["directory"]
        }
        expected = {
            str(busy_id): "Assigned / Busy",
            str(available_id): "Available",
            str(maintenance_id): "Maintenance",
        }
        for vehicle_id, status in expected.items():
            self.assertEqual(fleet_by_id[vehicle_id]["availabilityStatus"], status)
            self.assertEqual(directory_by_id[vehicle_id]["availabilityStatus"], status)
            self.assertEqual(directory_by_id[vehicle_id]["status"], status)
        self.assertFalse(directory_by_id[str(busy_id)]["eligibleForAssignment"])
        self.assertTrue(directory_by_id[str(available_id)]["eligibleForAssignment"])
        self.assertFalse(directory_by_id[str(maintenance_id)]["eligibleForAssignment"])

    def test_dashboard_does_not_count_available_vehicles_as_on_duty(self):
        assigned_id = ObjectId("a" * 24)
        ambulances = Mock()
        ambulances.find.return_value = MockCursor([
            {"_id": assigned_id, "status": "Assigned", "active": True},
            {"_id": ObjectId("b" * 24), "status": "Available", "active": True},
            {"_id": ObjectId("c" * 24), "status": "Maintenance", "active": True},
            {"_id": ObjectId("e" * 24), "status": "Available", "active": False},
        ])
        assignments = Mock()
        assignments.find.return_value = MockCursor([
            {"_id": ObjectId("d" * 24), "ambulanceId": str(assigned_id), "status": "Assigned"},
        ])

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            response = self.client.get("/api/dashboard")
            fleet = self.client.get("/api/ambulances")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["total"], 4)
        self.assertEqual(response.get_json()["active"], 3)
        self.assertEqual(response.get_json()["available"], 1)
        self.assertEqual(response.get_json()["onDuty"], 1)
        self.assertEqual(response.get_json()["activeAssignments"], 1)
        self.assertEqual(len(fleet.get_json()), 4)
        inactive = next(item for item in fleet.get_json() if item["active"] is False)
        self.assertEqual(inactive["availabilityStatus"], "Inactive")

    def test_assignment_transaction_rejects_ambulance_with_an_active_assignment(self):
        emergency_id = "9" * 24
        ambulance_id = "a" * 24
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        ambulance = {
            "_id": ObjectId(ambulance_id),
            "active": True,
            "status": "Available",
            "driverId": "DRV001",
            "driverName": "Assigned Driver",
            "vehicleNumber": "KA-17-A-1003",
            "latitude": 14.45,
            "longitude": 75.91,
        }
        reports = Mock()
        reports.find_one.return_value = emergency
        ambulances = Mock()
        ambulances.find_one.side_effect = [ambulance, ambulance]
        assignments = Mock()
        assignments.find_one.side_effect = [
            None,
            {"_id": ObjectId("b" * 24)},
        ]
        transaction = MockTransaction()
        route = {
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "distanceMeters": 1200,
            "durationSeconds": 240,
        }
        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "osrm_route", return_value=(route, None)),
        ):
            response = self.client.post("/api/assignments", json={
                "emergencyId": emergency_id,
                "ambulanceId": ambulance_id,
            })

        self.assertEqual(response.status_code, 409)
        reports.update_one.assert_not_called()
        ambulances.update_one.assert_not_called()
        assignments.insert_one.assert_not_called()

    def test_assignment_rejects_missing_or_invalid_osrm_routes(self):
        emergency_id = "1" * 24
        ambulance_id = "2" * 24
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        ambulance = {
            "_id": ObjectId(ambulance_id),
            "active": True,
            "status": "Available",
            "driverId": "DRV001",
            "driverName": "Test Driver",
            "vehicleNumber": "KA-17-TEST",
            "latitude": 14.45,
            "longitude": 75.91,
        }
        cases = (
            (None, "OSRM route unavailable."),
            ({
                "geometry": [[75.91, 14.45]],
                "distanceMeters": 1200,
                "durationSeconds": 240,
            }, None),
        )

        for route, route_error in cases:
            with self.subTest(route=route):
                reports = Mock()
                reports.find_one.return_value = emergency
                ambulances = Mock()
                ambulances.find_one.side_effect = [ambulance, ambulance]
                assignments = Mock()
                with (
                    patch.object(safer, "reports", reports),
                    patch.object(safer, "ambulances", ambulances),
                    patch.object(safer, "assignments", assignments),
                    patch.object(safer, "osrm_route", return_value=(route, route_error)),
                ):
                    response = self.client.post("/api/assignments", json={
                        "emergencyId": emergency_id,
                        "ambulanceId": ambulance_id,
                    })

                self.assertEqual(response.status_code, 503)
                self.assertIn("route", response.get_json()["message"].lower())
                reports.update_one.assert_not_called()
                ambulances.update_one.assert_not_called()
                assignments.insert_one.assert_not_called()

    def test_driver_status_update_keeps_assigned_ambulance_busy(self):
        ambulance_id = "c" * 24
        assignment_id = ObjectId("d" * 24)
        assignment = {
            "_id": assignment_id,
            "ambulanceId": ambulance_id,
            "emergencyId": "e" * 24,
            "driverId": "DRV002",
            "status": "Accepted",
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV002"
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "now", return_value="2026-01-02T03:04:05+00:00"),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "En Route",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["timestampRecorded"])
        assignment_update = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(
            assignment_update["enRouteAt"],
            datetime(2026, 1, 2, 3, 4, 5, tzinfo=timezone.utc),
        )
        self.assertIsInstance(assignment_update["enRouteAt"], datetime)
        self.assertEqual(
            assignment_update["updatedAt"],
            "2026-01-02T03:04:05+00:00",
        )
        self.assertEqual(
            assignments.find_one.call_args.args[0]["_id"],
            assignment_id,
        )
        self.assertEqual(
            assignments.update_one.call_args.args[0]["_id"],
            assignment_id,
        )
        update = ambulances.update_one.call_args.args[1]["$set"]
        self.assertEqual(update["status"], "En Route")
        self.assertEqual(update["availabilityStatus"], "Assigned / Busy")
        self.assertEqual(update["dutyStatus"], "On Duty")
        allowed_vehicle_statuses = ambulances.update_one.call_args.args[0]["status"]["$in"]
        self.assertIn("Available", allowed_vehicle_statuses)

    def test_driver_arrival_status_records_arrived_at_without_replacing_en_route_time(self):
        assignment_id = ObjectId("d" * 24)
        en_route_at = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        assignment = {
            "_id": assignment_id,
            "ambulanceId": "c" * 24,
            "emergencyId": "e" * 24,
            "driverId": "DRV002",
            "status": "En Route",
            "enRouteAt": en_route_at,
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV002"
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "now", return_value="2026-01-02T03:12:34+00:00"),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Arrived",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.get_json()["timestampRecorded"])
        update = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(
            update["arrivedAt"],
            datetime(2026, 1, 2, 3, 12, 34, tzinfo=timezone.utc),
        )
        self.assertEqual(update["updatedAt"], "2026-01-02T03:12:34+00:00")
        self.assertEqual(
            assignments.find_one.call_args.args[0]["_id"],
            assignment_id,
        )
        self.assertNotIn("enRouteAt", update)

    def test_driver_timestamp_updates_use_same_assignment_and_preserve_first_events(self):
        assignment_id = ObjectId("8" * 24)
        assignment = {
            "_id": assignment_id,
            "ambulanceId": "7" * 24,
            "emergencyId": "6" * 24,
            "driverId": "DRV007",
            "status": "Accepted",
        }
        assignments = Mock()

        def find_one(query, **_kwargs):
            if (
                query.get("_id") == assignment_id
                and query.get("driverId") == "DRV007"
                and assignment["status"] not in query["status"]["$nin"]
            ):
                return dict(assignment)
            return None

        def update_one(query, update, **_kwargs):
            if (
                query.get("_id") == assignment_id
                and query.get("driverId") == "DRV007"
                and query.get("status") == assignment["status"]
            ):
                assignment.update(update["$set"])
                return Mock(matched_count=1)
            return Mock(matched_count=0)

        assignments.find_one.side_effect = find_one
        assignments.update_one.side_effect = update_one
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV007"

        server_times = iter([
            "2026-01-02T03:00:00+00:00",
            "2026-01-02T03:00:01+00:00",
            "2026-01-02T03:00:02+00:00",
            "2026-01-02T03:00:30+00:00",
            "2026-01-02T03:00:31+00:00",
            "2026-01-02T03:05:00+00:00",
            "2026-01-02T03:05:01+00:00",
            "2026-01-02T03:05:02+00:00",
            "2026-01-02T03:06:00+00:00",
            "2026-01-02T03:06:01+00:00",
        ])
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "now", side_effect=lambda: next(server_times)),
        ):
            start = self.client.patch(
                "/api/driver/status",
                json={"assignmentId": str(assignment_id), "status": "En Route"},
            )
            duplicate_start = self.client.patch(
                "/api/driver/status",
                json={"assignmentId": str(assignment_id), "status": "En Route"},
            )
            arrived = self.client.patch(
                "/api/driver/status",
                json={"assignmentId": str(assignment_id), "status": "Arrived"},
            )
            duplicate_arrival = self.client.patch(
                "/api/driver/status",
                json={"assignmentId": str(assignment_id), "status": "Arrived"},
            )

        self.assertTrue(start.get_json()["timestampRecorded"])
        self.assertFalse(duplicate_start.get_json()["timestampRecorded"])
        self.assertTrue(arrived.get_json()["timestampRecorded"])
        self.assertFalse(duplicate_arrival.get_json()["timestampRecorded"])
        self.assertEqual(
            assignment["enRouteAt"],
            datetime(2026, 1, 2, 3, 0, 1, tzinfo=timezone.utc),
        )
        self.assertEqual(
            assignment["arrivedAt"],
            datetime(2026, 1, 2, 3, 5, 1, tzinfo=timezone.utc),
        )
        bson_assignment = BSON(BSON.encode(assignment)).decode()
        self.assertIsInstance(bson_assignment["enRouteAt"], datetime)
        self.assertIsInstance(bson_assignment["arrivedAt"], datetime)
        duration_seconds = (
            bson_assignment["arrivedAt"] - bson_assignment["enRouteAt"]
        ).total_seconds()
        self.assertEqual(duration_seconds, 300)
        self.assertGreater(duration_seconds, 0)
        self.assertEqual(
            [call.args[0]["_id"] for call in assignments.find_one.call_args_list],
            [assignment_id] * 4,
        )
        self.assertEqual(
            [call.args[0]["_id"] for call in assignments.update_one.call_args_list],
            [assignment_id] * 4,
        )

    def test_driver_status_requires_a_valid_assignment_id(self):
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV009"
        assignments = Mock()
        with patch.object(safer, "assignments", assignments):
            missing_id = self.client.patch(
                "/api/driver/status",
                json={"status": "En Route"},
            )
            invalid_id = self.client.patch(
                "/api/driver/status",
                json={"assignmentId": "invalid", "status": "Arrived"},
            )

        self.assertEqual(missing_id.status_code, 400)
        self.assertEqual(invalid_id.status_code, 400)
        assignments.find_one.assert_not_called()

    def test_route_simulation_records_arrival_without_marking_patient_picked_up(self):
        assignment_id = ObjectId("5" * 24)
        en_route_at = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        assignment = {
            "_id": assignment_id,
            "ambulanceId": "4" * 24,
            "driverId": "DRV008",
            "status": "En Route",
            "enRouteAt": en_route_at,
            "route": [[75.91, 14.45], [75.92, 14.46]],
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment

        def update_one(_query, update, **_kwargs):
            assignment.update(update["$set"])
            return Mock(matched_count=1)

        assignments.update_one.side_effect = update_one
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        server_times = iter([
            "2026-01-02T03:06:00+00:00",
            "2026-01-02T03:06:01+00:00",
            "2026-01-02T03:06:02+00:00",
            "2026-01-02T03:06:03+00:00",
            "2026-01-02T03:06:04+00:00",
        ])
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV008"
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "now", side_effect=lambda: next(server_times)),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "source": "route-simulation",
                    "status": "Arrived",
                },
            )
            pickup_response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "Arrived")
        self.assertEqual(assignment["pickupSource"], "driver-simulation")
        self.assertEqual(assignment["simulationArrivedAt"], assignment["arrivedAt"])
        self.assertGreater(assignment["arrivedAt"], assignment["enRouteAt"])
        self.assertEqual(pickup_response.status_code, 200)
        self.assertEqual(pickup_response.get_json()["status"], "Picked Up")
        self.assertEqual(assignment["status"], "Picked Up")

    def test_arrival_confirmation_requires_prior_en_route_timestamp(self):
        assignment_id = ObjectId("9" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": assignment_id,
            "driverId": "DRV010",
            "ambulanceId": "8" * 24,
            "status": "Accepted",
        }
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV010"
        with patch.object(safer, "assignments", assignments):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Arrived",
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("Confirm En Route", response.get_json()["message"])
        assignments.update_one.assert_not_called()

    def test_pickup_simulation_cannot_bypass_driver_timestamp_confirmations(self):
        assignment_id = ObjectId("a" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": assignment_id,
            "driverId": "DRV011",
            "ambulanceId": "b" * 24,
            "status": "Accepted",
        }
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV011"
        with patch.object(safer, "assignments", assignments):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "source": "pickup-simulation",
                    "status": "Picked Up",
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("Confirm En Route and Arrived", response.get_json()["message"])
        assignments.update_one.assert_not_called()

    def test_admin_pickup_simulation_saves_assignment_once_and_enables_hospital_navigation(self):
        assignment_id = ObjectId("f" * 24)
        ambulance_id = "1" * 24
        persisted_assignment = {
            "_id": assignment_id,
            "ambulanceId": ambulance_id,
            "emergencyId": "2" * 24,
            "driverId": "DRV003",
            "status": "Assigned",
            "route": [[75.91, 14.45], [75.92, 14.46]],
        }
        assignments = Mock()

        def find_one(query, *args, **kwargs):
            if query.get("_id") != assignment_id:
                return None
            if query.get("status", {}).get("$nin"):
                return (
                    dict(persisted_assignment)
                    if persisted_assignment["status"] not in query["status"]["$nin"]
                    else None
                )
            return dict(persisted_assignment)

        def update_one(query, update, **kwargs):
            if (
                query.get("_id") == assignment_id
                and query.get("status") == persisted_assignment["status"]
            ):
                persisted_assignment.update(update["$set"])
                return Mock(matched_count=1)
            return Mock(matched_count=0)

        assignments.find_one.side_effect = find_one
        assignments.update_one.side_effect = update_one
        assignments.find.side_effect = lambda *args, **kwargs: MockCursor([
            dict(persisted_assignment),
        ])
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        hospitals = Mock()
        hospitals.find.return_value = MockCursor([])
        reports = Mock()
        reports.find_one.return_value = {
            "_id": ObjectId("2" * 24),
            "latitude": 14.46,
            "longitude": 75.92,
            "emergencyType": "Medical",
        }
        transaction = MockTransaction()
        base_time = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        clock_ticks = iter(range(100))

        def deterministic_now():
            return (base_time + timedelta(seconds=next(clock_ticks))).isoformat()

        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "hospitals", hospitals),
            patch.object(safer, "reports", reports),
            patch.object(safer.client, "start_session", return_value=transaction),
            patch.object(safer, "now", side_effect=deterministic_now),
        ):
            start_response = self.client.post(
                f"/api/assignments/{assignment_id}/pickup-simulation/start",
            )
            simulation_id = start_response.get_json()["simulationId"]
            duplicate_start_response = self.client.post(
                f"/api/assignments/{assignment_id}/pickup-simulation/start",
            )
            self.assertEqual(persisted_assignment["status"], "En Route")
            arrival_response = self.client.post(
                f"/api/assignments/{assignment_id}/pickup-simulation/arrived",
                json={"simulationId": simulation_id},
            )
            self.assertEqual(arrival_response.status_code, 200, arrival_response.get_json())
            self.assertEqual(persisted_assignment["status"], "Arrived")
            hospital_navigation_before_pickup = self.client.get(
                f"/api/assignments/{assignment_id}/hospitals",
            )
            with self.client.session_transaction() as session:
                session["role"] = "driver"
                session["driverId"] = "DRV003"
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                },
            )
            with self.client.session_transaction() as session:
                session["role"] = "admin"
                session["username"] = "test-admin"
            refreshed_assignments = self.client.get("/api/assignments")
            hospital_navigation = self.client.get(
                f"/api/assignments/{assignment_id}/hospitals",
            )
            with self.client.session_transaction() as session:
                session["role"] = "driver"
                session["driverId"] = "DRV003"
            duplicate_response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                },
            )

        self.assertEqual(start_response.status_code, 200)
        self.assertEqual(duplicate_start_response.status_code, 409)
        self.assertEqual(arrival_response.status_code, 200)
        self.assertEqual(arrival_response.get_json()["status"], "Arrived")
        self.assertEqual(hospital_navigation_before_pickup.status_code, 409)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "Picked Up")
        self.assertFalse(response.get_json()["alreadySaved"])
        self.assertNotIn("enRouteAt", persisted_assignment)
        self.assertNotIn("arrivedAt", persisted_assignment)
        self.assertIsInstance(persisted_assignment["simulationEnRouteAt"], datetime)
        self.assertIsInstance(persisted_assignment["simulationArrivedAt"], datetime)
        self.assertGreater(
            persisted_assignment["simulationArrivedAt"],
            persisted_assignment["simulationEnRouteAt"],
        )
        self.assertEqual(persisted_assignment["pickupSource"], "admin-simulation")
        self.assertEqual(
            assignments.update_one.call_args.args[1]["$set"]["status"],
            "Picked Up",
        )
        self.assertNotIn(
            "enRouteAt",
            assignments.update_one.call_args.args[1]["$set"],
        )
        self.assertNotIn(
            "arrivedAt",
            assignments.update_one.call_args.args[1]["$set"],
        )
        self.assertEqual(ambulances.update_one.call_count, 3)
        self.assertEqual(refreshed_assignments.status_code, 200)
        self.assertEqual(
            refreshed_assignments.headers.get("Cache-Control"),
            "no-store",
        )
        self.assertEqual(refreshed_assignments.get_json()[0]["status"], "Picked Up")
        self.assertEqual(persisted_assignment["status"], "Picked Up")
        self.assertEqual(hospital_navigation.status_code, 200)
        self.assertIn("hospitalDirectory", hospital_navigation.get_json())
        reports.update_one.assert_not_called()
        self.assertEqual(duplicate_response.status_code, 200)
        self.assertTrue(duplicate_response.get_json()["alreadySaved"])
        self.assertEqual(assignments.update_one.call_count, 3)

    def test_admin_demo_pickup_records_simulation_timestamp(self):
        assignment_id = ObjectId("c" * 24)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": assignment_id,
            "ambulanceId": "d" * 24,
            "driverId": "DRV012",
            "status": "Arrived",
            "pickupSource": "admin-simulation",
            "pickupSimulationId": "demo-run",
            "simulationEnRouteAt": datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc),
            "simulationArrivedAt": datetime(2026, 1, 2, 3, 5, tzinfo=timezone.utc),
        }
        assignments.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                    "source": "pickup-simulation",
                    "simulationId": "demo-run",
                },
            )

        self.assertEqual(response.status_code, 200, response.get_json())
        self.assertEqual(response.get_json()["status"], "Picked Up")
        self.assertIn("simulationPickedUpAt", response.get_json())
        saved = assignments.update_one.call_args.args[1]["$set"]
        self.assertEqual(saved["status"], "Picked Up")
        self.assertIsInstance(saved["simulationPickedUpAt"], datetime)
        self.assertEqual(saved["simulationPickedUpAt"].utcoffset().total_seconds(), 0)
        self.assertNotIn("pickedUpAt", saved)

    def test_driver_pickup_keeps_real_timestamps_and_does_not_add_simulation_data(self):
        assignment_id = ObjectId("9" * 24)
        en_route_at = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        arrived_at = datetime(2026, 1, 2, 3, 5, tzinfo=timezone.utc)
        assignment = {
            "_id": assignment_id,
            "ambulanceId": "8" * 24,
            "emergencyId": "7" * 24,
            "driverId": "DRV009",
            "status": "Arrived",
            "enRouteAt": en_route_at,
            "arrivedAt": arrived_at,
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        assignments.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        transaction = MockTransaction()
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV009"
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer.client, "start_session", return_value=transaction),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                },
            )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(assignments.update_one.call_args.args[1]["$set"]["status"], "Picked Up")
        self.assertNotIn(
            "simulationEnRouteAt",
            assignments.update_one.call_args.args[1]["$set"],
        )
        self.assertNotIn(
            "simulationArrivedAt",
            assignments.update_one.call_args.args[1]["$set"],
        )
        self.assertNotIn("pickupSource", assignments.update_one.call_args.args[1]["$set"])
        self.assertEqual(assignment["enRouteAt"], en_route_at)
        self.assertEqual(assignment["arrivedAt"], arrived_at)

    def test_driver_assignment_refresh_returns_persisted_pickup_status_without_caching(self):
        assignment = {
            "_id": ObjectId("3" * 24),
            "driverId": "DRV005",
            "ambulanceId": "4" * 24,
            "status": "Picked Up",
        }
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV005"
        assignments = Mock()
        assignments.find_one.return_value = assignment

        with patch.object(safer, "assignments", assignments):
            response = self.client.get("/api/driver/assignment")

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.get_json()["status"], "Picked Up")
        self.assertFalse(response.get_json()["mlTravelTimePrediction"]["available"])
        self.assertEqual(response.headers.get("Cache-Control"), "no-store")

    def test_driver_cannot_confirm_pickup_before_arrival(self):
        assignment_id = ObjectId("6" * 24)
        en_route_at = datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc)
        assignments = Mock()
        assignments.find_one.return_value = {
            "_id": assignment_id,
            "ambulanceId": "7" * 24,
            "driverId": "DRV004",
            "status": "En Route",
            "enRouteAt": en_route_at,
        }
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV004"
        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer.client, "start_session", return_value=MockTransaction()),
        ):
            response = self.client.patch(
                "/api/driver/status",
                json={
                    "assignmentId": str(assignment_id),
                    "status": "Picked Up",
                },
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("Confirm arrival", response.get_json()["message"])
        assignments.update_one.assert_not_called()

    def test_editing_unassigned_ambulance_to_available_persists_all_status_fields(self):
        ambulance_id = "6" * 24
        ambulances = Mock()
        ambulances.find_one.return_value = {
            "_id": ObjectId(ambulance_id),
            "status": "Assigned",
            "active": True,
        }
        ambulances.update_one.return_value.matched_count = 1
        assignments = Mock()
        assignments.find_one.return_value = None

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            response = self.client.patch(
                f"/api/ambulances/{ambulance_id}",
                json={"status": "Available"},
            )

        self.assertEqual(response.status_code, 200)
        update = ambulances.update_one.call_args.args[1]["$set"]
        self.assertEqual(update["status"], "Available")
        self.assertEqual(update["dutyStatus"], "On Duty")
        self.assertEqual(update["availabilityStatus"], "Available")

    def test_active_assignment_prevents_marking_ambulance_available(self):
        ambulance_id = "7" * 24
        ambulances = Mock()
        ambulances.find_one.return_value = {
            "_id": ObjectId(ambulance_id),
            "status": "Assigned",
            "active": True,
        }
        assignments = Mock()
        assignments.find_one.return_value = {"_id": ObjectId("8" * 24)}

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            response = self.client.patch(
                f"/api/ambulances/{ambulance_id}",
                json={"status": "Available"},
            )

        self.assertEqual(response.status_code, 409)
        ambulances.update_one.assert_not_called()

    def test_ambulance_coordinate_pair_is_saved_and_returned_from_fleet(self):
        ambulance_id = "8" * 24
        ambulance = {
            "_id": ObjectId(ambulance_id),
            "active": True,
            "status": "Available",
        }
        saved_ambulance = {
            **ambulance,
            "vehicleNumber": "KA25AB158",
            "latitude": 14.4632,
            "longitude": 75.9234,
        }
        ambulances = Mock()
        ambulances.find_one.return_value = ambulance
        ambulances.update_one.return_value.matched_count = 1
        ambulances.find.return_value = MockCursor([saved_ambulance])
        assignments = Mock()
        assignments.find.return_value = MockCursor([])

        with (
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
        ):
            response = self.client.patch(
                f"/api/ambulances/{ambulance_id}",
                json={
                    "latitude": 14.4632,
                    "longitude": 75.9234,
                },
            )
            fleet = self.client.get("/api/ambulances")

        self.assertEqual(response.status_code, 200)
        saved_coordinates = ambulances.update_one.call_args.args[1]["$set"]
        self.assertEqual(saved_coordinates["latitude"], 14.4632)
        self.assertEqual(saved_coordinates["longitude"], 75.9234)
        self.assertEqual(fleet.get_json()[0]["latitude"], 14.4632)
        self.assertEqual(fleet.get_json()[0]["longitude"], 75.9234)

    def test_ambulance_coordinate_update_rejects_a_partial_pair(self):
        ambulance_id = "9" * 24
        ambulances = Mock()
        ambulances.find_one.return_value = {
            "_id": ObjectId(ambulance_id),
            "active": True,
            "status": "Available",
        }
        with patch.object(safer, "ambulances", ambulances):
            response = self.client.patch(
                f"/api/ambulances/{ambulance_id}",
                json={"latitude": 14.4632},
            )

        self.assertEqual(response.status_code, 400)
        self.assertIn("together", response.get_json()["message"])
        ambulances.update_one.assert_not_called()

    def test_recommendation_routes_from_saved_ambulance_coordinates(self):
        emergency_id = "a" * 24
        ambulance_id = ObjectId("b" * 24)
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        ambulance = {
            "_id": ambulance_id,
            "vehicleNumber": "KA25AB780",
            "driverName": "Saved Driver",
            "currentLocation": "Vinobanagara, Davanagere",
            "latitude": 14.45,
            "longitude": 75.91,
            "status": "Available",
            "active": True,
        }
        reports = Mock()
        reports.find_one.return_value = emergency
        ambulances = Mock()
        ambulances.find.return_value = MockCursor([ambulance])
        assignments = Mock()
        assignments.find.return_value = MockCursor([])
        route = {
            "geometry": [[75.91, 14.45], [75.92, 14.46]],
            "distanceMeters": 1200,
            "durationSeconds": 240,
        }
        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(
                safer,
                "osrm_table_many_to_one",
                return_value=([{
                    "distanceMeters": 1200,
                    "durationSeconds": 240,
                }], None),
            ),
            patch.object(safer, "osrm_route", return_value=(route, None)) as route_request,
        ):
            response = self.client.get(
                f"/api/emergency-reports/{emergency_id}/recommendation"
            )

        self.assertEqual(response.status_code, 200)
        route_request.assert_called_once_with(
            (14.45, 75.91),
            (14.46, 75.92),
        )
        candidate = response.get_json()["candidates"][0]
        self.assertEqual(candidate["latitude"], 14.45)
        self.assertEqual(candidate["longitude"], 75.91)
        self.assertEqual(candidate["estimatedTravelSeconds"], 240)

    def test_recommendation_ignores_table_eta_without_a_valid_osrm_route(self):
        emergency_id = "e" * 24
        ambulance = {
            "_id": ObjectId("f" * 24),
            "vehicleNumber": "KA25AB780",
            "driverName": "Saved Driver",
            "latitude": 14.45,
            "longitude": 75.91,
            "status": "Available",
            "active": True,
        }
        with (
            patch.object(safer, "reports") as reports,
            patch.object(safer, "ambulances") as ambulances,
            patch.object(safer, "assignments") as assignments,
            patch.object(
                safer,
                "osrm_table_many_to_one",
                return_value=([{
                    "distanceMeters": 1200,
                    "durationSeconds": 240,
                }], None),
            ),
            patch.object(
                safer,
                "osrm_route",
                return_value=(None, "OSRM road routing is temporarily unavailable."),
            ),
        ):
            reports.find_one.return_value = {
                "_id": ObjectId(emergency_id),
                "status": "Pending",
                "latitude": 14.46,
                "longitude": 75.92,
            }
            ambulances.find.return_value = MockCursor([ambulance])
            assignments.find.return_value = MockCursor([])
            response = self.client.get(
                f"/api/emergency-reports/{emergency_id}/recommendation"
            )

        self.assertEqual(response.status_code, 200)
        result = response.get_json()
        self.assertIsNone(result["recommendedAmbulanceId"])
        self.assertEqual(result["candidates"][0]["estimatedTravelSeconds"], 240)
        self.assertEqual(
            result["candidates"][0]["routeError"],
            "OSRM road routing is temporarily unavailable.",
        )

    def test_recommendation_does_not_calculate_eta_without_saved_coordinates(self):
        emergency_id = "c" * 24
        emergency = {
            "_id": ObjectId(emergency_id),
            "status": "Pending",
            "latitude": 14.46,
            "longitude": 75.92,
        }
        ambulance = {
            "_id": ObjectId("d" * 24),
            "vehicleNumber": "KA25AB158",
            "driverName": "Suresh",
            "currentLocation": "Nituvalli, Davanagere",
            "latitude": None,
            "longitude": None,
            "status": "Available",
            "active": True,
        }
        reports = Mock()
        reports.find_one.return_value = emergency
        ambulances = Mock()
        ambulances.find.return_value = MockCursor([ambulance])
        assignments = Mock()
        assignments.find.return_value = MockCursor([])
        with (
            patch.object(safer, "reports", reports),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "osrm_table_many_to_one") as table_request,
            patch.object(safer, "osrm_route") as route_request,
        ):
            response = self.client.get(
                f"/api/emergency-reports/{emergency_id}/recommendation"
            )

        self.assertEqual(response.status_code, 200)
        candidate = response.get_json()["candidates"][0]
        self.assertIsNone(candidate["estimatedTravelSeconds"])
        self.assertIsNone(candidate["roadDistanceMeters"])
        self.assertEqual(
            candidate["routeError"],
            "Saved ambulance coordinates are missing.",
        )
        table_request.assert_not_called()
        route_request.assert_not_called()

    def test_completing_assignment_releases_ambulance_and_completes_emergency(self):
        assignment_id = ObjectId("9" * 24)
        ambulance_id = ObjectId("a" * 24)
        emergency_id = ObjectId("b" * 24)
        hospital_id = ObjectId("c" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "ambulanceId": str(ambulance_id),
            "emergencyId": str(emergency_id),
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Central Hospital",
                "address": "Central Hospital, Davanagere",
                "latitude": 14.47,
                "longitude": 75.93,
            },
            "hospitalRoute": [[75.91, 14.45], [75.93, 14.47]],
            "hospitalNotification": {
                "notificationId": str(assignment_id),
                "hospitalId": str(hospital_id),
                "hospitalName": "Central Hospital",
                "status": "Arrived",
                "arrivedAt": (
                    datetime.now(timezone.utc) - timedelta(seconds=12)
                ).isoformat(),
            },
        }
        assignments = Mock()
        assignments.find_one.side_effect = [
            assignment,
            {
                **assignment,
                "status": "Completed",
                "arrivalConfirmed": True,
                "hospitalNotification": {
                    **assignment["hospitalNotification"],
                    "status": "Arrived",
                },
            },
        ]
        assignments.update_one.return_value.matched_count = 1
        ambulances = Mock()
        ambulances.update_one.return_value.matched_count = 1
        reports = Mock()
        transaction = MockTransaction()

        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "reports", reports),
            patch.object(safer.client, "start_session", return_value=transaction),
        ):
            response = self.client.post(f"/api/assignments/{assignment_id}/complete")
            repeated_response = self.client.post(
                f"/api/assignments/{assignment_id}/complete"
            )

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.get_json()["alreadyCompleted"])
        self.assertEqual(response.get_json()["hospitalNotification"]["status"], "Arrived")
        self.assertEqual(
            assignments.update_one.call_args.args[1]["$set"]["status"],
            "Completed",
        )
        self.assertEqual(
            assignments.update_one.call_args.args[1]["$set"]["hospitalNotification"]["status"],
            "Arrived",
        )
        ambulance_update = ambulances.update_one.call_args.args[1]["$set"]
        self.assertEqual(ambulance_update["status"], "Available")
        self.assertEqual(ambulance_update["availabilityStatus"], "Available")
        self.assertEqual(ambulance_update["dutyStatus"], "On Duty")
        self.assertEqual(
            ambulance_update["currentLocation"],
            "Central Hospital, Davanagere",
        )
        self.assertEqual(ambulance_update["latitude"], 14.47)
        self.assertEqual(ambulance_update["longitude"], 75.93)
        self.assertEqual(
            reports.update_one.call_args.args[1]["$set"]["status"],
            "Completed",
        )

        self.assertEqual(repeated_response.status_code, 200)
        self.assertTrue(repeated_response.get_json()["alreadyCompleted"])
        self.assertEqual(assignments.update_one.call_count, 1)
        self.assertEqual(ambulances.update_one.call_count, 1)
        self.assertEqual(reports.update_one.call_count, 1)

    def test_completion_cannot_release_ambulance_during_arrival_hold(self):
        assignment_id = ObjectId("d" * 24)
        ambulance_id = ObjectId("e" * 24)
        hospital_id = ObjectId("f" * 24)
        assignment = {
            "_id": assignment_id,
            "status": "Picked Up",
            "ambulanceId": str(ambulance_id),
            "destinationHospitalId": str(hospital_id),
            "destinationHospital": {
                "hospitalId": str(hospital_id),
                "name": "Central Hospital",
                "address": "Central Hospital, Davanagere",
                "latitude": 14.47,
                "longitude": 75.93,
            },
            "hospitalRoute": [[75.91, 14.45], [75.93, 14.47]],
            "hospitalNotification": {
                "hospitalId": str(hospital_id),
                "status": "Arrived",
                "arrivedAt": (
                    datetime.now(timezone.utc) - timedelta(seconds=5)
                ).isoformat(),
            },
        }
        assignments = Mock()
        assignments.find_one.return_value = assignment
        ambulances = Mock()
        reports = Mock()
        transaction = MockTransaction()

        with (
            patch.object(safer, "assignments", assignments),
            patch.object(safer, "ambulances", ambulances),
            patch.object(safer, "reports", reports),
            patch.object(safer.client, "start_session", return_value=transaction),
        ):
            response = self.client.post(f"/api/assignments/{assignment_id}/complete")

        self.assertEqual(response.status_code, 409)
        self.assertIn("10 seconds", response.get_json()["message"])
        assignments.update_one.assert_not_called()
        ambulances.update_one.assert_not_called()
        reports.update_one.assert_not_called()

    def test_driver_cannot_complete_assignment_before_hospital_arrival(self):
        with self.client.session_transaction() as session:
            session["role"] = "driver"
            session["driverId"] = "DRV001"

        with patch.object(safer, "assignments") as assignments:
            response = self.client.patch(
                "/api/driver/status",
                json={"status": "Completed"},
            )

        self.assertEqual(response.status_code, 409)
        self.assertIn("automatically after hospital arrival", response.get_json()["message"])
        assignments.find_one.assert_not_called()
        assignments.update_one.assert_not_called()


if __name__ == "__main__":
    unittest.main()
