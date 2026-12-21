const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;
const DAVANAGERE_CENTER = [14.4644, 75.9218];
const DAVANAGERE_BOUNDS = [[14.35, 75.80], [14.58, 76.05]];
const MAX_SIMULATED_INTERSECTIONS = 5;
const $ = id => document.getElementById(id);

let map = null;
let ambulanceMarker = null;
let emergencyMarker = null;
let hospitalMarker = null;
let hospitalDirectoryLayer = null;
let dispatchRouteLayer = null;
let hospitalRouteLayer = null;
let alternativeRouteLayers = new Map();
let signalLayer = null;
let currentAssignment = null;
let activeAssignments = new Map();
let requestedAssignmentId = new URLSearchParams(window.location.search).get("assignmentId") || "";
let hospitalChoices = new Map();
let registeredHospitals = [];
let selectedHospitalId = "";
let preferredHospital = null;
let reporterSelectedDestination = false;
let destinationConfirmed = false;
let confirmingDestination = false;
let confirmedHospital = null;
let confirmedRoute = null;
let availableHospitalRoutes = [];
let selectedRouteId = "";
let routeHospitalId = "";
let routeNeedsConfirmation = false;
let journeyRunId = 0;
let animationFrame = null;
let frameResolver = null;
let resumeResolvers = [];
let currentSignals = [];
let activeSignalIndex = null;
let simulationStatus = "ready";
let simulationPaused = false;
let journeyStartPending = false;
let journeyNotificationCreatedByRun = false;
let assignmentPollingTimer = null;
let assignmentLoadInProgress = false;
const hospitalArrivalTimers = new Map();
const hospitalCompletionPending = new Set();

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    credentials: "include",
    headers: {"Content-Type": "application/json", ...(options.headers || {})},
    ...options,
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || `Request failed (${response.status})`);
  return data;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function showGlobal(message, type = "") {
  $("globalMessage").textContent = message;
  $("globalMessage").className = `global-message ${type}`;
}

function isActiveAssignment(assignment) {
  return !["completed", "cancelled"].includes(
    String(assignment.status || "").trim().toLowerCase()
  );
}

function isCompletedAssignment(assignment) {
  return String(assignment?.status || "").trim().toLowerCase() === "completed";
}

function patientPickupComplete(assignment) {
  return ["picked up", "patient picked up"].includes(
    String(assignment?.status || "").trim().toLowerCase()
  );
}

function hasNumber(value) {
  return value !== null && value !== undefined && value !== ""
    && Number.isFinite(Number(value));
}

function isInDavanagere(latitude, longitude) {
  return latitude >= DAVANAGERE_BOUNDS[0][0]
    && latitude <= DAVANAGERE_BOUNDS[1][0]
    && longitude >= DAVANAGERE_BOUNDS[0][1]
    && longitude <= DAVANAGERE_BOUNDS[1][1];
}

function formatDuration(seconds) {
  if (!hasNumber(seconds)) return "Unavailable";
  const minutes = Math.max(1, Math.round(Number(seconds) / 60));
  return minutes < 60 ? `${minutes} min` : `${Math.floor(minutes / 60)} hr ${minutes % 60} min`;
}

function initializeMap() {
  if (!window.L) throw new Error("Leaflet did not load. Check the network and reload.");
  if (map) {
    if (!hospitalDirectoryLayer) hospitalDirectoryLayer = L.layerGroup().addTo(map);
    map.invalidateSize();
    return;
  }
  map = L.map("hospitalJourneyMap", {
    maxBounds: DAVANAGERE_BOUNDS,
    maxBoundsViscosity: 1,
    minZoom: 12,
    maxZoom: 19,
  }).setView(DAVANAGERE_CENTER, 14);
  L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
    attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    minZoom: 12,
    maxZoom: 19,
  }).addTo(map);
  hospitalDirectoryLayer = L.layerGroup().addTo(map);
}

function ambulanceIcon() {
  return L.divIcon({
    className: "hospital-ambulance-icon",
    html: '<svg viewBox="0 0 24 24" role="img" aria-label="Assigned ambulance"><path fill="#d94b48" d="M3 6h11a2 2 0 0 1 2 2v1h2.2a2 2 0 0 1 1.6.8l1.8 2.4a2 2 0 0 1 .4 1.2V17h-2.1a3 3 0 0 0-5.8 0H9.9a3 3 0 0 0-5.8 0H2V8a2 2 0 0 1 1-2Zm13 5v3h5l-1.6-2.3a1 1 0 0 0-.8-.4H16Zm-7-3v2H7v2h2v2h2v-2h2v-2h-2V8H9ZM7 18.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Zm10 0a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Z"/></svg>',
    iconSize: [42, 42],
    iconAnchor: [21, 21],
  });
}

function assignmentCoordinates(assignment, prefix) {
  const latitude = Number(assignment[`${prefix}Latitude`]);
  const longitude = Number(assignment[`${prefix}Longitude`]);
  return hasNumber(assignment[`${prefix}Latitude`])
    && hasNumber(assignment[`${prefix}Longitude`])
    && isInDavanagere(latitude, longitude)
    ? [latitude, longitude]
    : null;
}

function savedDispatchRoute(assignment) {
  if (!Array.isArray(assignment.route)) return [];
  return assignment.route.flatMap(coordinate => {
    if (!Array.isArray(coordinate) || coordinate.length < 2) return [];
    const point = [Number(coordinate[1]), Number(coordinate[0])];
    return point.every(Number.isFinite) ? [point] : [];
  });
}

function clearMapLayers() {
  cancelJourney();
  for (const layer of [
    ambulanceMarker, emergencyMarker, hospitalMarker, dispatchRouteLayer,
    hospitalRouteLayer, signalLayer, ...alternativeRouteLayers.values(),
  ]) {
    if (layer && map) map.removeLayer(layer);
  }
  ambulanceMarker = null;
  emergencyMarker = null;
  hospitalMarker = null;
  dispatchRouteLayer = null;
  hospitalRouteLayer = null;
  alternativeRouteLayers = new Map();
  signalLayer = null;
  currentSignals = [];
  activeSignalIndex = null;
}

function cancelJourney() {
  journeyRunId++;
  if (animationFrame !== null) {
    cancelAnimationFrame(animationFrame);
    animationFrame = null;
  }
  const resolveFrame = frameResolver;
  frameResolver = null;
  if (resolveFrame) resolveFrame(null);
  resumeResolvers.splice(0).forEach(resolve => resolve());
  simulationPaused = false;
}

function renderAssignmentOnMap(assignment) {
  clearMapLayers();
  if (!map || !assignment) return;
  const ambulancePoint = assignmentCoordinates(assignment, "ambulance");
  const pickupPoint = assignmentCoordinates(assignment, "emergency");
  const status = String(assignment.status || "").trim().toLowerCase();
  const ambulanceDisplayPoint = ["arrived", "picked up", "patient picked up"].includes(status)
    ? pickupPoint || ambulancePoint
    : ambulancePoint;
  const bounds = [];
  if (ambulanceDisplayPoint) {
    ambulanceMarker = L.marker(ambulanceDisplayPoint, {icon: ambulanceIcon(), zIndexOffset: 900})
      .addTo(map)
      .bindPopup(
        `${["arrived", "picked up", "patient picked up"].includes(status) ? "Ambulance at emergency pickup" : "Assigned ambulance"} · ${escapeHtml(assignment.vehicleNumber || "Ambulance")}`
      );
    bounds.push(ambulanceDisplayPoint);
    if (ambulancePoint) bounds.push(ambulancePoint);
  }
  if (pickupPoint) {
    emergencyMarker = L.circleMarker(pickupPoint, {
      radius: 9, color: "#b93f3b", weight: 3, fillColor: "#ef7168", fillOpacity: .95,
    }).addTo(map).bindPopup(`Emergency pickup · ${escapeHtml(assignment.pickupLocation || "Location not provided")}`);
    if (
      !ambulanceDisplayPoint
      || pickupPoint[0] !== ambulanceDisplayPoint[0]
      || pickupPoint[1] !== ambulanceDisplayPoint[1]
    ) {
      bounds.push(pickupPoint);
    }
  }
  const route = savedDispatchRoute(assignment);
  if (route.length > 1) {
    const points = [
      ...(ambulancePoint ? [ambulancePoint] : []),
      ...route,
      ...(pickupPoint ? [pickupPoint] : []),
    ];
    dispatchRouteLayer = L.polyline(points, {
      color: "#36c9f4", weight: 4, opacity: .62, dashArray: "7 7",
    }).addTo(map);
    bounds.push(...points);
  }
  if (bounds.length > 1) map.fitBounds(L.latLngBounds(bounds), {padding: [35, 35], maxZoom: 16});
  else if (bounds.length) map.setView(bounds[0], 15);
}

function renderAssignmentDetails(assignment) {
  if (!assignment) {
    $("assignmentDetails").innerHTML = "<p>Select an active assignment. Its already-assigned ambulance will be loaded automatically.</p>";
    return;
  }
  const pickupPoint = assignmentCoordinates(assignment, "emergency");
  const pickupCoordinates = pickupPoint
    ? `${pickupPoint[0].toFixed(5)}, ${pickupPoint[1].toFixed(5)}`
    : "Not recorded";
  $("assignmentDetails").innerHTML = `
    <p><strong>Assigned ambulance:</strong> ${escapeHtml(assignment.vehicleNumber || "Not recorded")}</p>
    <p><strong>Driver:</strong> ${escapeHtml(assignment.driverName || "Not recorded")}</p>
    <p><strong>Emergency:</strong> ${escapeHtml(assignment.emergencyType || "Emergency")} · ${escapeHtml(assignment.emergencyName || "Reporter not provided")}</p>
    <p><strong>Pickup location:</strong> ${escapeHtml(assignment.pickupLocation || "Not recorded")}</p>
    <p><strong>Emergency coordinates:</strong> ${escapeHtml(pickupCoordinates)}</p>
    <p><strong>Assignment status:</strong> ${escapeHtml(assignment.status || "Unknown")}</p>`;
}

function populateAssignments(assignments) {
  const active = assignments.filter(isActiveAssignment);
  activeAssignments = new Map(active.map(assignment => [assignment.id, assignment]));
  const previousId = currentAssignment?.id || $("assignmentSelect").value;
  const previousStatus = String(currentAssignment?.status || "").trim().toLowerCase();
  const previousNotificationStatus = currentAssignment?.hospitalNotification?.status || "";
  $("assignmentSelect").innerHTML = active.length
    ? '<option value="">Select an active assignment</option>' + active.map(assignment =>
      `<option value="${escapeHtml(assignment.id)}">${escapeHtml(assignment.vehicleNumber || "Ambulance")} · ${escapeHtml(assignment.emergencyType || "Emergency")} · ${escapeHtml(assignment.pickupLocation || "Location unavailable")}</option>`
    ).join("")
    : '<option value="">No active assignments</option>';
  const previous = active.find(assignment => assignment.id === previousId);
  const arrived = active.find(assignment =>
    ["arrived", "picked up", "patient picked up"].includes(
      String(assignment.status || "").trim().toLowerCase()
    )
  );
  const requested = requestedAssignmentId
    ? active.find(assignment => assignment.id === requestedAssignmentId)
    : null;
  const previousHasReachedPickup = ["arrived", "picked up", "patient picked up"].includes(
    previousStatus
  );
  let selected = requestedAssignmentId ? requested : previous;
  if (!requestedAssignmentId && arrived && (!previous || !previousHasReachedPickup)) {
    selected = arrived;
  } else if (!requestedAssignmentId && !selected && active.length === 1) {
    selected = active[0];
  } else if (!requestedAssignmentId && !selected && active.filter(assignment => assignment.hospitalNotification).length === 1) {
    selected = active.find(assignment => assignment.hospitalNotification);
  } else if (!requestedAssignmentId && !selected && arrived) {
    selected = arrived;
  }

  if (selected) {
    $("assignmentSelect").value = selected.id;
    if (
      currentAssignment?.id !== selected.id
      || String(currentAssignment?.status || "").trim().toLowerCase()
        !== String(selected.status || "").trim().toLowerCase()
      || previousNotificationStatus !== (selected.hospitalNotification?.status || "")
    ) {
      selectAssignment(selected.id);
    } else {
      currentAssignment = selected;
      renderAssignmentDetails(selected);
    }
  } else {
    if (!active.length && currentAssignment && isCompletedAssignment(currentAssignment)) {
      $("assignmentSelect").value = "";
      renderAssignmentDetails(currentAssignment);
      return;
    }
    $("assignmentSelect").value = "";
    currentAssignment = null;
    renderAssignmentDetails(null);
    resetDestinationPanel();
    renderAssignmentOnMap(null);
    $("hospitalPreference").textContent = requestedAssignmentId
      ? "The requested assignment is not active or is unavailable. Select another assignment or return to Ambulance Management."
      : active.length
        ? "An Arrived assignment will be selected automatically. You may also select an active assignment."
        : "No active assignment is available. Assign an ambulance to an emergency first.";
  }
}

function resetDestinationPanel() {
  cancelJourney();
  preferredHospital = null;
  reporterSelectedDestination = false;
  destinationConfirmed = false;
  confirmingDestination = false;
  confirmedHospital = null;
  confirmedRoute = null;
  availableHospitalRoutes = [];
  selectedRouteId = "";
  routeHospitalId = "";
  routeNeedsConfirmation = false;
  currentSignals = [];
  activeSignalIndex = null;
  simulationStatus = "ready";
  selectedHospitalId = "";
  hospitalChoices = new Map();
  $("destinationOptions").replaceChildren();
  $("hospitalSearchResults").replaceChildren();
  $("selectedHospitalDetails").textContent = "";
  $("routeComparisonPanel").hidden = true;
  $("routeComparisonCount").textContent = "";
  $("routeComparisonMessage").textContent = "";
  $("routeComparisonOptions").replaceChildren();
  $("routeSelectionSummary").textContent = "";
  $("compareAlternateRoutesBtn").hidden = true;
  $("compareAlternateRoutesBtn").disabled = false;
  $("compareAlternateRoutesBtn").textContent = "Compare alternative routes";
  for (const layer of alternativeRouteLayers.values()) {
    if (layer && map) map.removeLayer(layer);
  }
  alternativeRouteLayers = new Map();
  $("confirmHospitalBtn").disabled = true;
  $("confirmHospitalBtn").textContent = "Confirm hospital destination";
  $("confirmRouteBtn").hidden = true;
  $("confirmRouteBtn").disabled = true;
  $("confirmRouteBtn").textContent = "Confirm selected route";
  $("replayHospitalBtn").disabled = true;
  $("routeSummary").textContent = "The saved emergency pickup location and confirmed OSRM route will appear here. This is a visual simulation, not live GPS tracking.";
  $("hospitalJourneyNotice").hidden = true;
  $("hospitalNotification").hidden = true;
  $("hospitalArrivalMessage").hidden = true;
  $("hospitalArrivalCountdown").hidden = true;
  $("simulationControls").hidden = true;
  $("trafficPanel").hidden = true;
  $("simulationStatusMessage").textContent = "Confirm a destination to prepare the route simulation.";
  $("trafficEventLog").replaceChildren();
  $("trafficSignalList").innerHTML = '<p class="empty">No route intersections are available.</p>';
  renderHospitalDirectory(filteredHospitalDirectory());
}

function selectAssignment(assignmentId) {
  currentAssignment = activeAssignments.get(assignmentId) || null;
  resetDestinationPanel();
  renderAssignmentDetails(currentAssignment);
  renderAssignmentOnMap(currentAssignment);
  if (!currentAssignment) {
    $("hospitalPreference").textContent = "Select an active assignment to load its saved hospital preference or recommendations.";
    return;
  }
  if (!patientPickupComplete(currentAssignment)) {
    const pickupPoint = assignmentCoordinates(currentAssignment, "emergency");
    $("hospitalPreference").textContent = pickupPoint
      ? `Emergency location ${pickupPoint[0].toFixed(5)}, ${pickupPoint[1].toFixed(5)} is loaded. Nearby hospital recommendations and destination confirmation will load after the driver confirms Picked Up.`
      : `The assigned ambulance is ${currentAssignment.status || "active"}. Emergency coordinates are unavailable; nearby hospitals and destination confirmation load after the driver confirms Picked Up.`;
    return;
  }
  loadAssignmentHospitals(currentAssignment);
}

function hospitalId(hospital) {
  return hospital.hospitalId || hospital.id || "";
}

function hospitalName(hospital) {
  return hospital.officialName || hospital.name || "Hospital";
}

function hospitalFacilities(hospital) {
  if (!Array.isArray(hospital.facilities)) return [];
  return hospital.facilities.flatMap(facility => {
    const name = typeof facility === "string" ? facility : facility?.name;
    return typeof name === "string" && name.trim() ? [name.trim()] : [];
  });
}

function hospitalCapacityText(hospital) {
  const capacity = hospital.capacity;
  return capacity !== null && capacity !== undefined && capacity !== ""
    ? `Capacity: ${String(capacity)}`
    : "";
}

function hospitalKey(hospital) {
  return hospitalId(hospital) || (
    hospital.osmType && hospital.osmId
      ? `${hospital.osmType}/${hospital.osmId}`
      : ""
  );
}

function hospitalRouteBlockReason(hospital) {
  if (hospital.routeUnavailableReason) return hospital.routeUnavailableReason;
  const coordinatesPresent = hasNumber(hospital.latitude)
    && hasNumber(hospital.longitude)
    && Number.isFinite(Number(hospital.latitude))
    && Number.isFinite(Number(hospital.longitude))
    && Number(hospital.latitude) >= -90
    && Number(hospital.latitude) <= 90
    && Number(hospital.longitude) >= -180
    && Number(hospital.longitude) <= 180;
  if (!coordinatesPresent) {
    return "Location not added; add valid coordinates before route calculation.";
  }
  if (!isInDavanagere(Number(hospital.latitude), Number(hospital.longitude))) {
    return "Location is outside the supported Davanagere routing area.";
  }
  if (hospital.active === false) return "Inactive in the directory.";
  return "";
}

function filteredHospitalDirectory() {
  const query = $("hospitalSearch").value.trim().toLocaleLowerCase();
  if (!query) return registeredHospitals;
  return registeredHospitals.filter(hospital =>
    [hospitalName(hospital), hospital.address || ""]
      .some(value => String(value).toLocaleLowerCase().includes(query))
  );
}

function hospitalOptionMarkup(hospital, recommendedId = "") {
  const id = hospitalKey(hospital);
  const name = hospitalName(hospital);
  const preferred = Boolean(preferredHospital && hospitalKey(preferredHospital) === id);
  const recommended = id === recommendedId;
  const distance = hasNumber(hospital.roadDistanceMeters)
    ? `${(Number(hospital.roadDistanceMeters) / 1000).toFixed(1)} km road distance`
    : "Road distance will be calculated after confirmation";
  const eta = hasNumber(hospital.estimatedTravelSeconds)
    ? `${formatDuration(hospital.estimatedTravelSeconds)} estimated travel time`
    : "ETA not available yet";
  const routeBlockReason = hospitalRouteBlockReason(hospital);
  const destinationLocked = Boolean(currentAssignment?.hospitalNotification);
  const idAttribute = escapeHtml(id);
  const facilities = hospitalFacilities(hospital);
  hospitalChoices.set(id, hospital);
  return `<label class="hospital-option${recommended ? " recommended" : ""}" data-hospital-option="${idAttribute}">
    <input type="radio" name="hospitalChoice" value="${idAttribute}" ${id === selectedHospitalId ? "checked" : ""} ${routeBlockReason || destinationLocked ? "disabled" : ""}>
    <span class="hospital-option-copy">
      <strong>${escapeHtml(name)}${preferred ? " · Reporter-selected" : ""}</strong>
      ${recommended ? '<span class="hospital-recommendation-label">RECOMMENDED HOSPITAL</span>' : ""}
      <span>${escapeHtml(hospital.address || "Address not available")}</span>
      <span>${escapeHtml(hospital.hospitalType || "Type not recorded")}</span>
      ${hospital.emergencySupport ? `<span>${escapeHtml(hospital.emergencySupport)}${hospital.matchingFacilities?.length ? `: ${escapeHtml(hospital.matchingFacilities.join(", "))}` : ""}</span>` : ""}
      <span>Facilities: ${escapeHtml(facilities.length ? facilities.join(", ") : "No facilities recorded")}</span>
      ${hospitalCapacityText(hospital) ? `<span>${escapeHtml(hospitalCapacityText(hospital))}</span>` : ""}
      <span>Location: ${escapeHtml(
        hasNumber(hospital.latitude) && hasNumber(hospital.longitude)
          ? `${Number(hospital.latitude).toFixed(5)}, ${Number(hospital.longitude).toFixed(5)}`
          : "Location not added"
      )}</span>
      ${routeBlockReason ? `<span class="route-unavailable-reason">${escapeHtml(routeBlockReason)} This hospital cannot currently be used for route calculation.</span>` : ""}
      <span class="hospital-route-metric">${escapeHtml(distance)} · ${escapeHtml(eta)}</span>
    </span>
  </label>`;
}

function renderHospitalOptions(items, container, recommendedId = "") {
  container.innerHTML = items.map(hospital => hospitalOptionMarkup(hospital, recommendedId)).join("");
  container.querySelectorAll('input[name="hospitalChoice"]').forEach(radio => {
    radio.addEventListener("change", () => selectHospital(radio.value));
  });
}

function renderHospitalDirectory(items) {
  const directory = Array.isArray(items) ? items : [];
  $("hospitalDirectoryPanel").hidden = false;
  $("hospitalDirectoryMessage").textContent = directory.length
    ? `${directory.length}${directory.length !== registeredHospitals.length ? ` of ${registeredHospitals.length}` : ""} saved hospital${directory.length === 1 ? "" : "s"}. Inactive records are visible but cannot be selected.`
    : registeredHospitals.length
      ? "No saved hospitals match this filter."
      : "The registered hospital directory is empty.";
  const query = $("hospitalSearch").value.trim();
  $("hospitalSearchMessage").textContent = query
    ? `Showing ${directory.length} of ${registeredHospitals.length} saved hospitals.`
    : `Showing all ${registeredHospitals.length} saved hospitals.`;
  if (map && hospitalDirectoryLayer) {
    hospitalDirectoryLayer.clearLayers();
  }
  $("hospitalDirectoryList").innerHTML = directory.map(hospital => {
    const id = hospitalKey(hospital);
    const active = hospital.active !== false;
    const routeBlockReason = hospitalRouteBlockReason(hospital);
    const selected = id && id === selectedHospitalId;
    const reporterLocked = reporterSelectedDestination
      && preferredHospital
      && id !== hospitalKey(preferredHospital);
    const coordinates = hasNumber(hospital.latitude) && hasNumber(hospital.longitude)
      ? `${Number(hospital.latitude).toFixed(5)}, ${Number(hospital.longitude).toFixed(5)}`
      : "Coordinates unavailable";
    const facilities = hospitalFacilities(hospital);
    const point = validHospitalCoordinates(hospital.latitude, hospital.longitude);
    if (point && map && hospitalDirectoryLayer) {
      const hospitalIcon = L.divIcon({
        className: "hospital-marker-shell",
        html: `<span class="hospital-map-icon${selected ? " selected" : ""}"><span>+</span></span>`,
        iconSize: [36, 36],
        iconAnchor: [18, 33],
        popupAnchor: [0, -30],
      });
      L.marker(point, {icon: hospitalIcon}).addTo(hospitalDirectoryLayer)
        .bindPopup(escapeHtml(hospitalName(hospital)));
    }
    return `<article class="registered-hospital-card${selected ? " selected" : ""}">
      <div class="registered-hospital-card-heading">
        <strong>${escapeHtml(hospitalName(hospital))}</strong>
        <span class="hospital-status ${active ? "active" : "inactive"}">${active ? "Active" : "Inactive"}</span>
      </div>
      <span>${escapeHtml(hospital.hospitalType || "Type not recorded")}</span>
      <span>${escapeHtml(hospital.address || "Address not available")}</span>
      <span>Facilities: ${escapeHtml(facilities.length ? facilities.join(", ") : "No facilities recorded")}</span>
      ${hospitalCapacityText(hospital) ? `<span>${escapeHtml(hospitalCapacityText(hospital))}</span>` : ""}
      <span>Contact: ${escapeHtml(hospital.contactNumber || "Not recorded")}</span>
      <span>Location: ${escapeHtml(hasNumber(hospital.latitude) && hasNumber(hospital.longitude) ? coordinates : "Location not added")}</span>
      ${routeBlockReason ? `<span class="route-unavailable-reason">${escapeHtml(routeBlockReason)} This hospital cannot currently be used for route calculation.</span>` : ""}
      <button type="button" class="outline-btn" data-select-hospital="${escapeHtml(id)}"
        ${!id || !currentAssignment || !patientPickupComplete(currentAssignment) || !active || reporterLocked || routeBlockReason || currentAssignment.hospitalNotification ? "disabled" : ""}>
        ${currentAssignment?.hospitalNotification ? "Journey started · destination locked" : !currentAssignment || !patientPickupComplete(currentAssignment) ? "Select an active assignment after pickup" : reporterLocked ? "Reporter destination locked" : routeBlockReason ? "Location unavailable" : selected ? "Selected destination" : "Select hospital"}
      </button>
    </article>`;
  }).join("");
  $("hospitalDirectoryList").querySelectorAll("[data-select-hospital]").forEach(button => {
    button.addEventListener("click", () => selectHospital(button.dataset.selectHospital));
  });
}

function validHospitalCoordinates(latitudeValue, longitudeValue) {
  if (!hasNumber(latitudeValue) || !hasNumber(longitudeValue)) return null;
  const latitude = Number(latitudeValue);
  const longitude = Number(longitudeValue);
  return latitude >= -90 && latitude <= 90 && longitude >= -180 && longitude <= 180
    ? [latitude, longitude]
    : null;
}

function selectHospital(id) {
  if (confirmingDestination) return;
  if (
    currentAssignment?.hospitalNotification
    && id !== hospitalKey(confirmedHospital)
  ) {
    $("journeyMessage").textContent =
      "The hospital journey has started; its confirmed destination cannot be changed.";
    return;
  }
  const hospital = hospitalChoices.get(id);
  if (!hospital || !currentAssignment) return;
  if (
    reporterSelectedDestination
    && preferredHospital
    && hospitalKey(preferredHospital) !== id
  ) {
    $("destinationOptions").querySelectorAll('input[name="hospitalChoice"]').forEach(radio => {
      radio.checked = radio.value === selectedHospitalId;
    });
    $("hospitalSearchResults").querySelectorAll('input[name="hospitalChoice"]').forEach(radio => {
      radio.checked = radio.value === selectedHospitalId;
    });
    $("hospitalSearchMessage").textContent =
      "The reporter-selected hospital remains the required destination.";
    return;
  }
  if (selectedHospitalId && selectedHospitalId !== id) {
    destinationConfirmed = false;
    availableHospitalRoutes = [];
    selectedRouteId = "";
    routeHospitalId = "";
    routeNeedsConfirmation = true;
    $("routeComparisonPanel").hidden = true;
    $("routeComparisonOptions").replaceChildren();
    $("routeComparisonMessage").textContent = "";
    $("routeSelectionSummary").textContent = "";
    for (const layer of alternativeRouteLayers.values()) {
      if (layer && map) map.removeLayer(layer);
    }
    alternativeRouteLayers = new Map();
    if (confirmedHospital && hospitalKey(confirmedHospital) !== id) {
      resetSimulation();
      confirmedHospital = null;
      confirmedRoute = null;
      if (hospitalRouteLayer && map) map.removeLayer(hospitalRouteLayer);
      hospitalRouteLayer = null;
      if (hospitalMarker && map) map.removeLayer(hospitalMarker);
      hospitalMarker = null;
      $("trafficPanel").hidden = true;
      $("hospitalNotification").hidden = true;
      $("simulationControls").hidden = true;
      $("hospitalArrivalMessage").hidden = true;
      $("hospitalJourneyNotice").hidden = true;
      $("routeSummary").textContent =
        "Choose and confirm a destination to display its OSRM road route.";
    }
  }
  selectedHospitalId = id;
  const metrics = hasNumber(hospital.roadDistanceMeters)
    ? `Road distance ${(Number(hospital.roadDistanceMeters) / 1000).toFixed(1)} km · ETA ${formatDuration(hospital.estimatedTravelSeconds)}`
    : "Compare OSRM alternatives to review road distance and ETA.";
  const facilities = hospitalFacilities(hospital);
  const details = [
    hospitalName(hospital),
    hospital.address || "Address unavailable",
    `Facilities: ${facilities.length ? facilities.join(", ") : "No facilities recorded"}`,
    hospitalCapacityText(hospital),
    metrics,
  ].filter(Boolean);
  $("selectedHospitalDetails").textContent = details.join(" · ");
  $("destinationOptions").querySelectorAll(".hospital-option").forEach(option => {
    option.classList.toggle("selected", option.querySelector("input").value === id);
  });
  $("hospitalSearchResults").querySelectorAll(".hospital-option").forEach(option => {
    option.classList.toggle("selected", option.querySelector("input").value === id);
  });
  $("confirmHospitalBtn").textContent = "Confirm hospital destination";
  $("confirmHospitalBtn").disabled = !patientPickupComplete(currentAssignment)
    || (destinationConfirmed && hospitalKey(confirmedHospital) === id);
  $("confirmRouteBtn").hidden = true;
  $("confirmRouteBtn").disabled = true;
  renderHospitalDirectory(filteredHospitalDirectory());
}

function routeId(route) {
  return route.routeId || "";
}

function routeColor(index) {
  if (typeof index === "object" && index.isFastestTime) return "#34d399";
  return ["#36c9f4", "#4385ff", "#9b85ff", "#f0a64a", "#44d6ac"][
    (index - 1) % 5
  ];
}

function updateRouteSelection(id) {
  const route = availableHospitalRoutes.find(item => routeId(item) === id);
  if (!route) return;
  if (
    currentAssignment?.hospitalNotification
    && routeId(confirmedRoute) !== id
  ) return;
  selectedRouteId = id;
  const confirmedRouteId = confirmedRoute && (
    routeId(confirmedRoute)
    || (confirmedRoute.geometry && hospitalKey(confirmedHospital)
      ? confirmedRoute.routeId
      : "")
  );
  const isCurrentConfirmedRoute = Boolean(
    confirmedHospital
    && hospitalKey(confirmedHospital) === selectedHospitalId
    && confirmedRouteId === id
  );
  routeNeedsConfirmation = !isCurrentConfirmedRoute;
  $("routeComparisonOptions").querySelectorAll(".route-option").forEach(option => {
    const radio = option.querySelector("input");
    option.classList.toggle("selected", radio.value === id);
    radio.checked = radio.value === id;
  });
  $("routeSelectionSummary").textContent =
    `Selected Route ${route.routeNumber}: ${(Number(route.distanceMeters) / 1000).toFixed(1)} km · ${formatDuration(route.durationSeconds)}${isCurrentConfirmedRoute ? " · Already confirmed" : " · Admin confirmation required"}.`;
  const selectedHospital = hospitalChoices.get(selectedHospitalId)
    || confirmedHospital
    || {};
  const hospitalDetails = [
    hospitalName(selectedHospital),
    selectedHospital.address || "Address unavailable",
    `Facilities: ${hospitalFacilities(selectedHospital).join(", ") || "No facilities recorded"}`,
    hospitalCapacityText(selectedHospital),
    `Route ${route.routeNumber}`,
    `${(Number(route.distanceMeters) / 1000).toFixed(1)} km`,
    `ETA ${formatDuration(route.durationSeconds)}`,
  ].filter(Boolean);
  $("selectedHospitalDetails").textContent = hospitalDetails.join(" · ");
  $("confirmRouteBtn").hidden = false;
  $("confirmRouteBtn").textContent = isCurrentConfirmedRoute
    ? "Selected route already confirmed"
    : "Confirm selected route";
  $("confirmRouteBtn").disabled = !destinationConfirmed || !routeNeedsConfirmation;
  alternativeRouteLayers.forEach((layer, routeKey) => {
    const selected = routeKey === id;
    layer.setStyle({
      weight: selected ? 8 : 4,
      opacity: selected ? 1 : .62,
    });
    if (selected) layer.bringToFront();
  });
}

function syncRouteSelectionAvailability() {
  const locked = Boolean(currentAssignment?.hospitalNotification);
  $("routeComparisonOptions")
    .querySelectorAll('input[name="hospitalRouteChoice"]')
    .forEach(radio => {
      radio.disabled = locked;
    });
  if (locked) {
    $("confirmRouteBtn").hidden = true;
    $("confirmRouteBtn").disabled = true;
  }
}

function renderRouteAlternatives(routes, options = {}) {
  availableHospitalRoutes = Array.isArray(routes) ? routes : [];
  routeHospitalId = selectedHospitalId;
  selectedRouteId = options.selectedRouteId || "";
  $("routeComparisonPanel").hidden = false;
  $("compareAlternateRoutesBtn").hidden = false;
  $("routeComparisonCount").textContent =
    `${availableHospitalRoutes.length} route${availableHospitalRoutes.length === 1 ? "" : "s"}`;
  $("routeComparisonMessage").textContent = options.message || "";
  if (options.message) $("routeComparisonMessage").classList.add("route-info");
  else $("routeComparisonMessage").classList.remove("route-info");

  $("routeComparisonOptions").innerHTML = availableHospitalRoutes.map(route => {
    const badges = [];
    if (route.isShortestDistance) {
      badges.push('<span class="route-option-badge shortest">Shortest distance</span>');
    }
    if (route.isFastestTime) {
      badges.push('<span class="route-option-badge priority-route">PRIORITY ROUTE – SHORTEST ESTIMATED TIME</span>');
    }
    if (route.isSavedRoute) {
      badges.push('<span class="route-option-badge">Previously confirmed</span>');
    }
    return `<label class="route-option${route.isFastestTime ? " priority-route-option" : ""}${routeId(route) === selectedRouteId ? " selected" : ""}">
      <input type="radio" name="hospitalRouteChoice" value="${escapeHtml(routeId(route))}" ${routeId(route) === selectedRouteId ? "checked" : ""} ${currentAssignment?.hospitalNotification ? "disabled" : ""}>
      <span class="route-option-copy">
        <strong>Route ${escapeHtml(route.routeNumber || "—")}</strong>
        <span>${(Number(route.distanceMeters) / 1000).toFixed(1)} km road distance · ${escapeHtml(formatDuration(route.durationSeconds))} estimated travel time</span>
        <span>${escapeHtml(route.description || "Road route returned by OSRM.")}</span>
        ${badges.length ? `<span class="route-option-badges">${badges.join("")}</span>` : ""}
      </span>
      <span class="route-option-color" style="background:${routeColor(route.isFastestTime ? route : Number(route.routeNumber) || 1)}"></span>
    </label>`;
  }).join("");

  for (const layer of alternativeRouteLayers.values()) {
    if (layer && map) map.removeLayer(layer);
  }
  alternativeRouteLayers = new Map();
  if (hospitalRouteLayer && map) {
    map.removeLayer(hospitalRouteLayer);
    hospitalRouteLayer = null;
  }
  const allPoints = [];
  availableHospitalRoutes.forEach(route => {
    const points = routeGeometryPoints(
      currentAssignment,
      hospitalChoices.get(selectedHospitalId) || confirmedHospital,
      route
    );
    if (!points) return;
    const color = routeColor(route.isFastestTime ? route : Number(route.routeNumber) || 1);
    const layer = L.polyline(points, {
      color,
      weight: routeId(route) === selectedRouteId ? 8 : 4,
      opacity: routeId(route) === selectedRouteId ? 1 : .62,
    }).addTo(map);
    layer.bindPopup(
      `Route ${escapeHtml(route.routeNumber || "—")} · ${(Number(route.distanceMeters) / 1000).toFixed(1)} km · ${escapeHtml(formatDuration(route.durationSeconds))}`
    );
    if (!currentAssignment?.hospitalNotification) {
      layer.on("click", () => updateRouteSelection(routeId(route)));
    }
    alternativeRouteLayers.set(routeId(route), layer);
    allPoints.push(...points);
  });
  if (allPoints.length > 1) {
    map.fitBounds(L.latLngBounds(allPoints), {padding: [35, 35], maxZoom: 16});
  }

  $("routeComparisonOptions").querySelectorAll('input[name="hospitalRouteChoice"]').forEach(radio => {
    radio.addEventListener("change", () => updateRouteSelection(radio.value));
  });
  if (selectedRouteId) updateRouteSelection(selectedRouteId);
  else {
    routeNeedsConfirmation = true;
    $("routeSelectionSummary").textContent =
      "Select a route to inspect and highlight it on the map.";
    $("confirmRouteBtn").hidden = false;
    $("confirmRouteBtn").textContent = "Select a route to confirm";
    $("confirmRouteBtn").disabled = true;
  }
  syncRouteSelectionAvailability();
}

async function loadHospitalRoutes() {
  if (!currentAssignment || !selectedHospitalId) return false;
  if (!destinationConfirmed) {
    $("routeComparisonPanel").hidden = false;
    $("routeComparisonMessage").textContent =
      "Confirm the hospital destination before comparing routes.";
    $("confirmRouteBtn").hidden = true;
    return false;
  }
  if (!patientPickupComplete(currentAssignment)) {
    $("routeComparisonPanel").hidden = false;
    $("compareAlternateRoutesBtn").hidden = false;
    $("compareAlternateRoutesBtn").disabled = true;
    $("compareAlternateRoutesBtn").textContent = "Available after patient pickup";
    $("routeComparisonMessage").textContent =
      "Compare OSRM alternatives after the driver marks the patient as picked up.";
    $("confirmRouteBtn").disabled = true;
    $("confirmRouteBtn").textContent = "Available after patient pickup";
    $("journeyMessage").textContent =
      "The hospital destination can be reviewed now; route comparison and confirmation open after patient pickup.";
    return false;
  }
  $("compareAlternateRoutesBtn").hidden = false;
  $("compareAlternateRoutesBtn").disabled = false;
  $("compareAlternateRoutesBtn").textContent = "Compare alternative routes";
  $("confirmRouteBtn").hidden = false;
  $("confirmRouteBtn").disabled = true;
  $("confirmRouteBtn").textContent = "Loading OSRM routes…";
  $("routeComparisonPanel").hidden = false;
  $("routeComparisonMessage").textContent =
    "Requesting alternative road routes from OSRM…";
  try {
    const assignmentId = currentAssignment.id;
    const result = await api(
      `/api/assignments/${encodeURIComponent(assignmentId)}/hospital-routes?hospitalId=${encodeURIComponent(selectedHospitalId)}`
    );
    if (currentAssignment?.id !== assignmentId) return false;
    if (hospitalKey(result.hospital) !== selectedHospitalId) {
      throw new Error("The returned route destination does not match the selected hospital.");
    }
    hospitalChoices.set(selectedHospitalId, result.hospital);
    const routes = Array.isArray(result.routes) ? result.routes : [];
    const sameSavedDestination = confirmedHospital
      && hospitalKey(confirmedHospital) === selectedHospitalId;
    const selectedId = sameSavedDestination
      ? result.savedRouteId || ""
      : "";
    renderRouteAlternatives(routes, {
      selectedRouteId: selectedId,
      message: result.message
        || (routes.length < 3
          ? `OSRM returned ${routes.length} distinct route${routes.length === 1 ? "" : "s"}; it did not provide three alternatives for this trip.`
          : `OSRM returned ${routes.length} distinct road routes.`),
    });
    if (!routes.length) {
      $("routeComparisonMessage").textContent =
        "OSRM returned no valid route geometry. Choose another destination or retry.";
      $("confirmRouteBtn").textContent = "No route available";
      $("confirmRouteBtn").disabled = true;
      return false;
    }
    return true;
  } catch (error) {
    $("routeComparisonMessage").textContent =
      `Could not load OSRM routes: ${error.message}`;
    $("confirmRouteBtn").hidden = true;
    $("compareAlternateRoutesBtn").textContent = "Retry route comparison";
    $("compareAlternateRoutesBtn").disabled = false;
    return false;
  }
}

async function loadAssignmentHospitals(assignment) {
  $("hospitalPreference").textContent = "Loading the hospital directory and saved destination…";
  try {
    const result = await api(`/api/assignments/${encodeURIComponent(assignment.id)}/hospitals`);
    if (currentAssignment?.id !== assignment.id) return;
    const locationWarning = result.emergencyLocationError
      ? ` Pickup location issue: ${result.emergencyLocationError}`
      : "";
    registeredHospitals = Array.isArray(result.hospitalDirectory)
      ? result.hospitalDirectory
      : [];
    for (const hospital of registeredHospitals) {
      hospitalChoices.set(hospitalKey(hospital), hospital);
    }
    renderHospitalDirectory(filteredHospitalDirectory());

    if (result.confirmedHospital || result.destinationHospital) {
      confirmedHospital = result.confirmedHospital || result.destinationHospital;
      confirmedRoute = result.hospitalRoute || null;
      destinationConfirmed = true;
      preferredHospital = null;
      reporterSelectedDestination = false;
      hospitalChoices = new Map(
        registeredHospitals.map(hospital => [hospitalKey(hospital), hospital])
      );
      hospitalChoices.set(hospitalKey(confirmedHospital), confirmedHospital);
      selectedHospitalId = hospitalKey(confirmedHospital);
      renderHospitalOptions([confirmedHospital], $("destinationOptions"));
      renderHospitalDirectory(filteredHospitalDirectory());
      selectHospital(selectedHospitalId);
      $("hospitalPreference").textContent = currentAssignment.hospitalNotification
        ? `The hospital journey to ${hospitalName(confirmedHospital)} has already started. Its destination is locked; the saved route and traffic simulation remain available.${locationWarning}`
        : `Confirmed destination: ${hospitalName(confirmedHospital)}. Select and confirm an OSRM road route before starting the journey.${locationWarning}`;
      if (confirmedRoute) displayConfirmedRoute(confirmedHospital, confirmedRoute);
      else await loadHospitalRoutes();
      return;
    }

    if (result.preferredHospital) {
      preferredHospital = result.preferredHospital;
      reporterSelectedDestination = true;
      destinationConfirmed = false;
      hospitalChoices.set(hospitalKey(preferredHospital), preferredHospital);
      renderHospitalOptions([preferredHospital], $("destinationOptions"));
      renderHospitalDirectory(filteredHospitalDirectory());
      if (!preferredHospital.routeError) {
        selectHospital(hospitalKey(preferredHospital));
        $("hospitalPreference").textContent = `The reporter selected this hospital. It is preserved as the destination; review it and explicitly confirm before starting the journey.${locationWarning}`;
      } else {
        $("hospitalPreference").textContent = `The reporter's selected destination is preserved, but OSRM could not route to it: ${preferredHospital.routeError}.${locationWarning}`;
      }
      return;
    }

    preferredHospital = null;
    reporterSelectedDestination = false;
    destinationConfirmed = false;
    const candidates = Array.isArray(result.candidates) ? result.candidates : [];
    for (const hospital of registeredHospitals) {
      hospitalChoices.set(hospitalKey(hospital), hospital);
    }
    renderHospitalOptions(candidates, $("destinationOptions"), result.recommendedHospitalId || "");
    renderHospitalDirectory(filteredHospitalDirectory());
    const directoryMessage = candidates.length
      ? "No hospital was selected in the emergency report. Choose a hospital manually; recommendations prioritize recorded emergency-support facilities, then OSRM travel time."
      : result.message || "No suitable active directory hospitals were found. Add or activate a verified hospital below.";
    $("hospitalPreference").textContent = directoryMessage
      + (locationWarning && !directoryMessage.includes(result.emergencyLocationError)
        ? locationWarning
        : "");
  } catch (error) {
    if (currentAssignment?.id !== assignment.id) return;
    $("hospitalPreference").textContent = `Could not load hospital choices: ${error.message}. Check the saved directory or routing service, then retry.`;
  }
}

async function searchHospitals() {
  renderHospitalDirectory(filteredHospitalDirectory());
  $("hospitalSearchResults").replaceChildren();
}

function routeGeometryPoints(assignment, hospital, route) {
  const start = assignmentCoordinates(assignment, "emergency");
  const destination = [Number(hospital.latitude), Number(hospital.longitude)];
  if (!start || !destination.every(Number.isFinite)
      || !isInDavanagere(destination[0], destination[1])
      || !route || !Array.isArray(route.geometry) || !route.geometry.length) return null;
  const geometry = route.geometry.flatMap(coordinate => {
    if (!Array.isArray(coordinate) || coordinate.length < 2) return [];
    const point = [Number(coordinate[1]), Number(coordinate[0])];
    return point.every(Number.isFinite) ? [point] : [];
  });
  if (geometry.length < 2) return null;
  const points = [start, ...geometry, destination];
  const filtered = points.filter((point, index) => index === 0
    || L.latLng(points[index - 1]).distanceTo(L.latLng(point)) > .5);
  return filtered.length > 1 ? filtered : null;
}

function showNotice(message, className = "simulation-moving") {
  $("hospitalJourneyNotice").textContent = message;
  $("hospitalJourneyNotice").className = `map-simulation-notice ${className}`;
  $("hospitalJourneyNotice").hidden = false;
}

function addEvent(message) {
  const item = document.createElement("li");
  const time = new Date().toLocaleTimeString([], {
    hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
  });
  item.textContent = `${time} — ${message}`;
  $("trafficEventLog").appendChild(item);
  $("trafficEventLog").scrollTop = $("trafficEventLog").scrollHeight;
}

function routeMetrics(points) {
  const cumulative = [0];
  for (let index = 1; index < points.length; index++) {
    cumulative.push(
      cumulative[index - 1]
      + L.latLng(points[index - 1]).distanceTo(L.latLng(points[index]))
    );
  }
  return {points, cumulative, totalDistance: cumulative[cumulative.length - 1] || 0};
}

function pointAtDistance(metrics, distance) {
  const target = Math.max(0, Math.min(metrics.totalDistance, distance));
  let index = 1;
  while (index < metrics.cumulative.length - 1
      && metrics.cumulative[index] < target) index++;
  const segmentStart = metrics.cumulative[index - 1];
  const segmentLength = metrics.cumulative[index] - segmentStart;
  const fraction = segmentLength
    ? Math.max(0, Math.min(1, (target - segmentStart) / segmentLength))
    : 0;
  const start = metrics.points[index - 1];
  const end = metrics.points[index];
  return [
    start[0] + (end[0] - start[0]) * fraction,
    start[1] + (end[1] - start[1]) * fraction,
  ];
}

function nearestRoutePosition(location, metrics) {
  let nearestDistance = Infinity;
  let routeDistanceMeters = 0;
  metrics.points.forEach((point, index) => {
    const distance = L.latLng(point).distanceTo(L.latLng(location));
    if (distance < nearestDistance) {
      nearestDistance = distance;
      routeDistanceMeters = metrics.cumulative[index];
    }
  });
  return {nearestDistance, routeDistanceMeters};
}

function conflictingDirection(direction) {
  const normalized = direction.toLowerCase();
  if (
    (normalized.includes("northeast") || normalized.includes("southwest"))
    && !normalized.includes("northwest")
  ) {
    return "Northwestbound / Southeastbound";
  }
  if (normalized.includes("northwest") || normalized.includes("southeast")) {
    return "Northeastbound / Southwestbound";
  }
  if (normalized.includes("east") || normalized.includes("west")) {
    return "Northbound / Southbound";
  }
  if (normalized.includes("north") || normalized.includes("south")) {
    return "Eastbound / Westbound";
  }
  return "Cross traffic";
}

function routeSignals(intersections, metrics) {
  const candidates = [];
  for (const intersection of Array.isArray(intersections) ? intersections : []) {
    const location = [Number(intersection.latitude), Number(intersection.longitude)];
    if (!location.every(Number.isFinite)
        || !isInDavanagere(location[0], location[1])) continue;
    const position = nearestRoutePosition(location, metrics);
    if (position.nearestDistance > 45
        || position.routeDistanceMeters < 35
        || position.routeDistanceMeters > metrics.totalDistance - 35) continue;
    if (candidates.some(signal =>
      Math.abs(signal.routeDistanceMeters - position.routeDistanceMeters) < 180
      || L.latLng(signal.location).distanceTo(L.latLng(location)) < 25
    )) continue;
    const direction = String(intersection.direction || "Route direction");
    candidates.push({
      routeDistanceMeters: position.routeDistanceMeters,
      location,
      direction,
      conflictingDirection: conflictingDirection(direction),
    });
  }

  candidates.sort((left, right) =>
    left.routeDistanceMeters - right.routeDistanceMeters
  );
  let selected = candidates;
  if (candidates.length > MAX_SIMULATED_INTERSECTIONS) {
    selected = Array.from({length: MAX_SIMULATED_INTERSECTIONS}, (_, index) => {
      const sourceIndex = Math.round(
        index * (candidates.length - 1) / (MAX_SIMULATED_INTERSECTIONS - 1)
      );
      return candidates[sourceIndex];
    });
  }
  return selected.map((signal, index) => ({
    ...signal,
    index: index + 1,
    approachDistanceMeters: Math.max(0, signal.routeDistanceMeters - 45),
    passDistanceMeters: Math.min(
      metrics.totalDistance,
      signal.routeDistanceMeters + 45
    ),
    ambulanceState: "red",
    crossTrafficState: "green",
    phase: "Normal traffic",
    status: "Waiting for ambulance.",
    marker: null,
  }));
}

function signalLightMarkup(color, active) {
  return `<span class="traffic-light ${color}${active ? " active" : ""}" data-light="${color}"></span>`;
}

function miniSignalMarkup(state, label) {
  return `<span class="mini-traffic-light" aria-label="${escapeHtml(label)} ${state}">
    ${signalLightMarkup("red", state === "red")}
    ${signalLightMarkup("yellow", state === "yellow")}
    ${signalLightMarkup("green", state === "green")}
  </span>`;
}

function signalIcon(signal) {
  return L.divIcon({
    className: `hospital-signal-map-icon${activeSignalIndex === signal.index ? " active-intersection" : ""}`,
    html: `${miniSignalMarkup(signal.ambulanceState, "Ambulance direction")}${miniSignalMarkup(signal.crossTrafficState, "Conflicting traffic")}`,
    iconSize: [43, 29],
    iconAnchor: [21, 14],
  });
}

function setTrafficLights(container, state) {
  container.querySelectorAll(".traffic-light").forEach(light => {
    light.classList.toggle("active", light.dataset.light === state);
  });
}

function updateSignal(signal) {
  signal.marker?.setIcon(signalIcon(signal));
  const card = $("trafficSignalList").querySelector(
    `[data-signal-index="${signal.index}"]`
  );
  if (!card) return;
  const ambulanceDirection = card.querySelector(
    '[data-signal-direction="ambulance"]'
  );
  const conflicting = card.querySelector(
    '[data-signal-direction="conflicting"]'
  );
  setTrafficLights(ambulanceDirection, signal.ambulanceState);
  setTrafficLights(conflicting, signal.crossTrafficState);
  ambulanceDirection.querySelector("[data-direction-state]").textContent =
    signal.ambulanceState.toUpperCase();
  conflicting.querySelector("[data-direction-state]").textContent =
    signal.crossTrafficState.toUpperCase();
  ambulanceDirection.classList.toggle(
    "priority-direction",
    signal.ambulanceState === "green"
  );
  card.querySelector("[data-intersection-phase]").textContent = signal.phase;
  card.querySelector("[data-intersection-status]").textContent = signal.status;
  card.classList.toggle(
    "active-intersection",
    activeSignalIndex === signal.index
  );
}

function setSignalState(signal, ambulanceState, crossTrafficState, phase, status) {
  signal.ambulanceState = ambulanceState;
  signal.crossTrafficState = crossTrafficState;
  signal.phase = phase;
  signal.status = status;
  updateSignal(signal);
}

function setActiveSignal(signal) {
  const previous = currentSignals.find(
    item => item.index === activeSignalIndex
  );
  activeSignalIndex = signal ? signal.index : null;
  if (previous) updateSignal(previous);
  if (signal) {
    updateSignal(signal);
    map?.panTo(signal.location, {animate: true, duration: .35});
  }
}

function renderSignals(intersections, metrics) {
  if (signalLayer && map) map.removeLayer(signalLayer);
  signalLayer = L.layerGroup().addTo(map);
  const signals = routeSignals(intersections, metrics);
  if (!signals.length) {
    $("trafficSignalList").innerHTML = '<p class="empty">OSRM did not provide supported, route-relevant junctions for this route. The ambulance route can still be demonstrated, but no intersections or signal states will be invented.</p>';
    return signals;
  }
  $("trafficSignalList").innerHTML = signals.map(signal => `
    <article class="traffic-signal-item" data-signal-index="${signal.index}">
      <header class="traffic-signal-heading">
        <strong>Intersection ${signal.index}</strong>
        <span class="intersection-phase" data-intersection-phase>${escapeHtml(signal.phase)}</span>
      </header>
      <div class="traffic-direction-grid">
        <div class="traffic-direction" data-signal-direction="ambulance">
          <div class="traffic-light-stack" role="img" aria-label="Ambulance direction traffic signal">
            ${signalLightMarkup("red", true)}
            ${signalLightMarkup("yellow", false)}
            ${signalLightMarkup("green", false)}
          </div>
          <div class="traffic-direction-label">
            <strong>Ambulance · ${escapeHtml(signal.direction)}</strong>
            <span data-direction-state>RED</span>
          </div>
        </div>
        <div class="traffic-direction" data-signal-direction="conflicting">
          <div class="traffic-light-stack" role="img" aria-label="Conflicting traffic signal">
            ${signalLightMarkup("red", false)}
            ${signalLightMarkup("yellow", false)}
            ${signalLightMarkup("green", true)}
          </div>
          <div class="traffic-direction-label">
            <strong>Conflicting · ${escapeHtml(signal.conflictingDirection)}</strong>
            <span data-direction-state>GREEN</span>
          </div>
        </div>
      </div>
      <p class="traffic-signal-caption"><strong>Ambulance direction:</strong> ${escapeHtml(signal.direction)} · <strong>Conflicting direction:</strong> ${escapeHtml(signal.conflictingDirection)}</p>
      <p class="simulation-approach-status" data-intersection-status>${escapeHtml(signal.status)}</p>
    </article>`).join("");
  signals.forEach(signal => {
    signal.marker = L.marker(signal.location, {
      icon: signalIcon(signal),
      zIndexOffset: 800,
    }).addTo(signalLayer)
      .bindPopup(`Simulated route intersection ${signal.index} · ${escapeHtml(signal.direction)}`);
  });
  return signals;
}

function readSimulationTimings() {
  const fields = [
    ["approach", "timingApproach"],
    ["yellow", "timingYellow"],
    ["clearance", "timingClearance"],
    ["priority", "timingPriority"],
    ["restoreYellow", "timingRestore"],
  ];
  const timings = {};
  for (const [name, id] of fields) {
    const seconds = Number($(id).value);
    if (!Number.isFinite(seconds) || seconds < .25 || seconds > 30) {
      throw new Error("Each demonstration timing must be between 0.25 and 30 seconds.");
    }
    timings[name] = seconds * 1000;
  }
  return timings;
}

function updateSimulationControls() {
  const ready = Boolean(
    currentAssignment
    && confirmedHospital
    && confirmedRoute
    && Array.isArray(confirmedRoute.geometry)
    && confirmedRoute.geometry.length
  );
  const notificationStatus = currentAssignment?.hospitalNotification?.status || "";
  const journeyAlreadyStarted = ["En Route", "Arrived"].includes(notificationStatus);
  const arrivalTimerActive = Boolean(
    currentAssignment && hospitalArrivalTimers.has(currentAssignment.id)
  );
  const completionPending = Boolean(
    currentAssignment && hospitalCompletionPending.has(currentAssignment.id)
  );
  const arrivalSaveRetry = simulationStatus === "arrival-save-failed"
    && notificationStatus === "En Route";
  $("simulationControls").hidden = !ready;
  $("startSimulationBtn").disabled = !ready
    || isCompletedAssignment(currentAssignment)
    || simulationStatus === "running"
    || simulationStatus === "paused"
    || (notificationStatus === "En Route" && !arrivalSaveRetry)
    || (notificationStatus === "Arrived" && (arrivalTimerActive || completionPending));
  $("startSimulationBtn").textContent = notificationStatus === "En Route"
    ? arrivalSaveRetry
      ? "Retry Arrival Save"
      : "Simulation Already Started"
    : notificationStatus === "Arrived"
      ? arrivalTimerActive || completionPending
        ? "Arrived at Hospital · 10-Second Hold"
        : "Retry Assignment Completion"
      : isCompletedAssignment(currentAssignment)
        ? "Hospital Journey Completed"
        : simulationStatus === "running"
          ? "Simulation in Progress…"
          : "Start Hospital Journey Simulation";
  $("pauseSimulationBtn").disabled = simulationStatus !== "running";
  $("resumeSimulationBtn").disabled = simulationStatus !== "paused";
  $("replayHospitalBtn").hidden = true;
  $("replayHospitalBtn").disabled = !ready
    || journeyAlreadyStarted
    || isCompletedAssignment(currentAssignment)
    || simulationStatus === "running"
    || simulationStatus === "paused";
  $("resetSimulationBtn").disabled = !ready
    || journeyAlreadyStarted
    || simulationStatus === "ready";
  const timingDisabled = simulationStatus === "running"
    || simulationStatus === "paused"
    || journeyAlreadyStarted;
  document.querySelectorAll(".simulation-timing input").forEach(input => {
    input.disabled = timingDisabled;
  });
}

function formatHospitalArrivalTime(value) {
  const arrival = new Date(value);
  if (!value || Number.isNaN(arrival.getTime())) return "Unavailable from OSRM";
  return arrival.toLocaleTimeString([], {
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  });
}

function updateHospitalNotification() {
  const notification = currentAssignment?.hospitalNotification;
  const destinationId = hospitalKey(confirmedHospital);
  const assignmentDestinationId = String(
    currentAssignment?.destinationHospitalId || destinationId
  );
  if (
    !confirmedHospital
    || !confirmedRoute
    || !notification
    || notification.hospitalId !== destinationId
    || notification.hospitalId !== assignmentDestinationId
  ) {
    $("hospitalNotification").hidden = true;
    return;
  }
  $("hospitalNotification").hidden = false;
  $("hospitalNotificationName").textContent =
    notification.hospitalName || hospitalName(confirmedHospital);
  $("hospitalNotificationAmbulance").textContent =
    notification.ambulanceRegistration || "Registration unavailable";
  $("hospitalNotificationEmergency").textContent =
    notification.emergencyType || "Emergency";
  $("hospitalNotificationEta").textContent =
    formatHospitalArrivalTime(notification.estimatedArrivalAt);
  $("hospitalNotificationStatus").textContent = notification.status === "Arrived"
    ? "Arrived at Hospital"
    : notification.status || "En Route";
  const arrived = notification.status === "Arrived";
  $("hospitalArrivalMessage").hidden = !arrived;
  $("hospitalArrivalCountdown").hidden = !arrived;
  if (arrived) $("hospitalArrivalMessage").textContent = "ARRIVED AT HOSPITAL";
}

function showArrivalSignalSummary() {
  activeSignalIndex = null;
  currentSignals.forEach(signal => {
    setSignalState(
      signal,
      "red",
      "green",
      "Normal traffic restored",
      "NORMAL TRAFFIC RESTORED · HOSPITAL ARRIVAL DISPLAY ACTIVE."
    );
  });
}

function startHospitalArrivalHold(assignmentId = currentAssignment?.id) {
  const assignment = currentAssignment?.id === assignmentId
    ? currentAssignment
    : activeAssignments.get(assignmentId);
  const notification = assignment?.hospitalNotification;
  if (!assignment || notification?.status !== "Arrived") return;
  const arrivalTimestamp = Date.parse(notification.arrivedAt || "");
  if (!Number.isFinite(arrivalTimestamp)) {
    if (currentAssignment?.id === assignmentId) {
      setSimulationStatusMessage(
        "Hospital arrival was saved without a valid timestamp. The assignment was not completed."
      );
      showGlobal("A valid saved hospital arrival time is required before completion.", "error");
    }
    return;
  }

  const displayedHoldEndsAt = arrivalTimestamp + 10000;
  const completionAt = displayedHoldEndsAt + 250;
  if (!hospitalArrivalTimers.has(assignmentId)) {
    const timer = window.setInterval(() => {
      const remainingMs = displayedHoldEndsAt - Date.now();
      if (currentAssignment?.id === assignmentId) {
        $("trafficPanel").hidden = false;
        $("hospitalArrivalMessage").hidden = false;
        $("hospitalArrivalCountdown").hidden = false;
        $("hospitalArrivalCountdown").textContent = remainingMs > 0
          ? `Assignment completion in ${Math.ceil(remainingMs / 1000)} seconds.`
          : "10-second arrival display complete. Completing assignment…";
        setSimulationStatusMessage(
          remainingMs > 0
            ? `Arrived at Hospital. Keep the final traffic-signal coordination visible for ${Math.ceil(remainingMs / 1000)} more seconds.`
            : "The 10-second arrival display is complete. Saving assignment completion."
        );
      }
      if (Date.now() < completionAt) return;
      window.clearInterval(timer);
      hospitalArrivalTimers.delete(assignmentId);
      void completeHospitalAssignmentAfterArrival(assignmentId);
    }, 250);
    hospitalArrivalTimers.set(assignmentId, {timer, completionAt});
  }

  if (currentAssignment?.id === assignmentId) {
    simulationStatus = "arrived";
    if (confirmedHospital) {
      const destination = [
        Number(confirmedHospital.latitude),
        Number(confirmedHospital.longitude),
      ];
      ambulanceMarker?.setLatLng(destination);
    }
    $("trafficPanel").hidden = false;
    showArrivalSignalSummary();
    $("hospitalArrivalMessage").hidden = false;
    $("hospitalArrivalCountdown").hidden = false;
    updateHospitalNotification();
    updateSimulationControls();
  }
}

async function completeHospitalAssignmentAfterArrival(assignmentId) {
  if (hospitalCompletionPending.has(assignmentId)) return;
  hospitalCompletionPending.add(assignmentId);
  if (currentAssignment?.id === assignmentId) updateSimulationControls();
  try {
    const completion = await api(
      `/api/assignments/${encodeURIComponent(assignmentId)}/complete`,
      {method: "POST", body: "{}"}
    );
    if (completion.hospitalNotification) {
      if (currentAssignment?.id === assignmentId) {
        currentAssignment.hospitalNotification = completion.hospitalNotification;
      }
      const active = activeAssignments.get(assignmentId);
      if (active) active.hospitalNotification = completion.hospitalNotification;
    }
    const completedAssignment = {
      ...(currentAssignment?.id === assignmentId
        ? currentAssignment
        : activeAssignments.get(assignmentId) || {id: assignmentId}),
      status: "Completed",
    };
    if (currentAssignment?.id === assignmentId) {
      currentAssignment = completedAssignment;
      simulationStatus = "completed";
      updateHospitalNotification();
      updateSimulationControls();
      $("journeyMessage").textContent =
        `Ambulance reached ${hospitalName(confirmedHospital)}. Assignment completed and ambulance status is Available.`;
      setSimulationStatusMessage(
        "Demo Simulation complete. The assignment is Completed and the ambulance is Available."
      );
      showNotice("DEMO SIMULATION · AMBULANCE ARRIVED AT THE HOSPITAL", "simulation-arrived");
      addEvent("Assignment completed after the 10-second hospital arrival display.");
      await refreshAssignmentsAfterArrival(completedAssignment);
    } else {
      await loadAssignments();
    }
  } catch (error) {
    if (currentAssignment?.id === assignmentId) {
      updateSimulationControls();
      $("journeyMessage").textContent =
        `Hospital arrival is saved, but assignment completion failed: ${error.message}`;
      setSimulationStatusMessage(error.message);
      showNotice("HOSPITAL ARRIVAL SAVED · COMPLETION RETRY REQUIRED", "simulation-arrived");
      showGlobal(`Hospital assignment could not be completed: ${error.message}`, "error");
    }
  } finally {
    hospitalCompletionPending.delete(assignmentId);
    if (currentAssignment?.id === assignmentId) updateSimulationControls();
  }
}

async function updateHospitalNotificationEta(remainingSeconds, runId) {
  if (
    runId !== journeyRunId
    || isCompletedAssignment(currentAssignment)
    || !currentAssignment?.hospitalNotification
    || !Number.isFinite(remainingSeconds)
  ) return;
  try {
    const result = await api(
      `/api/assignments/${encodeURIComponent(currentAssignment.id)}/hospital-notification`,
      {
        method: "PATCH",
        body: JSON.stringify({remainingSeconds}),
      }
    );
    if (runId !== journeyRunId) return;
    currentAssignment.hospitalNotification = result.notification;
    updateHospitalNotification();
  } catch (error) {
    showGlobal(`Hospital notification ETA could not be updated: ${error.message}`, "error");
    addEvent(`HOSPITAL NOTIFICATION ETA UPDATE FAILED: ${error.message}`);
  }
}

async function persistHospitalArrival(runId) {
  if (runId !== journeyRunId || !currentAssignment) return false;
  try {
    const result = await api(
      `/api/assignments/${encodeURIComponent(currentAssignment.id)}/hospital-notification`,
      {
        method: "PATCH",
        body: JSON.stringify({
          remainingSeconds: 0,
          arrivedAtHospital: true,
        }),
      }
    );
    if (runId !== journeyRunId) return false;
    if (result.alreadySent && !journeyNotificationCreatedByRun) {
      currentAssignment.hospitalNotification = result.notification;
      syncRouteSelectionAvailability();
      simulationStatus = "ready";
      updateHospitalNotification();
      updateSimulationControls();
      $("journeyMessage").textContent =
        "Another simulation already started for this assignment. This duplicate run was not started.";
      setSimulationStatusMessage(
        "A hospital journey is already in progress for this assignment."
      );
      return false;
    }
    journeyNotificationCreatedByRun = true;
    currentAssignment.hospitalNotification = result.notification;
    simulationStatus = "arrived";
    updateHospitalNotification();
    showArrivalSignalSummary();
    $("trafficPanel").hidden = false;
    $("hospitalArrivalMessage").hidden = false;
    $("hospitalArrivalCountdown").hidden = false;
    $("journeyMessage").textContent =
      `Ambulance reached ${hospitalName(confirmedHospital)}. The 10-second hospital arrival display is now active.`;
    setSimulationStatusMessage(
      "Arrived at Hospital. Assignment completion and ambulance release are waiting for the 10-second display."
    );
    showNotice("DEMO SIMULATION · ARRIVED AT HOSPITAL · 10-SECOND HOLD", "simulation-arrived");
    addEvent("AMBULANCE ARRIVED AT HOSPITAL. The final signal state will remain visible for 10 seconds.");
    updateSimulationControls();
    startHospitalArrivalHold(currentAssignment.id);
    return true;
  } catch (error) {
    if (runId === journeyRunId) {
      simulationStatus = "arrival-save-failed";
      updateSimulationControls();
      $("journeyMessage").textContent =
        `The ambulance reached the hospital, but arrival could not be saved: ${error.message}`;
      setSimulationStatusMessage(error.message);
      showNotice("ARRIVAL SAVE FAILED · RETRY REQUIRED", "simulation-arrived");
      showGlobal(`Hospital arrival could not be saved: ${error.message}`, "error");
    }
    return false;
  }
}

function resetSignals() {
  activeSignalIndex = null;
  currentSignals.forEach(signal => {
    signal.ambulanceState = "red";
    signal.crossTrafficState = "green";
    signal.phase = "Normal traffic";
    signal.status = "Waiting for ambulance.";
    updateSignal(signal);
  });
}

function nextSimulationFrame(runId) {
  return new Promise(resolve => {
    const scheduleFrame = () => {
      if (runId !== journeyRunId) {
        resolve(null);
        return;
      }
      if (simulationPaused) {
        resumeResolvers.push(scheduleFrame);
        return;
      }
      frameResolver = resolve;
      animationFrame = requestAnimationFrame(timestamp => {
        animationFrame = null;
        frameResolver = null;
        resolve(timestamp);
      });
    };
    scheduleFrame();
  });
}

async function runForDuration(duration, runId, onProgress = () => {}) {
  let elapsed = 0;
  let previousTimestamp = null;
  if (duration <= 0) {
    onProgress(1);
    return runId === journeyRunId;
  }
  while (elapsed < duration) {
    const timestamp = await nextSimulationFrame(runId);
    if (timestamp === null) {
      if (runId !== journeyRunId) return false;
      previousTimestamp = null;
      continue;
    }
    if (previousTimestamp !== null) {
      elapsed += timestamp - previousTimestamp;
    }
    previousTimestamp = timestamp;
    onProgress(Math.min(1, elapsed / duration));
  }
  return runId === journeyRunId;
}

function animateRouteRange(marker, metrics, startDistance, endDistance, duration, runId) {
  if (endDistance <= startDistance) {
    marker.setLatLng(pointAtDistance(metrics, endDistance));
    return runForDuration(duration, runId);
  }
  return runForDuration(duration, runId, progress => {
    const eased = progress * progress * (3 - 2 * progress);
    marker.setLatLng(pointAtDistance(
      metrics,
      startDistance + (endDistance - startDistance) * eased
    ));
  });
}

function setSimulationStatusMessage(message) {
  $("simulationStatusMessage").textContent = message;
}

async function persistHospitalJourneyStart(runId) {
  journeyStartPending = true;
  try {
    const result = await api(
      `/api/assignments/${encodeURIComponent(currentAssignment.id)}/hospital-notification`,
      {method: "POST", body: "{}"}
    );
    if (!result.notification) {
      throw new Error("The API did not return the saved hospital notification.");
    }
    if (runId !== journeyRunId) return false;
    currentAssignment.hospitalNotification = result.notification;
    syncRouteSelectionAvailability();
    updateHospitalNotification();
    addEvent(
      `Ambulance ${currentAssignment.vehicleNumber || ""} departed for ${hospitalName(confirmedHospital)}.`
    );
    showNotice("DEMO SIMULATION · AMBULANCE EN ROUTE TO CONFIRMED HOSPITAL");
    return true;
  } catch (error) {
    if (runId === journeyRunId) {
      simulationStatus = "ready";
      resetSignals();
      updateSimulationControls();
      const message =
        `The hospital journey was not started because its notification could not be saved: ${error.message}`;
      $("journeyMessage").textContent = message;
      setSimulationStatusMessage(error.message);
      showGlobal(`Could not save the hospital journey notification: ${error.message}`, "error");
      showNotice("HOSPITAL NOTIFICATION COULD NOT BE SAVED", "simulation-arrived");
      addEvent(`HOSPITAL NOTIFICATION SAVE FAILED: ${error.message}`);
    }
    return false;
  } finally {
    journeyStartPending = false;
  }
}

async function runHospitalJourney() {
  if (journeyStartPending || simulationStatus === "running" || simulationStatus === "paused") {
    return false;
  }
  const savedNotificationStatus = currentAssignment?.hospitalNotification?.status;
  if (savedNotificationStatus === "Arrived") {
    startHospitalArrivalHold(currentAssignment.id);
    return true;
  }
  if (savedNotificationStatus === "En Route") {
    if (simulationStatus === "arrival-save-failed") {
      const saved = await persistHospitalArrival(journeyRunId);
      return saved;
    }
    $("journeyMessage").textContent =
      "This hospital journey has already started. Refreshing will not restart the simulation.";
    return false;
  }
  if (isCompletedAssignment(currentAssignment)) return false;
  const points = routeGeometryPoints(
    currentAssignment,
    confirmedHospital,
    confirmedRoute
  );
  if (!points || !ambulanceMarker) {
    $("journeyMessage").textContent = "Saved pickup coordinates, hospital coordinates, and OSRM route geometry are required. No movement was started.";
    return false;
  }

  let timings;
  try {
    timings = readSimulationTimings();
  } catch (error) {
    $("journeyMessage").textContent = error.message;
    setSimulationStatusMessage(error.message);
    return false;
  }

  cancelJourney();
  journeyNotificationCreatedByRun = false;
  const runId = journeyRunId;
  const metrics = routeMetrics(points);
  const destination = [
    Number(confirmedHospital.latitude),
    Number(confirmedHospital.longitude),
  ];
  const movementDuration = Math.max(
    12000,
    Math.min(30000, Number(confirmedRoute.durationSeconds || 0) * 25)
  );
  simulationStatus = "running";
  simulationPaused = false;
  resetSignals();
  $("trafficEventLog").replaceChildren();
  ambulanceMarker.setLatLng(points[0]);
  ambulanceMarker.setZIndexOffset(1000);
  updateHospitalNotification();
  updateSimulationControls();
  $("journeyMessage").textContent =
    `Demo Simulation is running to ${hospitalName(confirmedHospital)}.`;
  setSimulationStatusMessage(
    currentSignals.length
      ? `Processing ${currentSignals.length} route intersection${currentSignals.length === 1 ? "" : "s"} in order.`
      : "No supported route intersections were returned; playing a route-only simulation."
  );

  try {
    let currentDistance = 0;
    if (!currentSignals.length) {
      addEvent("No supported OSM route intersections were returned; no traffic signals will be simulated.");
      if (!await persistHospitalJourneyStart(runId)) return false;
      const completed = await animateRouteRange(
        ambulanceMarker,
        metrics,
        currentDistance,
        metrics.totalDistance,
        movementDuration,
        runId
      );
      if (!completed) return false;
      currentDistance = metrics.totalDistance;
    } else {
      for (const signal of currentSignals) {
        if (runId !== journeyRunId) return false;
        setActiveSignal(signal);
        setSignalState(
          signal,
          "red",
          "green",
          "Normal traffic",
          "Ambulance approaching; priority not yet granted."
        );
        addEvent(
          `Ambulance approaching intersection ${signal.index} (${signal.direction}).`
        );
        showNotice(`AMBULANCE APPROACHING INTERSECTION ${signal.index}`);
        const approachDistance = Math.max(
          currentDistance,
          signal.approachDistanceMeters
        );
        if (!await persistHospitalJourneyStart(runId)) return false;
        if (!await animateRouteRange(
          ambulanceMarker,
          metrics,
          currentDistance,
          approachDistance,
          timings.approach,
          runId
        )) return false;
        currentDistance = approachDistance;

        addEvent(`Traffic priority request generated for intersection ${signal.index}.`);
        setSignalState(
          signal,
          "red",
          "yellow",
          "Conflicting traffic: yellow",
          "Priority requested. Ambulance direction remains RED."
        );
        addEvent(
          `Conflicting signal changed to YELLOW at intersection ${signal.index}; ambulance direction remains RED.`
        );
        showNotice(`SIGNAL TRANSITION · INTERSECTION ${signal.index}`);
        if (!await runForDuration(timings.yellow, runId)) return false;

        setSignalState(
          signal,
          "red",
          "red",
          "All-red clearance",
          "Both directions are RED during the clearance interval."
        );
        addEvent(`All-red clearance started at intersection ${signal.index}.`);
        showNotice(`ALL-RED CLEARANCE · INTERSECTION ${signal.index}`);
        if (!await runForDuration(timings.clearance, runId)) return false;

        setSignalState(
          signal,
          "green",
          "red",
          "Ambulance priority active",
          "GREEN PRIORITY GRANTED TO AMBULANCE."
        );
        addEvent(
          `GREEN PRIORITY GRANTED TO AMBULANCE at intersection ${signal.index}. Conflicting directions remain RED.`
        );
        showNotice("GREEN PRIORITY GRANTED TO AMBULANCE", "simulation-moving");
        const passDistance = Math.max(
          approachDistance,
          signal.passDistanceMeters
        );
        if (!await animateRouteRange(
          ambulanceMarker,
          metrics,
          approachDistance,
          passDistance,
          timings.priority,
          runId
        )) return false;
        currentDistance = passDistance;
        addEvent(
          `Ambulance passed intersection ${signal.index}; priority request revoked.`
        );
        setSignalState(
          signal,
          "yellow",
          "red",
          "Restoring ambulance direction",
          "Ambulance direction is YELLOW; conflicting directions remain RED."
        );
        addEvent(
          `Ambulance direction changed to YELLOW at intersection ${signal.index}; conflicting directions remain RED.`
        );
        showNotice(`RESTORING NORMAL TRAFFIC · INTERSECTION ${signal.index}`);
        if (!await runForDuration(timings.restoreYellow, runId)) return false;

        setSignalState(
          signal,
          "red",
          "green",
          "Normal traffic restored",
          "NORMAL TRAFFIC RESTORED."
        );
        addEvent(`NORMAL TRAFFIC RESTORED at intersection ${signal.index}.`);
        showNotice(`NORMAL TRAFFIC RESTORED · INTERSECTION ${signal.index}`);
        setActiveSignal(null);
        const remainingRatio = Math.max(
          0,
          (metrics.totalDistance - currentDistance) / (metrics.totalDistance || 1)
        );
        await updateHospitalNotificationEta(
          Number(confirmedRoute.durationSeconds) * remainingRatio,
          runId
        );
      }
      if (currentDistance < metrics.totalDistance) {
        const remainingRatio =
          (metrics.totalDistance - currentDistance) / (metrics.totalDistance || 1);
        const remainingDuration = Math.max(
          1500,
          movementDuration * remainingRatio
        );
        if (!await animateRouteRange(
          ambulanceMarker,
          metrics,
          currentDistance,
          metrics.totalDistance,
          remainingDuration,
          runId
        )) return false;
      }
    }

    if (runId !== journeyRunId) return false;
    ambulanceMarker.setLatLng(destination);
    setActiveSignal(null);
    showArrivalSignalSummary();
    return await persistHospitalArrival(runId);
  } catch (error) {
    if (runId === journeyRunId) {
      simulationStatus = "ready";
      updateHospitalNotification();
      updateSimulationControls();
      $("journeyMessage").textContent = `Simulation stopped: ${error.message}`;
      setSimulationStatusMessage(`Simulation stopped: ${error.message}`);
    }
    return false;
  }
}

function resetSimulation() {
  cancelJourney();
  simulationStatus = "ready";
  resetSignals();
  const points = currentAssignment && confirmedHospital && confirmedRoute
    ? routeGeometryPoints(currentAssignment, confirmedHospital, confirmedRoute)
    : null;
  if (points && ambulanceMarker) ambulanceMarker.setLatLng(points[0]);
  $("trafficEventLog").replaceChildren();
  $("hospitalArrivalMessage").hidden = true;
  $("hospitalArrivalCountdown").hidden = true;
  if (confirmedHospital && confirmedRoute) {
    updateHospitalNotification();
    if (
      currentAssignment?.hospitalNotification?.status === "En Route"
      && currentAssignment.hospitalNotification.hospitalId === hospitalKey(confirmedHospital)
    ) {
      setSimulationStatusMessage(
        "The persisted in-system hospital notification remains En Route after refresh."
      );
      $("journeyMessage").textContent =
        `A persisted En Route notification is active for ${hospitalName(confirmedHospital)}.`;
    } else {
      setSimulationStatusMessage(
        currentSignals.length
          ? `Ready. ${currentSignals.length} relevant intersection${currentSignals.length === 1 ? "" : "s"} will be processed sequentially.`
          : "Ready. No supported route intersections are available; only the OSRM route will be animated."
      );
      $("journeyMessage").textContent =
        `Route confirmed for ${hospitalName(confirmedHospital)}. Start the simulation when ready.`;
    }
    showNotice("CONFIRMED HOSPITAL ROUTE READY", "simulation-moving");
  } else {
    updateHospitalNotification();
    setSimulationStatusMessage("Confirm a destination to prepare the route simulation.");
  }
  updateSimulationControls();
}

function pauseSimulation() {
  if (simulationStatus !== "running") return;
  simulationPaused = true;
  simulationStatus = "paused";
  if (animationFrame !== null) {
    cancelAnimationFrame(animationFrame);
    animationFrame = null;
    const resolveFrame = frameResolver;
    frameResolver = null;
    if (resolveFrame) resolveFrame(null);
  }
  updateHospitalNotification();
  updateSimulationControls();
  setSimulationStatusMessage("Paused. Resume to continue this same signal stage.");
  $("journeyMessage").textContent = "Simulation paused; signal states are being held safely.";
  addEvent("Simulation paused; current signal states are held.");
  showNotice("SIMULATION PAUSED");
}

function resumeSimulation() {
  if (simulationStatus !== "paused") return;
  simulationPaused = false;
  simulationStatus = "running";
  updateHospitalNotification();
  updateSimulationControls();
  setSimulationStatusMessage("Resumed. Continuing the current intersection stage.");
  $("journeyMessage").textContent =
    `Demo Simulation is running to ${hospitalName(confirmedHospital)}.`;
  addEvent("Simulation resumed.");
  resumeResolvers.splice(0).forEach(scheduleFrame => scheduleFrame());
}

async function replayHospitalJourney() {
  if (!currentAssignment || !confirmedHospital || !confirmedRoute) return;
  await runHospitalJourney();
}

function displayConfirmedRoute(hospital, route) {
  if (!currentAssignment || !route || !route.geometry?.length) {
    $("journeyMessage").textContent = "The confirmed hospital has no saved OSRM road geometry. Confirm a valid route before simulation.";
    $("trafficPanel").hidden = true;
    $("simulationControls").hidden = true;
    return;
  }
  confirmedHospital = hospital;
  confirmedRoute = route;
  destinationConfirmed = true;
  selectedHospitalId = hospitalKey(hospital);
  const points = routeGeometryPoints(currentAssignment, hospital, route);
  if (!points) {
    $("journeyMessage").textContent = "The pickup or hospital coordinates do not match Davanagere bounds; route playback is unavailable.";
    $("trafficPanel").hidden = true;
    $("simulationControls").hidden = true;
    return;
  }
  $("trafficPanel").hidden = false;
  $("confirmHospitalBtn").disabled = true;
  $("confirmHospitalBtn").textContent = "Hospital destination confirmed";
  $("confirmRouteBtn").hidden = true;
  $("confirmRouteBtn").disabled = true;
  $("routeSummary").textContent =
    `OSRM road distance ${(Number(route.distanceMeters) / 1000).toFixed(1)} km · Estimated travel time ${formatDuration(route.durationSeconds)} · ${route.isFastestTime ? "PRIORITY ROUTE – SHORTEST ESTIMATED TIME · " : ""}Saved confirmed route.`;
  const routeOptionAlreadyDisplayed = routeHospitalId === selectedHospitalId
    && availableHospitalRoutes.some(option => routeId(option) === routeId(route));
  if (hospitalRouteLayer && map) map.removeLayer(hospitalRouteLayer);
  hospitalRouteLayer = null;
  const destination = [Number(hospital.latitude), Number(hospital.longitude)];
  if (!routeOptionAlreadyDisplayed) {
    hospitalRouteLayer = L.polyline(points, {
      color: routeColor(route.isFastestTime ? route : Number(route.routeNumber) || 1),
      weight: 6,
      opacity: .9,
    }).addTo(map);
  }
  if (hospitalMarker && map) map.removeLayer(hospitalMarker);
  const hospitalIcon = L.divIcon({
    className: "hospital-marker-shell",
    html: '<span class="hospital-map-icon selected"><span>+</span></span>',
    iconSize: [36, 36],
    iconAnchor: [18, 33],
    popupAnchor: [0, -30],
  });
  hospitalMarker = L.marker(destination, {icon: hospitalIcon}).addTo(map).bindPopup(
    `Confirmed hospital: ${escapeHtml(hospitalName(hospital))}`
  );
  if (dispatchRouteLayer) {
    map.removeLayer(dispatchRouteLayer);
    dispatchRouteLayer = null;
  }
  if (!ambulanceMarker) {
    const pickup = assignmentCoordinates(currentAssignment, "emergency");
    if (pickup) ambulanceMarker = L.marker(pickup, {icon: ambulanceIcon()}).addTo(map);
  }
  if (ambulanceMarker) ambulanceMarker.setLatLng(points[0]);
  emergencyMarker?.bringToFront();
  if (routeOptionAlreadyDisplayed) {
    const optionPoints = [...alternativeRouteLayers.values()]
      .flatMap(layer => layer.getLatLngs());
    if (optionPoints.length > 1) {
      map.fitBounds(L.latLngBounds(optionPoints), {padding: [35, 35], maxZoom: 16});
    }
  } else {
    map.fitBounds(hospitalRouteLayer.getBounds(), {padding: [35, 35], maxZoom: 16});
  }
  currentSignals = renderSignals(route.intersections, routeMetrics(points));
  const savedRoute = {
    ...route,
    routeId: routeId(route) || "",
    routeNumber: route.routeNumber || 1,
    description: route.description || "Previously confirmed route saved from OSRM.",
    isSavedRoute: true,
  };
  routeNeedsConfirmation = false;
  if (routeOptionAlreadyDisplayed) {
    updateRouteSelection(savedRoute.routeId);
  } else {
    renderRouteAlternatives([savedRoute], {
      selectedRouteId: savedRoute.routeId,
      message: route.isFallback
        ? "OSRM alternatives are unavailable; using the confirmed single OSRM route."
        : "Previously confirmed OSRM route. Loading available OSRM alternatives.",
    });
  }
  $("compareAlternateRoutesBtn").hidden = false;
  $("compareAlternateRoutesBtn").disabled = !patientPickupComplete(currentAssignment);
  if ($("compareAlternateRoutesBtn").disabled) {
    $("compareAlternateRoutesBtn").textContent = "Available after patient pickup";
  }
  $("confirmHospitalBtn").textContent = "Hospital destination confirmed";
  $("confirmHospitalBtn").disabled = true;
  if (currentAssignment?.hospitalNotification?.status === "Arrived") {
    simulationStatus = "arrived";
    $("trafficPanel").hidden = false;
    ambulanceMarker?.setLatLng([
      Number(confirmedHospital.latitude),
      Number(confirmedHospital.longitude),
    ]);
    showArrivalSignalSummary();
    updateHospitalNotification();
    $("hospitalArrivalMessage").hidden = false;
    $("hospitalArrivalCountdown").hidden = false;
    $("journeyMessage").textContent =
      `The saved hospital arrival for ${hospitalName(confirmedHospital)} is restored. The arrival display will continue without replaying the route.`;
    setSimulationStatusMessage(
      "Restored the saved Arrived at Hospital state; the 10-second completion hold continues."
    );
    showNotice("ARRIVED AT HOSPITAL · RESTORING SAVED ARRIVAL DISPLAY", "simulation-arrived");
    updateSimulationControls();
    startHospitalArrivalHold(currentAssignment.id);
  } else {
    resetSimulation();
  }
  if (!routeOptionAlreadyDisplayed && patientPickupComplete(currentAssignment)) {
    void loadHospitalRoutes();
  }
}

async function confirmHospital() {
  if (!currentAssignment || !selectedHospitalId) return;
  if (!patientPickupComplete(currentAssignment)) {
    $("journeyMessage").textContent =
      "The hospital destination can be confirmed after the driver marks the patient as picked up.";
    return;
  }
  if (reporterSelectedDestination && preferredHospital
      && hospitalKey(preferredHospital) !== selectedHospitalId) {
    $("journeyMessage").textContent =
      "The reporter-selected hospital cannot be replaced.";
    return;
  }
  const hospital = hospitalChoices.get(selectedHospitalId);
  if (!hospital) return;
  if (destinationConfirmed && hospitalKey(confirmedHospital) === selectedHospitalId) {
    await loadHospitalRoutes();
    return;
  }
  const assignmentId = currentAssignment.id;
  const destinationId = selectedHospitalId;
  $("confirmHospitalBtn").disabled = true;
  confirmingDestination = true;
  $("hospitalPreference").textContent =
    `Confirming ${hospitalName(hospital)} as the hospital destination…`;
  try {
    const result = await api(`/api/assignments/${encodeURIComponent(assignmentId)}/hospital-destination`, {
      method: "POST",
      body: JSON.stringify({hospitalId: destinationId}),
    });
    if (currentAssignment?.id !== assignmentId) return;
    if (selectedHospitalId !== destinationId) {
      selectAssignment(assignmentId);
      return;
    }
    confirmedHospital = result.destinationHospital;
    confirmedRoute = result.hospitalRoute || null;
    destinationConfirmed = true;
    hospitalChoices.set(hospitalKey(confirmedHospital), confirmedHospital);
    $("hospitalPreference").textContent =
      `Confirmed destination: ${hospitalName(confirmedHospital)}. Compare and confirm an OSRM road route before beginning the journey.`;
    if (confirmedRoute) displayConfirmedRoute(confirmedHospital, confirmedRoute);
    else await loadHospitalRoutes();
  } catch (error) {
    $("journeyMessage").textContent = `Could not confirm hospital destination: ${error.message}`;
  } finally {
    if (currentAssignment?.id === assignmentId) {
      confirmingDestination = false;
      $("confirmHospitalBtn").disabled = destinationConfirmed
        && hospitalKey(confirmedHospital) === selectedHospitalId;
    }
  }
}

async function confirmSelectedRoute() {
  if (!currentAssignment || !destinationConfirmed || !selectedHospitalId) return;
  if (currentAssignment.hospitalNotification) {
    $("journeyMessage").textContent =
      "The hospital route is locked because the ambulance journey has already started.";
    return;
  }
  if (!selectedRouteId) {
    $("routeComparisonMessage").textContent =
      "Select a route on the map or in the comparison list before confirming.";
    return;
  }
  if (!routeNeedsConfirmation) {
    $("journeyMessage").textContent = "This OSRM route is already confirmed.";
    return;
  }
  const selectedRoute = availableHospitalRoutes.find(
    route => routeId(route) === selectedRouteId
  );
  if (!selectedRoute) return;
  const assignmentId = currentAssignment.id;
  const destinationId = selectedHospitalId;
  $("confirmRouteBtn").disabled = true;
  $("confirmRouteBtn").textContent = "Confirming selected route…";
  try {
    const result = await api(`/api/assignments/${encodeURIComponent(assignmentId)}/hospital-route`, {
      method: "POST",
      body: JSON.stringify({routeId: routeId(selectedRoute)}),
    });
    if (currentAssignment?.id !== assignmentId) return;
    if (selectedHospitalId !== destinationId) {
      selectAssignment(assignmentId);
      return;
    }
    confirmedHospital = result.destinationHospital || confirmedHospital;
    confirmedRoute = result.hospitalRoute;
    hospitalChoices.set(hospitalKey(confirmedHospital), confirmedHospital);
    $("hospitalPreference").textContent =
      `Confirmed destination: ${hospitalName(confirmedHospital)}. The OSRM route is confirmed. Start the hospital journey simulation when ready.`;
    displayConfirmedRoute(confirmedHospital, confirmedRoute);
  } catch (error) {
    $("journeyMessage").textContent = `Could not confirm the selected OSRM route: ${error.message}. No movement was started.`;
    $("confirmRouteBtn").disabled = false;
    $("confirmRouteBtn").textContent = "Retry route confirmation";
  }
}

async function loadAssignments() {
  if (assignmentLoadInProgress) return;
  assignmentLoadInProgress = true;
  if (!activeAssignments.size && !currentAssignment) {
    $("assignmentSelect").innerHTML = '<option value="">Loading assignments…</option>';
  }
  try {
    const assignments = await api("/api/assignments");
    populateAssignments(assignments);
  } catch (error) {
    $("assignmentSelect").innerHTML = '<option value="">Assignments unavailable</option>';
    $("hospitalPreference").textContent = `Could not load assignments: ${error.message}`;
    $("assignmentDetails").innerHTML = "<p>Check that an administrator is signed in and try refreshing.</p>";
  } finally {
    assignmentLoadInProgress = false;
  }
}

function startAssignmentPolling() {
  if (assignmentPollingTimer !== null) return;
  assignmentPollingTimer = setInterval(() => {
    loadAssignments();
  }, 5000);
}

async function refreshAssignmentsAfterArrival(completedAssignment) {
  currentAssignment = completedAssignment;
  activeAssignments.delete(completedAssignment.id);
  try {
    const assignments = await api("/api/assignments");
    activeAssignments = new Map(
      assignments
        .filter(assignment =>
          assignment.id !== completedAssignment.id
          && isActiveAssignment(assignment)
        )
        .map(assignment => [assignment.id, assignment])
    );
  } catch (error) {
    showGlobal(
      `Arrival was saved, but the active assignment list could not be refreshed: ${error.message}`,
      "error"
    );
  }
  const active = [...activeAssignments.values()];
  $("assignmentSelect").innerHTML = active.length
    ? '<option value="">Select an active assignment</option>' + active.map(assignment =>
      `<option value="${escapeHtml(assignment.id)}">${escapeHtml(assignment.vehicleNumber || "Ambulance")} · ${escapeHtml(assignment.emergencyType || "Emergency")} · ${escapeHtml(assignment.pickupLocation || "Location unavailable")}</option>`
    ).join("")
    : '<option value="">No active assignments</option>';
  renderAssignmentDetails(currentAssignment);
  $("hospitalPreference").textContent =
    `Hospital arrival confirmed for ${hospitalName(confirmedHospital)}. Assignment ${completedAssignment.id} is Completed.`;
}

async function loadAdmin() {
  $("loginPanel").hidden = true;
  $("adminPanel").hidden = false;
  $("logoutBtn").hidden = false;
  try {
    initializeMap();
  } catch (error) {
    showGlobal(error.message, "error");
  }
  await loadHospitalDirectory();
  await loadAssignments();
  startAssignmentPolling();
  setTimeout(() => map?.invalidateSize(), 120);
}

async function loadHospitalDirectory() {
  $("hospitalDirectoryMessage").textContent = "Loading saved hospital records…";
  try {
    const items = await api("/api/admin/hospitals?includeInactive=true");
    registeredHospitals = Array.isArray(items) ? items : [];
    hospitalChoices = new Map(
      registeredHospitals.map(hospital => [hospitalKey(hospital), hospital])
    );
    renderHospitalDirectory(filteredHospitalDirectory());
  } catch (error) {
    $("hospitalDirectoryPanel").hidden = false;
    $("hospitalDirectoryMessage").textContent =
      `Could not load hospital records: ${error.message}`;
    $("hospitalDirectoryList").innerHTML =
      '<p class="empty" role="alert">Hospital directory could not be loaded.</p>';
  }
}

$("logoutBtn").addEventListener("click", async () => {
  try {
    await api("/api/logout", {method: "POST", body: "{}"});
  } finally {
    location.reload();
  }
});

$("assignmentSelect").addEventListener("change", () => {
  requestedAssignmentId = "";
  selectAssignment($("assignmentSelect").value);
});
$("refreshAssignmentsBtn").addEventListener("click", async () => {
  await loadHospitalDirectory();
  await loadAssignments();
});
$("searchHospitalsBtn").addEventListener("click", searchHospitals);
$("hospitalSearch").addEventListener("input", () => {
  renderHospitalDirectory(filteredHospitalDirectory());
});
$("hospitalSearch").addEventListener("keydown", event => {
  if (event.key === "Enter") {
    event.preventDefault();
    searchHospitals();
  }
});
$("confirmHospitalBtn").addEventListener("click", confirmHospital);
$("confirmRouteBtn").addEventListener("click", confirmSelectedRoute);
$("compareAlternateRoutesBtn").addEventListener("click", loadHospitalRoutes);
$("startSimulationBtn").addEventListener("click", () => runHospitalJourney());
$("pauseSimulationBtn").addEventListener("click", pauseSimulation);
$("resumeSimulationBtn").addEventListener("click", resumeSimulation);
$("replayHospitalBtn").addEventListener("click", replayHospitalJourney);
$("resetSimulationBtn").addEventListener("click", resetSimulation);
(async function restoreSession() {
  try {
    const state = await api("/api/session");
    if (state.loggedIn && state.role === "admin") {
      await loadAdmin();
    } else if (state.loggedIn) {
      $("loginMessage").textContent = "You are signed in as a driver. Log out and use the shared Admin Login to access Hospital Navigation.";
      $("logoutBtn").hidden = false;
    }
  } catch (error) {
    $("loginMessage").textContent = `Could not restore the admin session: ${error.message}`;
  }
})();
