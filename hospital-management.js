const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;
const $ = id => document.getElementById(id);
const DAVANAGERE_CENTER = [14.4644, 75.9218];
const DAVANAGERE_BOUNDS = [[14.35, 75.80], [14.58, 76.05]];

let editingHospitalId = "";
let directorySearchTimer = null;
let directoryRequestId = 0;
let locationResolveTimer = null;
let locationResolveRequestId = 0;
let resolvedMapsAddress = "";
let sourceImportTimer = null;
let sourceImportRequestId = 0;
let sourceImportPromise = null;
let importedSuggestions = {};
let hospitalImportApplied = false;
let manuallyEditedFields = new Set();
let hospitalLocationMap = null;
let hospitalLocationMarker = null;

async function api(path, options = {}) {
  let response;
  try {
    response = await fetch(`${API}${path}`, {
      credentials: "include",
      headers: {"Content-Type": "application/json", ...(options.headers || {})},
      ...options,
    });
  } catch (error) {
    if (error instanceof TypeError) {
      throw new Error(
        `Could not reach the Flask API at ${API}. Check that the backend is running and this page is served from localhost or 127.0.0.1.`,
      );
    }
    throw error;
  }
  const responseText = await response.text();
  let data = {};
  if (responseText) {
    try {
      data = JSON.parse(responseText);
    } catch (error) {
      if (!(error instanceof SyntaxError)) throw error;
      data = {message: responseText.trim().slice(0, 500)};
    }
  }
  if (!response.ok) {
    const message = data && typeof data.message === "string"
      ? data.message
      : `Request failed (${response.status})`;
    throw new Error(message);
  }
  return data;
}

function escapeHtml(value) {
  return String(value ?? "").replace(/[&<>"']/g, character => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[character]);
}

function safeHttpUrl(value) {
  try {
    const url = new URL(value);
    return ["http:", "https:"].includes(url.protocol) ? url.href : "";
  } catch {
    return "";
  }
}

function validHospitalCoordinates(latitudeValue, longitudeValue) {
  if (
    latitudeValue === null || latitudeValue === undefined || latitudeValue === ""
    || longitudeValue === null || longitudeValue === undefined || longitudeValue === ""
  ) return null;
  const latitude = Number(latitudeValue);
  const longitude = Number(longitudeValue);
  if (
    !Number.isFinite(latitude) || !Number.isFinite(longitude)
    || latitude < -90 || latitude > 90
    || longitude < -180 || longitude > 180
  ) return null;
  return [latitude, longitude];
}

function isInDavanagere(point) {
  return point[0] >= DAVANAGERE_BOUNDS[0][0]
    && point[0] <= DAVANAGERE_BOUNDS[1][0]
    && point[1] >= DAVANAGERE_BOUNDS[0][1]
    && point[1] <= DAVANAGERE_BOUNDS[1][1];
}

function isGoogleMapsLink(value) {
  try {
    const url = new URL(value);
    const host = url.hostname.toLowerCase();
    return ["http:", "https:"].includes(url.protocol)
      && (
        host === "maps.app.goo.gl"
        || host === "maps.google.com"
        || host === "maps.google.co.in"
        || host === "goo.gl" && url.pathname.toLowerCase().includes("maps")
        || ["google.com", "google.co.in", "www.google.com", "www.google.co.in"].includes(host)
          && url.pathname.toLowerCase().includes("/maps")
      );
  } catch {
    return false;
  }
}

function clearImportedSuggestions() {
  for (const [id, suggestion] of Object.entries(importedSuggestions)) {
    if ($(id).value === suggestion.value) {
      $(id).value = suggestion.previousValue;
    }
  }
  importedSuggestions = {};
  hospitalImportApplied = false;
  $("hospitalImportReviewed").checked = false;
  $("hospitalImportReviewed").required = false;
  $("hospitalImportReview").hidden = true;
  syncHospitalLocationMarker();
}

function resetHospitalImport() {
  clearTimeout(sourceImportTimer);
  sourceImportRequestId += 1;
  sourceImportPromise = null;
  clearImportedSuggestions();
  $("hospitalImportStatus").textContent = "";
}

function setImportedSuggestion(id, value) {
  if (
    value === undefined || value === null || value === ""
    || manuallyEditedFields.has(id)
  ) return;
  const previousValue = $(id).value;
  if (previousValue === value) return;
  $(id).value = value;
  importedSuggestions[id] = {value, previousValue};
}

function markHospitalFieldEdited(id) {
  manuallyEditedFields.add(id);
  if (hospitalImportApplied) $("hospitalImportReviewed").checked = false;
}

async function importHospitalSource(value, requestId) {
  $("hospitalImportStatus").textContent = "Fetching and checking the hospital source…";
  try {
    const result = await api("/api/admin/hospitals/import-source", {
      method: "POST",
      body: JSON.stringify({sourceUrl: value}),
    });
    if (
      requestId !== sourceImportRequestId
      || $("hospitalSourceUrl").value.trim() !== value
    ) return;
    const suggestions = result.suggestions || {};
    setImportedSuggestion("officialName", suggestions.officialName);
    setImportedSuggestion("hospitalType", suggestions.hospitalType);
    setImportedSuggestion("hospitalAddress", suggestions.address);
    setImportedSuggestion("contactNumber", suggestions.contactNumber);
    if (Array.isArray(suggestions.facilities)) {
      const facilityText = suggestions.facilities
        .filter(name => typeof name === "string" && name.trim())
        .map(name => name.trim().replace(/[|\r\n]+/g, " ").replace(/\s+/g, " "))
        .join("\n");
      if (facilityText) {
        setImportedSuggestion("hospitalFacilities", facilityText);
        setImportedSuggestion("facilitiesSourceUrl", value);
      }
    }

    const point = validHospitalCoordinates(suggestions.latitude, suggestions.longitude);
    if (
      point && point[0] !== point[1] && isInDavanagere(point)
      && !manuallyEditedFields.has("hospitalLatitude")
      && !manuallyEditedFields.has("hospitalLongitude")
    ) {
      setImportedSuggestion("hospitalLatitude", point[0].toFixed(6));
      setImportedSuggestion("hospitalLongitude", point[1].toFixed(6));
      syncHospitalLocationMarker(true);
    }

    hospitalImportApplied = true;
    $("hospitalImportReviewed").checked = false;
    $("hospitalImportReviewed").required = true;
    $("hospitalImportReview").hidden = false;
    const warnings = Array.isArray(result.warnings) ? result.warnings : [];
    const locationText = result.locationSource
      ? ` Coordinates from ${result.locationSource}.`
      : "";
    $("hospitalImportStatus").textContent =
      `Draft suggestions loaded. Review every value and verify the source before saving.${locationText} ${warnings.join(" ")}`;
  } catch (error) {
    if (requestId !== sourceImportRequestId) return;
    $("hospitalImportStatus").textContent =
      `${error.message} Enter the details manually and use a verifiable source URL.`;
  }
}

function handleHospitalSourceInput() {
  resetHospitalImport();
  const value = $("hospitalSourceUrl").value.trim();
  if (!safeHttpUrl(value)) return;
  const requestId = sourceImportRequestId;
  $("hospitalImportStatus").textContent = "Hospital source URL detected; preparing to import suggestions…";
  sourceImportTimer = setTimeout(() => {
    sourceImportPromise = importHospitalSource(value, requestId);
  }, 500);
}

function hospitalLocationText(item) {
  const point = validHospitalCoordinates(item.latitude, item.longitude);
  return point
    ? `${point[0].toFixed(5)}, ${point[1].toFixed(5)}`
    : "Location not added";
}

function syncHospitalLocationMarker(centerOnPoint = false) {
  if (!hospitalLocationMap) return;
  const point = validHospitalCoordinates(
    $("hospitalLatitude").value,
    $("hospitalLongitude").value,
  );
  if (!point || !isInDavanagere(point) || point[0] === point[1]) {
    if (hospitalLocationMarker) {
      hospitalLocationMap.removeLayer(hospitalLocationMarker);
      hospitalLocationMarker = null;
    }
    return;
  }
  if (!hospitalLocationMarker) {
    const hospitalIcon = L.divIcon({
      className: "hospital-marker-shell",
      html: '<span class="hospital-location-map-icon"><span>+</span></span>',
      iconSize: [36, 36],
      iconAnchor: [18, 33],
      popupAnchor: [0, -30],
    });
    hospitalLocationMarker = L.marker(point, {icon: hospitalIcon}).addTo(hospitalLocationMap);
  } else {
    hospitalLocationMarker.setLatLng(point);
  }
  if (centerOnPoint) hospitalLocationMap.setView(point, 15);
}

function setHospitalLocationFromMap(latitude, longitude) {
  const point = [latitude, longitude];
  if (!isInDavanagere(point) || latitude === longitude) return;
  markHospitalFieldEdited("hospitalLatitude");
  markHospitalFieldEdited("hospitalLongitude");
  $("hospitalLatitude").value = latitude.toFixed(6);
  $("hospitalLongitude").value = longitude.toFixed(6);
  syncHospitalLocationMarker();
  $("hospitalLocationStatus").textContent = "Map position selected. Verify the marker before saving.";
}

function initializeHospitalLocationMap(centerOnPoint = false) {
  if (!window.L) {
    $("hospitalFormMessage").textContent =
      "The map picker is unavailable. You can still enter verified coordinates manually.";
    return;
  }
  if (!hospitalLocationMap) {
    hospitalLocationMap = L.map("hospitalLocationMap", {
      maxBounds: DAVANAGERE_BOUNDS,
      maxBoundsViscosity: 1,
    }).setView(
      DAVANAGERE_CENTER,
      13,
    );
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
      attribution: '&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      maxZoom: 19,
    }).addTo(hospitalLocationMap);
    hospitalLocationMap.on("click", event => {
      setHospitalLocationFromMap(event.latlng.lat, event.latlng.lng);
    });
  }
  setTimeout(() => {
    hospitalLocationMap.invalidateSize();
    syncHospitalLocationMarker(centerOnPoint);
  }, 100);
}

async function resolveHospitalLocationLink(value, requestId) {
  $("hospitalLocationStatus").textContent = "Resolving Google Maps link…";
  $("hospitalLatitude").value = "";
  $("hospitalLongitude").value = "";
  syncHospitalLocationMarker();
  try {
    const location = await api("/api/admin/hospitals/resolve-location", {
      method: "POST",
      body: JSON.stringify({mapUrl: value}),
    });
    if (
      requestId !== locationResolveRequestId
      || $("hospitalAddress").value.trim() !== value
    ) return;
    const point = validHospitalCoordinates(location.latitude, location.longitude);
    if (!point || point[0] === point[1] || !isInDavanagere(point)) {
      throw new Error("The resolved location is outside the supported Davangere routing area.");
    }
    $("hospitalLatitude").value = point[0].toFixed(6);
    $("hospitalLongitude").value = point[1].toFixed(6);
    resolvedMapsAddress = value;
    syncHospitalLocationMarker(true);
    $("hospitalLocationStatus").textContent =
      `Location detected using ${location.source}. Verify the marker or click the map to adjust it.`;
  } catch (error) {
    if (requestId !== locationResolveRequestId) return;
    $("hospitalLocationStatus").textContent =
      `${error.message} Select the location manually on the map.`;
  }
}

function handleHospitalAddressInput() {
  markHospitalFieldEdited("hospitalAddress");
  clearTimeout(locationResolveTimer);
  const value = $("hospitalAddress").value.trim();
  const requestId = ++locationResolveRequestId;
  if (!isGoogleMapsLink(value)) {
    if (resolvedMapsAddress && resolvedMapsAddress !== value) {
      $("hospitalLatitude").value = "";
      $("hospitalLongitude").value = "";
      syncHospitalLocationMarker();
      resolvedMapsAddress = "";
    }
    $("hospitalLocationStatus").textContent = "";
    return;
  }
  resolvedMapsAddress = "";
  $("hospitalLatitude").value = "";
  $("hospitalLongitude").value = "";
  syncHospitalLocationMarker();
  $("hospitalLocationStatus").textContent = "Google Maps link detected; resolving location…";
  locationResolveTimer = setTimeout(
    () => resolveHospitalLocationLink(value, requestId),
    500,
  );
}

function validateHospitalCoordinates() {
  const latitude = $("hospitalLatitude").value.trim();
  const longitude = $("hospitalLongitude").value.trim();
  if (!latitude && !longitude) return "";
  if (!latitude || !longitude) {
    return "Enter both latitude and longitude, or leave both blank.";
  }
  if (!validHospitalCoordinates(latitude, longitude)) {
    return "Latitude must be between -90 and 90 and longitude between -180 and 180.";
  }
  const point = [Number(latitude), Number(longitude)];
  if (point[0] === point[1]) {
    return "Latitude and longitude must be different values.";
  }
  if (!isInDavanagere(point)) {
    return "Hospital coordinates must be within the supported Davanagere routing area.";
  }
  return "";
}

async function loadHospitalDirectory() {
  const requestId = ++directoryRequestId;
  const query = $("directorySearch").value.trim();
  const params = new URLSearchParams();
  if (query) params.set("q", query);
  if ($("includeInactive").checked) params.set("includeInactive", "true");
  $("hospitalDirectoryMessage").classList.remove("directory-success");
  $("hospitalDirectoryMessage").textContent = "Loading saved hospital records…";
  try {
    const queryString = params.toString();
    const path = `/api/admin/hospitals${queryString ? `?${queryString}` : ""}`;
    const items = await api(path);
    if (requestId !== directoryRequestId) return;
    renderHospitalDirectory(items);
    $("hospitalDirectoryMessage").textContent =
      `${items.length} saved hospital record${items.length === 1 ? "" : "s"}.`;
  } catch (error) {
    if (requestId !== directoryRequestId) return;
    $("hospitalDirectoryMessage").textContent =
      `Could not load hospital records: ${error.message}`;
    $("hospitalDirectoryList").innerHTML =
      '<p class="empty" role="alert">Hospital directory could not be loaded.</p>';
  }
}

function renderHospitalDirectory(items) {
  if (!items.length) {
    $("hospitalDirectoryList").innerHTML =
      '<p class="empty">No matching hospitals are saved yet. Add verified records using the hospital management form.</p>';
    return;
  }
  $("hospitalDirectoryList").innerHTML = items.map(item => {
    const location = hospitalLocationText(item);
    return `
      <article class="hospital-directory-item">
        <div>
          <h3>${escapeHtml(item.officialName)}</h3>
          <p>${escapeHtml(item.address)}</p>
          <p>${escapeHtml(item.hospitalType)} · ${escapeHtml(item.contactNumber || "No verified contact number")} · ${escapeHtml(location)}</p>
          <span class="hospital-active-tag${item.active === false ? " inactive" : ""}">${item.active === false ? "Inactive" : "Active"}</span>
        </div>
        <div class="hospital-directory-actions">
          <button class="outline-btn" type="button" data-view-hospital="${escapeHtml(item.hospitalId)}">View</button>
          <button class="outline-btn" type="button" data-edit-hospital="${escapeHtml(item.hospitalId)}">Edit</button>
        </div>
      </article>`;
  }).join("");
  $("hospitalDirectoryList").querySelectorAll("[data-view-hospital]").forEach(button => {
    button.addEventListener("click", () => viewHospital(button.dataset.viewHospital));
  });
  $("hospitalDirectoryList").querySelectorAll("[data-edit-hospital]").forEach(button => {
    button.addEventListener("click", () => editHospital(button.dataset.editHospital));
  });
}

function showHospitalForm() {
  manuallyEditedFields = new Set();
  clearTimeout(locationResolveTimer);
  locationResolveRequestId += 1;
  resolvedMapsAddress = "";
  resetHospitalImport();
  editingHospitalId = "";
  $("hospitalForm").reset();
  $("hospitalFormEyebrow").textContent = "NEW DIRECTORY RECORD";
  $("hospitalFormHeading").textContent = "Add a hospital";
  $("saveHospitalBtn").textContent = "Save hospital";
  $("hospitalActive").value = "true";
  $("hospitalDetailsPanel").hidden = true;
  $("hospitalFormPanel").hidden = false;
  $("hospitalFormMessage").textContent = "";
  $("hospitalFormMessage").className = "form-message";
  $("hospitalLocationStatus").textContent = "";
  syncHospitalLocationMarker();
  initializeHospitalLocationMap();
  $("hospitalFormPanel").scrollIntoView({behavior: "smooth", block: "center"});
}

function hideHospitalForm() {
  manuallyEditedFields = new Set();
  clearTimeout(locationResolveTimer);
  locationResolveRequestId += 1;
  resolvedMapsAddress = "";
  editingHospitalId = "";
  $("hospitalFormPanel").hidden = true;
  $("hospitalForm").reset();
  resetHospitalImport();
  syncHospitalLocationMarker();
  $("hospitalDetailsPanel").hidden = true;
  $("hospitalFormMessage").textContent = "";
  $("hospitalFormMessage").className = "form-message";
  $("hospitalLocationStatus").textContent = "";
}

async function viewHospital(id) {
  try {
    const item = await api(`/api/admin/hospitals/${encodeURIComponent(id)}`);
    const facilities = (item.facilities || []).map(facility => {
      const sourceUrl = safeHttpUrl(facility.sourceUrl);
      return `${escapeHtml(facility.name)} (${sourceUrl
        ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">source</a>`
        : "source unavailable"})`;
    }).join(", ") || "No facilities listed.";
    const sourceUrl = safeHttpUrl(item.sourceUrl);
    const location = hospitalLocationText(item);
    $("hospitalDetails").innerHTML = `
      <strong>Official name:</strong> ${escapeHtml(item.officialName)}<br>
      <strong>Address:</strong> ${escapeHtml(item.address)}<br>
      <strong>Type:</strong> ${escapeHtml(item.hospitalType)}<br>
      <strong>Contact:</strong> ${escapeHtml(item.contactNumber || "No verified contact number")}<br>
      <strong>Location:</strong> ${escapeHtml(location)}<br>
      <strong>Hospital ID:</strong> ${escapeHtml(item.hospitalId)}<br>
      <strong>Verified source:</strong> ${sourceUrl ? `<a href="${escapeHtml(sourceUrl)}" target="_blank" rel="noopener noreferrer">${escapeHtml(item.sourceUrl)}</a>` : "Source unavailable"}<br>
      <strong>Verified facilities:</strong> ${facilities}<br>
      <strong>Last verified:</strong> ${escapeHtml(item.verifiedAt || "Not recorded")}`;
    $("hospitalDetailsPanel").hidden = false;
    $("hospitalDetailsPanel").scrollIntoView({behavior: "smooth", block: "center"});
  } catch (error) {
    $("hospitalDirectoryMessage").textContent =
      `Could not view hospital details: ${error.message}`;
  }
}

async function editHospital(id) {
  try {
    manuallyEditedFields = new Set();
    const item = await api(`/api/admin/hospitals/${encodeURIComponent(id)}`);
    clearTimeout(locationResolveTimer);
    locationResolveRequestId += 1;
    resolvedMapsAddress = "";
    resetHospitalImport();
    editingHospitalId = item.hospitalId;
    $("hospitalForm").reset();
    $("officialName").value = item.officialName || "";
    $("hospitalType").value = item.hospitalType || "";
    $("hospitalAddress").value = item.address || "";
    $("hospitalLatitude").value = item.latitude ?? "";
    $("hospitalLongitude").value = item.longitude ?? "";
    $("contactNumber").value = item.contactNumber || "";
    $("hospitalActive").value = item.active === false ? "false" : "true";
    $("hospitalSourceUrl").value = item.sourceUrl || "";
    const facilities = Array.isArray(item.facilities) ? item.facilities : [];
    $("hospitalFacilities").value = facilities.map(facility =>
      `${facility.name} | ${facility.sourceUrl || ""}`
    ).join("\n");
    $("facilitiesSourceUrl").value = "";
    $("hospitalFormEyebrow").textContent = "EDIT DIRECTORY RECORD";
    $("hospitalFormHeading").textContent = "Update hospital details";
    $("saveHospitalBtn").textContent = "Save changes";
    $("hospitalDetailsPanel").hidden = true;
    $("hospitalFormPanel").hidden = false;
    $("hospitalFormMessage").textContent = "";
    $("hospitalLocationStatus").textContent = "";
    initializeHospitalLocationMap(true);
    $("hospitalFormPanel").scrollIntoView({behavior: "smooth", block: "center"});
  } catch (error) {
    $("hospitalDirectoryMessage").textContent =
      `Could not load hospital for editing: ${error.message}`;
  }
}

async function saveHospital(event) {
  event.preventDefault();
  const sourceUrl = $("hospitalSourceUrl").value.trim();
  const importStatus = $("hospitalImportStatus").textContent;
  if (safeHttpUrl(sourceUrl) && importStatus.startsWith("Hospital source URL detected")) {
    clearTimeout(sourceImportTimer);
    const requestId = sourceImportRequestId;
    $("saveHospitalBtn").disabled = true;
    try {
      sourceImportPromise = importHospitalSource(sourceUrl, requestId);
      await sourceImportPromise;
    } finally {
      $("saveHospitalBtn").disabled = false;
    }
  } else if (importStatus.startsWith("Fetching and checking")) {
    $("saveHospitalBtn").disabled = true;
    try {
      if (sourceImportPromise) await sourceImportPromise;
    } finally {
      $("saveHospitalBtn").disabled = false;
    }
  }
  if (hospitalImportApplied && !$("hospitalImportReviewed").checked) {
    $("hospitalFormMessage").textContent =
      "Review the imported suggestions and confirm the source before saving.";
    $("hospitalFormMessage").className = "form-message error";
    return;
  }
  const address = $("hospitalAddress").value.trim();
  const locationStatus = $("hospitalLocationStatus").textContent;
  if (
    isGoogleMapsLink(address)
    && (locationStatus.startsWith("Google Maps link detected")
      || locationStatus.startsWith("Resolving Google Maps link"))
  ) {
    clearTimeout(locationResolveTimer);
    const requestId = ++locationResolveRequestId;
    $("saveHospitalBtn").disabled = true;
    await resolveHospitalLocationLink(address, requestId);
    $("saveHospitalBtn").disabled = false;
  }
  const coordinateError = validateHospitalCoordinates();
  if (coordinateError) {
    $("hospitalFormMessage").textContent = coordinateError;
    $("hospitalFormMessage").className = "form-message error";
    return;
  }
  const facilitySourceUrl = $("facilitiesSourceUrl").value.trim();
  const facilities = $("hospitalFacilities").value.split(/\r?\n/).flatMap(line => {
    const [name, sourceUrl = ""] = line.split("|", 2).map(value => value.trim());
    return name ? [{name, sourceUrl: sourceUrl || facilitySourceUrl}] : [];
  });
  const payload = {
    officialName: $("officialName").value.trim(),
    hospitalType: $("hospitalType").value,
    address: $("hospitalAddress").value.trim(),
    latitude: $("hospitalLatitude").value,
    longitude: $("hospitalLongitude").value,
    contactNumber: $("contactNumber").value.trim() || null,
    active: $("hospitalActive").value === "true",
    sourceUrl: $("hospitalSourceUrl").value.trim(),
    facilities,
    importedFromUrl: hospitalImportApplied,
    sourceReviewed: $("hospitalImportReviewed").checked,
  };
  const hospitalId = editingHospitalId;
  $("saveHospitalBtn").disabled = true;
  $("hospitalFormMessage").textContent = "Saving the hospital record…";
  try {
    const path = hospitalId
      ? `/api/admin/hospitals/${encodeURIComponent(hospitalId)}`
      : "/api/admin/hospitals";
    const result = await api(path, {
      method: hospitalId ? "PATCH" : "POST",
      body: JSON.stringify(payload),
    });
    hideHospitalForm();
    await loadHospitalDirectory();
    $("hospitalDirectoryMessage").textContent = result.message || "Hospital record saved.";
    $("hospitalDirectoryMessage").classList.add("directory-success");
  } catch (error) {
    $("hospitalFormMessage").textContent = error.message;
    $("hospitalFormMessage").className = "form-message error";
  } finally {
    $("saveHospitalBtn").disabled = false;
  }
}

async function loadAdmin() {
  $("loginPanel").hidden = true;
  $("adminPanel").hidden = false;
  $("logoutBtn").hidden = false;
  await loadHospitalDirectory();
}

$("logoutBtn").addEventListener("click", async () => {
  try {
    await api("/api/logout", {method: "POST", body: "{}"});
    location.reload();
  } catch (error) {
    $("globalMessage").textContent = `Could not log out: ${error.message}`;
  }
});

$("addHospitalBtn").addEventListener("click", showHospitalForm);
$("closeHospitalForm").addEventListener("click", hideHospitalForm);
$("cancelHospitalForm").addEventListener("click", hideHospitalForm);
$("hospitalForm").addEventListener("submit", saveHospital);
$("hospitalAddress").addEventListener("input", handleHospitalAddressInput);
$("hospitalSourceUrl").addEventListener("input", handleHospitalSourceInput);
for (const id of [
  "officialName", "contactNumber", "hospitalFacilities", "facilitiesSourceUrl",
]) {
  $(id).addEventListener("input", () => markHospitalFieldEdited(id));
}
$("hospitalType").addEventListener("change", () => markHospitalFieldEdited("hospitalType"));
$("hospitalLatitude").addEventListener("input", () => {
  markHospitalFieldEdited("hospitalLatitude");
  syncHospitalLocationMarker();
});
$("hospitalLongitude").addEventListener("input", () => {
  markHospitalFieldEdited("hospitalLongitude");
  syncHospitalLocationMarker();
});
$("clearHospitalLocation").addEventListener("click", () => {
  if (hospitalImportApplied) $("hospitalImportReviewed").checked = false;
  $("hospitalLatitude").value = "";
  $("hospitalLongitude").value = "";
  manuallyEditedFields.delete("hospitalLatitude");
  manuallyEditedFields.delete("hospitalLongitude");
  syncHospitalLocationMarker();
  $("hospitalLocationStatus").textContent = "Coordinates cleared.";
});
$("closeHospitalDetails").addEventListener("click", () => {
  $("hospitalDetailsPanel").hidden = true;
});
$("includeInactive").addEventListener("change", loadHospitalDirectory);
$("directorySearch").addEventListener("input", () => {
  clearTimeout(directorySearchTimer);
  directorySearchTimer = setTimeout(loadHospitalDirectory, 250);
});

(async function restoreSession() {
  try {
    const state = await api("/api/session");
    if (state.loggedIn && state.role === "admin") {
      await loadAdmin();
    } else if (state.loggedIn) {
      $("loginMessage").textContent =
        "You are signed in as a driver. Log out and use the shared Admin Login to access Hospital Directory.";
      $("logoutBtn").hidden = false;
    }
  } catch (error) {
    $("loginMessage").textContent =
      `Could not restore the admin session: ${error.message}`;
  }
})();
