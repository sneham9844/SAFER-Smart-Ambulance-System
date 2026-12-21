const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;
const DAVANAGERE_CENTER = [14.4644, 75.9218];
const DAVANAGERE_BOUNDS = [[14.35, 75.80], [14.58, 76.05]];
let selectedRole = "admin";
let showAllActiveEmergencyReports = false;
let adminMap, driverMap, driverAssignmentMarker;
const ambulanceMarkers = new Map();
const emergencyMarkers = new Map();
const hospitalMarkers = new Map();
let currentDriverAssignment = null;
let adminAssignmentItems = new Map();
let adminActiveAssignments = [];
let selectedAdminAssignmentId = "";
let adminSimulationRouteLayer = null;
let adminSimulationEmergencyMarker = null;
let adminSimulationAmbulanceMarker = null;
let adminSimulationFleetMarker = null;
let selectedEmergencyId = "";
let recommendationData = null;
let selectedRouteLayer = null;
let emergencyLocationMarker = null;
let driverRouteLayer = null;
let driverHospitalRouteLayer = null;
let driverHospitalMarker = null;
let driverAmbulanceMarker = null;
let recommendationRequest = 0;
let simulationPatientMarker = null;
let activeSimulationContext = null;
let arrivalSimulationId = 0;
let simulationPaused = false;
let simulationAnimationFrame = null;
let simulationAnimationResolve = null;
let editingAmbulanceId = null;
let coordinateSelection = null;
let locationLookupVersion = 0;
let pendingAddressLookup = null;
let adminAmbulanceItems = new Map();
let adminEmergencyItems = new Map();
let ambulanceRefreshTimer = null;
let driverAssignmentRefreshTimer = null;
let pickupSimulationStartPending = false;
let driverAssignmentRefreshInProgress = false;
let lastFittedMarkers = null;
let adminLoadHasError = false;
let mapTilesFailed = false;
const reverseGeocodeCache = new Map();
let geocodeQueue = Promise.resolve();
let lastGeocodeAt = 0;

const $ = (id) => document.getElementById(id);
function showMessage(element, text, type = "") {
  element.textContent = text;
  element.className = `form-message ${type}`;
}
async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    credentials: "include",
    headers: {"Content-Type": "application/json", ...(options.headers || {})},
    ...options
  });
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.message || `Request failed (${response.status})`);
  return data;
}

function selectLoginRole(role) {
  selectedRole = role;
  document.querySelectorAll(".role-tab").forEach(tab => tab.classList.toggle("active", tab.dataset.role === role));
  document.querySelectorAll(".admin-field").forEach(field => field.hidden = selectedRole !== "admin");
  document.querySelectorAll(".driver-field").forEach(field => field.hidden = selectedRole !== "driver");
}
document.querySelectorAll(".role-tab").forEach(button => button.addEventListener("click", () => {
  selectLoginRole(button.dataset.role);
}));
const requestedLoginRole = new URLSearchParams(window.location.search).get("role");
if (requestedLoginRole === "admin" || requestedLoginRole === "driver") {
  selectLoginRole(requestedLoginRole);
}

$("loginForm").addEventListener("submit", async event => {
  event.preventDefault();
  showMessage($("loginMessage"), "Signing in…");
  const payload = selectedRole === "admin"
    ? {role:"admin", username:$("username").value.trim(), password:$("password").value}
    : {role:"driver", driverId:$("driverId").value.trim(), pin:$("pin").value};
  try {
    const result = await api("/api/login", {method:"POST", body:JSON.stringify(payload)});
    $("loginPanel").hidden = true;
    $("logoutBtn").hidden = false;
    if (result.role === "admin") {
      $("adminPanel").hidden = false;
      await loadAdmin();
      setTimeout(() => { if (adminMap) adminMap.invalidateSize(); }, 150);
    } else {
      $("driverPanel").hidden = false;
      $("driverWelcome").textContent = result.name;
      await loadDriver();
      startDriverAssignmentPolling();
      setTimeout(() => { if (driverMap) driverMap.invalidateSize(); }, 150);
    }
  } catch (error) { showMessage($("loginMessage"), error.message, "error"); }
});

$("logoutBtn").addEventListener("click", async () => {
  try { await api("/api/logout", {method:"POST", body:"{}"}); } catch {}
  clearInterval(ambulanceRefreshTimer);
  clearInterval(driverAssignmentRefreshTimer);
  location.reload();
});

$("showAddForm").addEventListener("click", () => {closeEditForm(); $("addPanel").hidden = false; $("addPanel").scrollIntoView({behavior:"smooth",block:"center"});});
["closeAddForm","cancelAdd"].forEach(id => $(id).addEventListener("click", closeAddForm));
$("closeEditForm").addEventListener("click", closeEditForm);
$("cancelEdit").addEventListener("click", closeEditForm);
$("pickNewCoordinates").addEventListener("click", () => beginCoordinateSelection({kind:"new"}));
$("pickEditCoordinates").addEventListener("click", () => beginCoordinateSelection({kind:"edit"}));
$("editAmbulanceForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (!editingAmbulanceId) return;
  const hasActiveAssignment = adminActiveAssignments
    .some(assignment =>
      assignment.ambulanceId === editingAmbulanceId &&
      isActiveAssignment(assignment)
    );

  if (
    hasActiveAssignment &&
    $("editStatus").value.trim().toLowerCase() === "available"
  ) {
    showMessage(
      $("editMessage"),
      "This ambulance has an active emergency assignment. Complete or release the assignment before making it available.",
      "error"
    );
    return;
  }
  if (pendingAddressLookup) {
    showMessage($("editMessage"),"Wait for the selected location lookup to finish before saving.","error");
    return;
  }
  const payload = {
    vehicleNumber:$("editVehicleNumber").value.trim(),
    driverName:$("editDriverName").value.trim(),
    driverPhone:$("editDriverPhone").value.trim(),
    currentLocation:$("editCurrentLocation").value.trim(),
    latitude:$("editLatitude").value,
    longitude:$("editLongitude").value,
    status:$("editStatus").value
  };
  try {
    await api(`/api/ambulances/${editingAmbulanceId}`, {method:"PATCH",body:JSON.stringify(payload)});
    closeEditForm();
    showGlobal("Ambulance updated successfully.", "success");
    await loadAdmin();
  } catch(error) { showMessage($("editMessage"),error.message,"error"); }
});
$("ambulanceForm").addEventListener("submit", async event => {
  event.preventDefault();
  if (pendingAddressLookup) {
    showMessage($("ambulanceMessage"),"Wait for the selected location lookup to finish before saving.","error");
    return;
  }
  const payload = {
    vehicleNumber:$("vehicleNumber").value.trim(), driverName:$("driverName").value.trim(),
    driverPhone:$("driverPhone").value.trim(), currentLocation:$("currentLocation").value.trim(),
    driverId:$("driverIdNew").value.trim(), pin:$("driverPinNew").value,
    latitude:$("latitude").value, longitude:$("longitude").value
  };
  try {
    await api("/api/ambulances", {method:"POST",body:JSON.stringify(payload)});
    closeAddForm();
    $("ambulanceForm").reset();
    showGlobal("Ambulance registered successfully.", "success");
    await loadAdmin();
  } catch(error) { showMessage($("ambulanceMessage"),error.message,"error"); }
});

$("assignmentForm").addEventListener("submit", async event => {
  event.preventDefault();
  const payload = {emergencyId:$("emergencySelect").value, ambulanceId:$("ambulanceSelect").value};
  $("assignAmbulanceBtn").disabled=true;
  try {
    const result=await api("/api/assignments",{method:"POST",body:JSON.stringify(payload)});
    const assignmentId=result.assignment?.id;
    if(!assignmentId)throw new Error("Assignment was saved but the API did not return its assignment ID.");
    selectedAdminAssignmentId=assignmentId;
    showMessage($("assignmentMessage"),"Ambulance allocated. Loading its journey simulation.","success");
    selectedEmergencyId="";
    recommendationData=null;
    await loadAdmin(assignmentId);
    void runAdminJourneySimulation();
  } catch(error) {
    showMessage($("assignmentMessage"), error.message, "error");
  } finally {
    updateAssignButton();
  }
});
$("refreshBtn").addEventListener("click", loadAdmin);
$("emergencySelect").addEventListener("change", () => selectEmergency($("emergencySelect").value));
$("ambulanceSelect").addEventListener("change", renderSelectedRoute);
$("adminSimulationAssignment").addEventListener("change", () => selectAdminSimulationAssignment($("adminSimulationAssignment").value));
$("adminWatchSimulationBtn").addEventListener("click", runAdminJourneySimulation);
$("adminPauseSimulationBtn").addEventListener("click", pauseAdminJourneySimulation);
$("adminResumeSimulationBtn").addEventListener("click", resumeAdminJourneySimulation);
$("adminReplaySimulationBtn").addEventListener("click", runAdminJourneySimulation);
$("adminResetSimulationBtn").addEventListener("click", resetAdminJourneySimulation);
$("openHospitalNavigationBtn").addEventListener("click", () => {
  const assignment = adminAssignmentItems.get(selectedAdminAssignmentId);
  if (!assignment) {
    updateHospitalNavigationCta(null);
    return;
  }
  const destination = new URL("hospital-navigation.html", window.location.href);
  destination.searchParams.set("assignmentId", assignment.id);
  window.location.href = destination.href;
});
$("pickEmergencyCoordinates").addEventListener("click", () => {
  if(selectedEmergencyId)beginCoordinateSelection({kind:"emergency",id:selectedEmergencyId});
});

function showGlobal(text,type="") { $("globalMessage").textContent=text; $("globalMessage").className=`global-message ${type}`; }
async function loadAdmin(simulationAssignmentId = "") {
  const failures=[];
  try { initializeAdminMap(); }
  catch(error) { failures.push(`Map: ${error.message}`); }

  if (!ambulanceRefreshTimer) {
    ambulanceRefreshTimer = setInterval(loadAdmin, 30000);
  }

  const countsTask=api("/api/dashboard").then(counts=>{
    $("totalCount").textContent=counts.total;
    $("activeAssignmentCount").textContent=counts.activeAssignments;
    $("availableCount").textContent=counts.available;
    $("onDutyCount").textContent=counts.onDuty;
  }).catch(error=>{
    ["totalCount","activeAssignmentCount","availableCount","onDutyCount"].forEach(id=>$(id).textContent="—");
    failures.push(`Dashboard: ${error.message}`);
  });
  const ambulancesTask=api("/api/ambulances").then(ambulances=>{
    renderAmbulances(ambulances);
    renderAdminMap(ambulances);
  }).catch(error=>{
    $("ambulanceRows").innerHTML=`<tr><td colspan="5" class="empty" role="alert">Could not load ambulance records: ${escapeHtml(error.message)}</td></tr>`;
    $("ambulanceSelect").innerHTML='<option value="">Ambulance records unavailable</option>';
    failures.push(`Ambulances: ${error.message}`);
  });
  const hospitalsTask=api("/api/admin/hospitals?includeInactive=false").then(renderHospitalMarkers).catch(error=>{
    for(const entry of hospitalMarkers.values())adminMap?.removeLayer(entry.marker);
    hospitalMarkers.clear();
    failures.push(`Hospitals: ${error.message}`);
  });
  const dispatchTask=Promise.all([
    api("/emergency-reports").then(value=>({value}),error=>({error})),
    api("/api/assignments").then(value=>({value}),error=>({error}))
  ]).then(async ([emergenciesResult,assignmentsResult])=>{
    if(emergenciesResult.error){
      $("emergencySelect").innerHTML='<option value="">Could not load emergency reports</option>';
      $("incomingEmergencyReports").innerHTML=`<p class="empty" role="alert">Could not load emergency reports: ${escapeHtml(emergenciesResult.error.message)}</p>`;
      failures.push(`Emergency reports: ${emergenciesResult.error.message}`);
    }
    if(assignmentsResult.error){
      $("emergencySelect").innerHTML='<option value="">Could not load assignments</option>';
      $("adminSimulationAssignment").innerHTML='<option value="">Assignments unavailable</option>';
      $("adminSimulationMessage").textContent=`Could not load assignments: ${assignmentsResult.error.message}`;
      $("adminSimulationAssignmentDetails").hidden=true;
      adminActiveAssignments=[];
      clearAdminSimulationSelection();
      failures.push(`Assignments: ${assignmentsResult.error.message}`);
    }else{
      populateAdminSimulation(assignmentsResult.value);
    }
    if(!emergenciesResult.error&&!assignmentsResult.error){
      renderIncomingEmergencyReports(emergenciesResult.value,assignmentsResult.value);
      populateEmergencySelect(emergenciesResult.value,assignmentsResult.value);
      const selectedStillPending=Array.from($("emergencySelect").options)
        .some(option=>option.value===selectedEmergencyId);
      if(selectedStillPending)await selectEmergency(selectedEmergencyId);
      else if(selectedEmergencyId)await selectEmergency("");
    }
  }).catch(error=>failures.push(`Dispatch: ${error.message}`));
  await Promise.all([countsTask,ambulancesTask,hospitalsTask,dispatchTask]);
  if(simulationAssignmentId){
    if(adminAssignmentItems.has(simulationAssignmentId)){
      selectAdminSimulationAssignment(simulationAssignmentId);
    }else{
      showMessage($("assignmentMessage"),"Assignment was saved, but it could not be reloaded for simulation. Refresh the dashboard and try again.","error");
    }
  }

  if(failures.length){
    showGlobal(failures.join(" · "),"error");
    adminLoadHasError=true;
  }else if(adminLoadHasError){
    showGlobal("");
    adminLoadHasError=false;
  }
}
function renderAmbulances(items) {
  const rows=$("ambulanceRows");
  if(!items.length){rows.innerHTML='<tr><td colspan="5" class="empty">No ambulances registered yet. Use “Add Ambulance” to create your first record.</td></tr>';return;}
  rows.innerHTML=items.map(item=>{
    const inactive=item.active===false;
    const availabilityStatus=inactive?"Inactive":item.availabilityStatus||item.status||"Unknown";
    const statusClass=availabilityStatus==="Available"
      ?"available":availabilityStatus==="Maintenance"||availabilityStatus==="Inactive"
        ?"maintenance":"on-duty";
    const dutyStatus=inactive?"Out of Service":item.dutyStatus||"On Duty";
    const actions=inactive
      ?'<span class="subline">Inactive record</span>'
      :`<button class="row-action" data-edit="${escapeHtml(item.id)}" type="button">Edit</button><button class="row-action" data-toggle="${escapeHtml(item.id)}" data-status="${escapeHtml(item.status)}" type="button">${item.status==="Maintenance"?"Mark available":"Set maintenance"}</button>`;
    return `<tr>
      <td><span class="vehicle">${escapeHtml(item.vehicleNumber)}</span><span class="subline">${escapeHtml(item.ambulanceCode)}</span></td>
      <td>${escapeHtml(item.driverName)}<span class="subline">${escapeHtml(item.driverId)}</span></td>
      <td>${escapeHtml(item.currentLocation || "Location not entered")}</td>
      <td><span class="status status-${statusClass}">${escapeHtml(availabilityStatus)}</span><span class="subline">${escapeHtml(dutyStatus)}${item.assignmentStatus?` · ${escapeHtml(item.assignmentStatus)}`:""}</span></td>
      <td><div class="row-actions">${actions}</div></td>
    </tr>`;
  }).join("");
  rows.querySelectorAll("[data-edit]").forEach(button=>button.addEventListener("click",()=>{
    const item=items.find(record=>record.id===button.dataset.edit);
    if(item)openEditForm(item);
  }));
  rows.querySelectorAll("[data-toggle]").forEach(button =>
    button.addEventListener("click", async () => {
      const ambulanceId = button.dataset.toggle;

      const hasActiveAssignment = adminActiveAssignments
        .some(assignment =>
          assignment.ambulanceId === ambulanceId &&
          isActiveAssignment(assignment)
        );

      if (hasActiveAssignment) {
        showGlobal(
          "This ambulance has an active emergency assignment. Complete or release the assignment first.",
          "error"
        );
        return;
      }

      const next = button.dataset.status === "Maintenance" ? "Available" : "Maintenance";
      try {
        await api(`/api/ambulances/${ambulanceId}`, {
          method: "PATCH",
          body: JSON.stringify({status: next}),
        });
        await loadAdmin();
      } catch (error) {
        showGlobal(error.message, "error");
      }
    })
  );
}
function openEditForm(item) {
  closeAddForm();
  editingAmbulanceId=item.id;
  $("editVehicleNumber").value=item.vehicleNumber||"";
  $("editDriverName").value=item.driverName||"";
  $("editDriverPhone").value=item.driverPhone||"";
  $("editCurrentLocation").value=item.currentLocation||"";
  $("editLatitude").value=item.latitude??"";
  $("editLongitude").value=item.longitude??"";
  $("editStatus").value=item.assignmentStatus||item.status||"Available";
  $("addPanel").hidden=true;
  $("editPanel").hidden=false;
  showMessage($("editMessage"),"");
  $("editPanel").scrollIntoView({behavior:"smooth",block:"center"});
}
function closeEditForm() {
  cancelCoordinateSelection("edit");
  invalidateAddressLookup("edit");
  editingAmbulanceId=null;
  $("editAmbulanceForm").reset();
  $("editPanel").hidden=true;

  showMessage($("editMessage"),"");
}
function closeAddForm() {
  cancelCoordinateSelection("new");
  invalidateAddressLookup("new");
  $("addPanel").hidden=true;
  showMessage($("ambulanceMessage"),"");
}
function populateEmergencySelect(items,assigned) {
  const assignedIds=new Set(assigned.filter(isActiveAssignment).map(a=>a.emergencyId));
  const pending=uniqueById(items).filter(item=>isPending(item)&&!assignedIds.has(item.id));
  const current=selectedEmergencyId;
  $("emergencySelect").innerHTML='<option value="">Select a pending emergency</option>'+pending.map(item=>`<option value="${item.id}">${escapeHtml(item.emergencyType)} — ${escapeHtml(item.location)} (${escapeHtml(item.name)})</option>`).join("");
  if(!pending.length)$("emergencySelect").innerHTML='<option value="">No pending emergency reports</option>';
  $("emergencySelect").value=pending.some(item=>item.id===current)?current:"";
}
function isPending(item) {
  return String(item.status||"").trim().toLowerCase()==="pending";
}
function isActiveAssignment(item) {
  return !["completed","cancelled"].includes(String(item.status||"").trim().toLowerCase());
}
function uniqueById(items) {
  const seen=new Set();
  return items.filter(item=>{
    if(!item.id||seen.has(item.id))return false;
    seen.add(item.id);
    return true;
  });
}
function reportCoordinates(item) {
  const latitude=Number(item.latitude),longitude=Number(item.longitude);
  return item.latitude!==null&&item.latitude!==""&&item.longitude!==null&&item.longitude!==""&&
    Number.isFinite(latitude)&&Number.isFinite(longitude)&&isInDavanagere(latitude,longitude)
    ?[latitude,longitude]:null;
}
function renderIncomingEmergencyReports(items,assignments) {
  adminEmergencyItems=new Map(uniqueById(items).map(item=>[item.id,item]));
  const allReports=uniqueById(items);
  const activeEmergencyIds=new Set(assignments.filter(isActiveAssignment).map(item=>item.emergencyId));
  const activeReports=allReports
    .filter(item=>
      !["completed","cancelled"].includes(String(item.status||"").trim().toLowerCase())
      &&(isPending(item)||activeEmergencyIds.has(item.id))
    )
    .sort((left,right)=>{
      const leftTime=Date.parse(left.createdAt||"")||0;
      const rightTime=Date.parse(right.createdAt||"")||0;
      return rightTime-leftTime;
    });
  if(!activeReports.length){
    $("incomingEmergencyReports").innerHTML='<p class="empty">No pending or active emergency reports.</p>';
  }else{
    const visibleReports=showAllActiveEmergencyReports
      ?activeReports
      :activeReports.slice(0,2);
    const reportCards=visibleReports.map(item=>{
      const active=activeEmergencyIds.has(item.id);
      const status=isPending(item)?"Pending Allocation":String(item.status||"Unknown");
      const statusClass=isPending(item)?"status-available":active?"status-on-duty":"status-offline";
      const hasCoordinates=item.latitude!==null&&item.latitude!==undefined&&item.latitude!==""&&
        item.longitude!==null&&item.longitude!==undefined&&item.longitude!==""&&
        Number.isFinite(Number(item.latitude))&&Number.isFinite(Number(item.longitude));
      const location=hasCoordinates
        ?`${Number(item.latitude).toFixed(5)}, ${Number(item.longitude).toFixed(5)}`
        :"Coordinates not recorded";
      const canReview=isPending(item)&&!active;
      const action=canReview
        ?`<button class="outline-btn" type="button" data-review-emergency="${escapeHtml(item.id)}">Allocate Ambulance</button>`
        :`<button class="outline-btn" type="button" disabled>${active?"Already assigned":"Not pending"}</button>`;
      return `<article class="emergency-report-item">
        <div class="emergency-report-copy">
          <div class="emergency-report-heading"><strong>${escapeHtml(item.emergencyType||"Emergency")}</strong><span class="status ${statusClass}">${escapeHtml(status)}</span></div>
          <p><strong>Emergency ID:</strong> ${escapeHtml(item.id)}</p>
          <p><strong>Reporter:</strong> ${escapeHtml(item.name||"Not provided")} · <strong>Location:</strong> ${escapeHtml(item.location||"Not provided")}</p>
          <p><strong>Latitude and longitude:</strong> ${escapeHtml(location)}</p>
          <p><strong>Description:</strong> ${escapeHtml(item.description||"No description provided")}</p>
          <p><strong>Submitted:</strong> ${escapeHtml(formatTimestamp(item.createdAt))}</p>
        </div>
        ${action}
      </article>`;
    }).join("");
    const showMoreButton=activeReports.length>2
      ?`<button class="outline-btn emergency-reports-toggle" type="button" aria-expanded="${showAllActiveEmergencyReports}">${showAllActiveEmergencyReports?"Show Less":`Show More (${activeReports.length-2})`}</button>`
      :"";
    $("incomingEmergencyReports").innerHTML=reportCards+showMoreButton;
    $("incomingEmergencyReports").querySelectorAll("[data-review-emergency]").forEach(button=>{
      button.addEventListener("click",()=>{
        $("emergencySelect").value=button.dataset.reviewEmergency;
        selectEmergency(button.dataset.reviewEmergency);
        $("assignmentForm").scrollIntoView({behavior:"smooth",block:"center"});
      });
    });
    const toggleButton=$("incomingEmergencyReports").querySelector(".emergency-reports-toggle");
    if(toggleButton){
      toggleButton.addEventListener("click",()=>{
        showAllActiveEmergencyReports=!showAllActiveEmergencyReports;
        renderIncomingEmergencyReports(items,assignments);
      });
    }
  }
  renderEmergencyMarkers(allReports.filter(isPending));
}
function formatTimestamp(value) {
  if(!value)return "Time not recorded";
  const date=new Date(value);
  return Number.isNaN(date.getTime())?String(value):date.toLocaleString();
}
function renderEmergencyMarkers(items) {
  if(!adminMap)return;
  for(const entry of emergencyMarkers.values())adminMap.removeLayer(entry.marker);
  emergencyMarkers.clear();
  items.forEach(item=>{
    const point=reportCoordinates(item);
    if(!point)return;
    const marker=L.circleMarker(point,{
      radius:item.id===selectedEmergencyId?10:7,
      color:"#b93f3b",
      weight:2,
      fillColor:"#ef7168",
      fillOpacity:.9
    }).addTo(adminMap).bindPopup(
      `<strong>${escapeHtml(item.emergencyType||"Emergency")}</strong><p>${escapeHtml(item.name||"Not provided")}</p><p>${escapeHtml(item.location||"Not provided")}</p>`
    );
    emergencyMarkers.set(item.id,{marker,point});
  });
  fitAdminMapToLocations();
}
function renderHospitalMarkers(items) {
  if(!window.L||!adminMap)return;
  for(const entry of hospitalMarkers.values())adminMap.removeLayer(entry.marker);
  hospitalMarkers.clear();
  (Array.isArray(items)?items:[]).forEach(item=>{
    if(item.active===false)return;
    const latitude=Number(item.latitude),longitude=Number(item.longitude);
    if(item.latitude===null||item.latitude===""||item.longitude===null||item.longitude==="")return;
    if(!Number.isFinite(latitude)||!Number.isFinite(longitude)||!isInDavanagere(latitude,longitude))return;
    const id=String(item.hospitalId||item.id||"");
    if(!id)return;
    const icon=L.divIcon({
      className:"hospital-marker-shell",
      html:'<span class="hospital-map-icon"><span>+</span></span>',
      iconSize:[36,36],
      iconAnchor:[18,33],
      popupAnchor:[0,-30],
    });
    const name=item.officialName||item.name||"Hospital";
    const marker=L.marker([latitude,longitude],{icon})
      .addTo(adminMap)
      .bindPopup(`<strong>${escapeHtml(name)}</strong><p>${escapeHtml(item.address||"Address not provided")}</p>`);
    hospitalMarkers.set(id,{marker,point:[latitude,longitude]});
  });
  fitAdminMapToLocations();
}
function formatMlPrediction(prediction) {
  if(!prediction||prediction.available!==true||!hasNumericValue(prediction.predictedTravelSeconds)){
    return "Unavailable — Demo model or route features unavailable.";
  }
  return formatDuration(prediction.predictedTravelSeconds);
}
function populateAdminSimulation(items) {
  const allActive = uniqueById(items).filter(isActiveAssignment);
  adminActiveAssignments=allActive;

  const active = selectedAdminAssignmentId
    ? allActive.filter(item => item.id === selectedAdminAssignmentId)
    : allActive;
  adminAssignmentItems=new Map(active.map(item=>[item.id,item]));
  const previouslySelected=selectedAdminAssignmentId;
  $("adminSimulationAssignment").innerHTML=
    '<option value="">Select an active assignment</option>'+
    active.map(item=>`<option value="${escapeHtml(item.id)}">${escapeHtml(item.vehicleNumber||"Ambulance")} · ${escapeHtml(item.emergencyType||"Emergency")} · ${escapeHtml(item.pickupLocation||"Location not provided")} · ${escapeHtml(item.status||"Unknown")}</option>`).join("");
  if(!active.length){
    $("adminSimulationAssignment").innerHTML='<option value="">No active assignments</option>';
    clearAdminSimulationSelection();
    $("adminSimulationMessage").textContent="No emergency is currently assigned. Assign an ambulance to a pending emergency before starting the simulation.";
  }else if(active.some(item=>item.id===previouslySelected)){
    selectAdminSimulationAssignment(previouslySelected);
  }else if(active.some(item=>
    item.pickupSource==="admin-simulation"
    &&item.pickupSimulationId
    &&["en route","arrived"].includes(String(item.status||"").trim().toLowerCase())
  )){
    const resumable=active.find(item=>
      item.pickupSource==="admin-simulation"
      &&item.pickupSimulationId
      &&["en route","arrived"].includes(String(item.status||"").trim().toLowerCase())
    );
    selectAdminSimulationAssignment(resumable.id);
    void runAdminJourneySimulation();
  }else{
    clearAdminSimulationSelection();
    $("adminSimulationMessage").textContent="Select an active assignment to review its Demo Simulation.";
  }
}
function clearAdminSimulationSelection() {
  cancelArrivalSimulation();
  if(adminSimulationRouteLayer&&adminMap)adminMap.removeLayer(adminSimulationRouteLayer);
  if(adminSimulationEmergencyMarker&&adminMap)adminMap.removeLayer(adminSimulationEmergencyMarker);
  if(adminSimulationAmbulanceMarker&&adminMap)adminMap.removeLayer(adminSimulationAmbulanceMarker);
  if(adminSimulationFleetMarker&&adminMap&&!adminMap.hasLayer(adminSimulationFleetMarker)){
    adminSimulationFleetMarker.addTo(adminMap);
  }
  adminSimulationRouteLayer=null;
  adminSimulationEmergencyMarker=null;
  adminSimulationAmbulanceMarker=null;
  adminSimulationFleetMarker=null;
  selectedAdminAssignmentId="";
  $("adminSimulationAssignment").value="";
  $("adminSimulationNotice").hidden=true;
  $("adminWatchSimulationBtn").disabled=true;
  $("adminWatchSimulationBtn").textContent="Watch Simulation";
  $("adminPauseSimulationBtn").disabled=true;
  $("adminResumeSimulationBtn").disabled=true;
  $("adminReplaySimulationBtn").disabled=true;
  $("adminResetSimulationBtn").disabled=true;
  $("adminSimulationAssignmentDetails").replaceChildren();
  $("adminSimulationAssignmentDetails").hidden=true;
  updateHospitalNavigationCta(null);
}
function updateHospitalNavigationCta(assignment) {
  $("openHospitalNavigationBtn").disabled=!assignment;
  $("hospitalNavigationHint").textContent=assignment
    ?`Ready to continue with ${assignment.vehicleNumber||"the selected ambulance"} · ${assignment.emergencyType||"Emergency"}.`
    :"Select an active assignment above to continue.";
}
function selectAdminSimulationAssignment(assignmentId) {
  clearAdminSimulationSelection();
  selectedAdminAssignmentId=assignmentId||"";
  $("adminSimulationAssignment").value=selectedAdminAssignmentId;
  const assignment=adminAssignmentItems.get(selectedAdminAssignmentId);
  updateHospitalNavigationCta(assignment);
  if(!assignment){
    $("adminSimulationAssignmentDetails").replaceChildren();
    $("adminSimulationAssignmentDetails").hidden=true;
    $("adminSimulationMessage").textContent=adminAssignmentItems.size
      ?"Select an active assignment, then choose Watch Simulation."
      :"No emergency is currently assigned. Assign an ambulance to a pending emergency before starting the simulation.";
    return;
  }
  $("adminSimulationAssignmentDetails").innerHTML=`
    <strong>${escapeHtml(assignment.vehicleNumber||"Assigned ambulance")}</strong>
    <span>Assignment: ${escapeHtml(assignment.id)} · Emergency: ${escapeHtml(assignment.emergencyId)} · Ambulance: ${escapeHtml(assignment.ambulanceId)}</span>
    <span>Assignment status: <strong id="adminSimulationAssignmentStatus">${escapeHtml(assignment.status||"Unknown")}</strong></span>
    ${assignment.pickupSource==="admin-simulation"?'<span class="simulation-disclosure">Demo Simulation · progress is simulated, not a real driver action or live GPS.</span>':""}
    <span>Driver: ${escapeHtml(assignment.driverName||"Not provided")} (${escapeHtml(assignment.driverId||"ID unavailable")}) · ${escapeHtml(assignment.emergencyType||"Emergency")} · ${escapeHtml(assignment.pickupLocation||"Location not provided")}</span>
    <span>Emergency destination: ${escapeHtml(assignment.pickupLocation||"Location not provided")}</span>
    <span>Road distance: ${escapeHtml(hasNumericValue(assignment.roadDistanceMeters)?`${(Number(assignment.roadDistanceMeters)/1000).toFixed(1)} km`:"Unavailable")}</span>
    <span>OSRM estimated travel time: ${escapeHtml(hasNumericValue(assignment.estimatedTravelSeconds)?formatDuration(assignment.estimatedTravelSeconds):"Unavailable")}</span>
    <span>ML Prediction: ${escapeHtml(formatMlPrediction(assignment.demoMlTravelTimePrediction))}</span>
  `;
  $("adminSimulationAssignmentDetails").hidden=false;
  if(!adminMap||!window.L){
    $("adminSimulationMessage").textContent="The Leaflet map is unavailable. Reload the page before starting the simulation.";
    return;
  }

  const origin=[
    Number(assignment.ambulanceLatitude),
    Number(assignment.ambulanceLongitude),
  ];
  const destination=[
    Number(assignment.emergencyLatitude),
    Number(assignment.emergencyLongitude),
  ];
  const hasOrigin=hasNumericValue(assignment.ambulanceLatitude)
    &&hasNumericValue(assignment.ambulanceLongitude)
    &&isInDavanagere(...origin);
  const hasDestination=hasNumericValue(assignment.emergencyLatitude)
    &&hasNumericValue(assignment.emergencyLongitude)
    &&isInDavanagere(...destination);

  if(hasOrigin){
    const fleetEntry=ambulanceMarkers.get(assignment.ambulanceId);
    if(fleetEntry&&adminMap.hasLayer(fleetEntry.marker)){
      adminSimulationFleetMarker=fleetEntry.marker;
      adminMap.removeLayer(fleetEntry.marker);
    }
    adminSimulationAmbulanceMarker=L.marker(origin,{icon:driverAmbulanceIcon(false)})
      .addTo(adminMap)
      .bindPopup(`Ambulance start: ${escapeHtml(assignment.vehicleNumber||"Ambulance")}`);
  }
  if(hasDestination){
    adminSimulationEmergencyMarker=L.circleMarker(destination,{
      radius:10,color:"#b93f3b",weight:3,fillColor:"#ef7168",fillOpacity:.95,
    }).addTo(adminMap).bindPopup(
      `Emergency destination: ${escapeHtml(assignment.pickupLocation||"Location not provided")}`
    );
  }

  const route=assignmentRoutePoints(assignment);
  if(route){
    adminSimulationRouteLayer=L.polyline(route,{color:"#36c9f4",weight:6,opacity:.9}).addTo(adminMap);
    adminMap.fitBounds(adminSimulationRouteLayer.getBounds(),{padding:[35,35],maxZoom:16});
    const alreadyPickedUp=["picked up","patient picked up"].includes(
      String(assignment.status||"").trim().toLowerCase()
    );
    const simulationAlreadyStarted=assignment.pickupSource==="admin-simulation"
      &&Boolean(assignment.pickupSimulationId);
    const canStartSimulation=["assigned","accepted"].includes(
      String(assignment.status||"").trim().toLowerCase()
    );
    const canResumeSimulation=simulationAlreadyStarted
      &&["en route","arrived"].includes(String(assignment.status||"").trim().toLowerCase());
    $("adminWatchSimulationBtn").disabled=alreadyPickedUp
      ||(simulationAlreadyStarted&&!canResumeSimulation)
      ||(!simulationAlreadyStarted&&!canStartSimulation);
    $("adminWatchSimulationBtn").textContent=canResumeSimulation
      ?"Resume Demo Simulation":"Watch Simulation";
    $("adminReplaySimulationBtn").disabled=true;
    $("adminResetSimulationBtn").disabled=false;
    $("adminSimulationMessage").textContent=alreadyPickedUp
      ?"Demo Simulation pickup is saved. Open Hospital Navigation manually when ready."
      :canResumeSimulation
        ?`Demo Simulation is saved at ${assignment.status}. Resume the existing simulation without starting another one.`
        :simulationAlreadyStarted
          ?"Demo Simulation has already started for this assignment."
          :!canStartSimulation
            ?"The driver journey has already progressed; a new Demo Simulation will not replace it."
            :`${assignment.vehicleNumber} assigned to ${assignment.emergencyType||"emergency"}. Demo Simulation starts automatically after assignment.`;
  }else{
    const points=[...(hasOrigin?[origin]:[]),...(hasDestination?[destination]:[])];
    if(points.length)adminMap.fitBounds(L.latLngBounds(points),{padding:[35,35],maxZoom:15});
    $("adminSimulationMessage").textContent="This assignment is active, but its saved road route or exact coordinates are missing. Refresh route data before starting the simulation.";
  }
}
function pauseAdminJourneySimulation() {
  if(!activeSimulationContext?.adminControls||activeSimulationContext.assignment.id!==selectedAdminAssignmentId)return;
  simulationPaused=true;
  $("adminPauseSimulationBtn").disabled=true;
  $("adminResumeSimulationBtn").disabled=false;
  $("adminSimulationMessage").textContent="Simulation paused.";
}
function resumeAdminJourneySimulation() {
  if(!activeSimulationContext?.adminControls||activeSimulationContext.assignment.id!==selectedAdminAssignmentId)return;
  simulationPaused=false;
  $("adminPauseSimulationBtn").disabled=false;
  $("adminResumeSimulationBtn").disabled=true;
  $("adminSimulationMessage").textContent="Simulation resumed.";
}
function resetAdminJourneySimulation() {
  const assignment=adminAssignmentItems.get(selectedAdminAssignmentId);
  const route=assignment&&assignmentRoutePoints(assignment);
  cancelArrivalSimulation();
  if(route&&adminSimulationAmbulanceMarker){
    adminSimulationAmbulanceMarker.setLatLng(route[0]);
    adminSimulationAmbulanceMarker.setIcon(driverAmbulanceIcon(false));
  }
  $("adminSimulationNotice").hidden=true;
  $("adminWatchSimulationBtn").textContent="Watch Simulation";
  $("adminWatchSimulationBtn").disabled=!route;
  $("adminPauseSimulationBtn").disabled=true;
  $("adminResumeSimulationBtn").disabled=true;
  $("adminReplaySimulationBtn").disabled=true;
  $("adminResetSimulationBtn").disabled=!route;
  $("adminSimulationMessage").textContent=route
    ?"Simulation reset to the saved ambulance location."
    :"A saved route and exact emergency coordinates are required for this visual simulation.";
}
function renderAdminMap(items) {
  if(!window.L||!adminMap)return;
  const activeItems=items.filter(item=>item.active!==false);
  adminAmbulanceItems=new Map(activeItems.map(item=>[item.id,item]));
  const activeIds=new Set(activeItems.map(item=>item.id));
  for(const id of ambulanceMarkers.keys()){
    if(!activeIds.has(id))removeAmbulanceMarker(id);
  }
  const issues=[];
  activeItems.forEach(item=>{
    const latitude=Number(item.latitude), longitude=Number(item.longitude);
    const hasCoordinates=item.latitude!==null&&item.latitude!==""&&item.longitude!==null&&item.longitude!=="";
    if(hasCoordinates&&Number.isFinite(latitude)&&Number.isFinite(longitude)){
      if(isInDavanagere(latitude,longitude)){
        addAmbulanceMarker(item,[latitude,longitude],"saved");
      }else{
        removeAmbulanceMarker(item.id);
        issues.push({item,message:"Saved coordinates are outside the Davanagere map area."});
      }
    }else{
      removeAmbulanceMarker(item.id);
      issues.push({item,message:"Saved latitude and longitude are missing."});
    }
  });
  renderMapLocationIssues(issues);
  fitAdminMapToLocations();
}
async function selectEmergency(id) {
  selectedEmergencyId=id||"";
  $("emergencySelect").value=selectedEmergencyId;
  const requestId=++recommendationRequest;
  recommendationData=null;
  renderAdminMap(Array.from(adminAmbulanceItems.values()));
  $("pickEmergencyCoordinates").hidden=true;
  $("ambulanceSelect").innerHTML='<option value="">Select an ambulance</option>';
  $("assignAmbulanceBtn").disabled=true;
  showMessage($("assignmentMessage"),"");
  clearSelectedRoute();
  renderEmergencyMarkers(Array.from(adminEmergencyItems.values()).filter(isPending));

  if(!selectedEmergencyId){
    $("allocationDetails").innerHTML="<p>Select a pending report to compare available ambulances by OSRM estimated road travel time.</p>";
    return;
  }
  const emergency=adminEmergencyItems.get(selectedEmergencyId);
  if(!emergency){
    $("allocationDetails").innerHTML="<p>This report is no longer available. Refresh the dashboard.</p>";
    return;
  }

  const point=reportCoordinates(emergency);
  $("pickEmergencyCoordinates").hidden=Boolean(point);
  $("allocationDetails").innerHTML=emergencySummary(emergency)+
    `<p class="route-message">${point?"Calculating OSRM road routes for available ambulances…":"Emergency coordinates are missing or outside Davanagere. Select the correct location on the map before comparing routes."}</p>`;

  try{
    const result=await api(`/api/emergency-reports/${encodeURIComponent(selectedEmergencyId)}/recommendation`);
    if(requestId!==recommendationRequest)return;
    recommendationData=result;
    renderAdminMap(Array.from(adminAmbulanceItems.values()));
    renderRecommendationCandidates(result);
    renderSelectedRoute();
  }catch(error){
    if(requestId!==recommendationRequest)return;
    $("allocationDetails").innerHTML=emergencySummary(emergency)+
      `<p class="route-message error">${escapeHtml(error.message)}</p>`;
    $("pickEmergencyCoordinates").hidden=Boolean(point);
    updateAssignButton();
  }
}
function emergencySummary(emergency) {
  return `<div class="selected-emergency-summary">
    <span class="eyebrow">SELECTED EMERGENCY</span>
    <h3>${escapeHtml(emergency.emergencyType||"Emergency")} · ${escapeHtml(emergency.name||"Reporter not provided")}</h3>
    <p><strong>Location:</strong> ${escapeHtml(emergency.location||"Not provided")}</p>
    <p><strong>Description:</strong> ${escapeHtml(emergency.description||"No description provided")}</p>
    <p><strong>Submitted:</strong> ${escapeHtml(formatTimestamp(emergency.createdAt))}</p>
  </div>`;
}
function renderRecommendationCandidates(result) {
  const candidates=[...(result.candidates||[])].sort((left,right)=>{
    const leftEta=hasNumericValue(left.estimatedTravelSeconds)?Number(left.estimatedTravelSeconds):Infinity;
    const rightEta=hasNumericValue(right.estimatedTravelSeconds)?Number(right.estimatedTravelSeconds):Infinity;
    return leftEta-rightEta;
  });
  const missingAmbulanceCoordinates=candidates.some(item=>
    item.routeError==="Saved ambulance coordinates are missing."
  );
  const recommended=candidates.find(item=>item.id===result.recommendedAmbulanceId);
  const options=candidates.map(item=>{
    const eta=item.estimatedTravelSeconds===null
      ? "Road ETA unavailable"
      : `${formatDuration(item.estimatedTravelSeconds)} road ETA${item.id===result.recommendedAmbulanceId?" · Recommended":""}`;
    return `<option value="${escapeHtml(item.id)}">${escapeHtml(item.vehicleNumber)} — ${escapeHtml(item.driverName)} · ${escapeHtml(eta)}</option>`;
  }).join("");
  $("ambulanceSelect").innerHTML =
    `<option value="">Choose an available ambulance</option>${options}`;
  $("ambulanceSelect").value = "";

  if(!candidates.length){
    $("allocationDetails").innerHTML=emergencySummary(result.emergency)+
      `<p class="route-message${result.emergencyLocationError?" error":""}">${escapeHtml(result.emergencyLocationError||"No available ambulances are currently eligible for this emergency.")}</p>`;
  }else if(!recommended){
    $("allocationDetails").innerHTML=emergencySummary(result.emergency)+
      `<p class="route-message error">${missingAmbulanceCoordinates
        ?"No ETA is shown because one or more available ambulances have no saved coordinates. Choose the correct location on the map and save the ambulance record."
        :"OSRM did not return a usable road route for any available ambulance. Review the saved locations and retry when routing is available."} Routing service: ${escapeHtml(result.routingService)}.</p>`;
  }else{
    $("allocationDetails").innerHTML=emergencySummary(result.emergency)+
      `<div class="recommended-banner"><span>RECOMMENDED – FASTEST ROUTE</span><strong>${escapeHtml(recommended.vehicleNumber)}</strong><span>Driver: ${escapeHtml(recommended.driverName)} · ${formatDuration(recommended.estimatedTravelSeconds)}</span></div>`;
  }
  updateAssignButton();
}
function renderSelectedRoute() {
  const candidate=(recommendationData?.candidates||[])
    .find(item=>item.id===$("ambulanceSelect").value);
  if(!candidate){
    clearSelectedRoute();
    updateAssignButton();
    return;
  }
  const emergency=recommendationData.emergency;
  const recommended=candidate.id===recommendationData.recommendedAmbulanceId;
  const routeDistance=candidate.roadDistanceMeters===null
    ?"Unavailable":`${(candidate.roadDistanceMeters/1000).toFixed(1)} km`;
  const eta=candidate.estimatedTravelSeconds===null
    ?"Unavailable":formatDuration(candidate.estimatedTravelSeconds);
  const directDistance=candidate.straightLineKm===null
    ?"Unavailable":`${candidate.straightLineKm.toFixed(2)} km`;
  $("allocationDetails").innerHTML=emergencySummary(emergency)+
    (recommended?`<div class="recommended-banner"><span>RECOMMENDED – FASTEST ROUTE</span><strong>${escapeHtml(candidate.vehicleNumber)}</strong><span>Driver: ${escapeHtml(candidate.driverName)}</span></div>`:"")+
    `<div class="candidate-details">
      <h3>${recommended?"Recommended ambulance":"Selected ambulance"}: ${escapeHtml(candidate.vehicleNumber)}</h3>
      <p><strong>Driver:</strong> ${escapeHtml(candidate.driverName)}</p>
      <p><strong>Ambulance location:</strong> ${escapeHtml(candidate.currentLocation||"Not provided")}</p>
      <p><strong>Straight-line distance:</strong> ${escapeHtml(directDistance)}</p>
      <p><strong>Road distance:</strong> ${escapeHtml(routeDistance)}</p>
      <p><strong>OSRM estimated travel time:</strong> ${escapeHtml(eta)}</p>
      <p><strong>ML Prediction:</strong> ${escapeHtml(formatMlPrediction(candidate.demoMlTravelTimePrediction))}</p>
      <p><strong>Route service:</strong> OSRM (Open Source Routing Machine)</p>
      ${candidate.routeError?`<p class="route-message error">${escapeHtml(candidate.routeError)}</p>`:""}
    </div>`;

  clearSelectedRoute();
  const emergencyPoint=reportCoordinates(emergency);
  if(emergencyPoint&&window.L&&adminMap){
    emergencyLocationMarker=L.circleMarker(emergencyPoint,{radius:10,color:"#b93f3b",weight:3,fillColor:"#ef7168",fillOpacity:.95})
      .addTo(adminMap).bindPopup(`<strong>Emergency · ${escapeHtml(emergency.emergencyType||"")}</strong><p>${escapeHtml(emergency.location||"")}</p>`);
  }
  const ambulancePoint=candidate.latitude!==null&&candidate.longitude!==null
    ?[Number(candidate.latitude),Number(candidate.longitude)]:null;
  if(window.L&&adminMap&&ambulancePoint&&isInDavanagere(...ambulancePoint)){
    const vehicle=adminAmbulanceItems.get(candidate.id);
    if(vehicle)addAmbulanceMarker(vehicle,ambulancePoint,"saved");
    const marker=ambulanceMarkers.get(candidate.id);
    if(marker)marker.marker.setZIndexOffset(recommended?1000:500);
  }
  if(window.L&&adminMap&&candidate.route?.length){
    const points=candidate.route.map(([longitude,latitude])=>[latitude,longitude]);
    selectedRouteLayer=L.polyline(points,{color:recommended?"#34d399":"#36c9f4",weight:6,opacity:.9}).addTo(adminMap);
    adminMap.fitBounds(selectedRouteLayer.getBounds(),{padding:[35,35],maxZoom:16});
  }else if(window.L&&adminMap&&emergencyPoint){
    adminMap.setView(emergencyPoint,15);
  }
  updateAssignButton();
}
function clearSelectedRoute() {
  if(selectedRouteLayer&&adminMap)adminMap.removeLayer(selectedRouteLayer);
  if(emergencyLocationMarker&&adminMap)adminMap.removeLayer(emergencyLocationMarker);
  selectedRouteLayer=null;
  emergencyLocationMarker=null;
}
function updateAssignButton() {
  const report = adminEmergencyItems.get(selectedEmergencyId);
  const hasLocation = Boolean(report && reportCoordinates(report));

  const selectedCandidate = (recommendationData?.candidates || [])
    .find(item => item.id === $("ambulanceSelect").value);

  const hasUsableRoute = Boolean(
    selectedCandidate &&
    Array.isArray(selectedCandidate.route) &&
    selectedCandidate.route.length > 1 &&
    hasNumericValue(selectedCandidate.roadDistanceMeters) &&
    hasNumericValue(selectedCandidate.estimatedTravelSeconds)
  );

  $("assignAmbulanceBtn").disabled = !(
    hasLocation &&
    hasUsableRoute &&
    $("emergencySelect").value
  );
}
function formatDuration(seconds) {
  if(!hasNumericValue(seconds))return "Unavailable";
  const minutes=Math.max(1,Math.round(Number(seconds)/60));
  return minutes<60?`${minutes} min`:`${Math.floor(minutes/60)} hr ${minutes%60} min`;
}
function hasNumericValue(value) {
  return value!==null&&value!==undefined&&value!==""&&Number.isFinite(Number(value));
}
function initializeAdminMap() {
  if(!window.L)throw new Error("Leaflet did not load. Check the Leaflet script connection and reload.");
  if(adminMap){
    adminMap.invalidateSize();
    return;
  }
  adminMap=L.map("map",{maxBounds:DAVANAGERE_BOUNDS,maxBoundsViscosity:1,minZoom:12,maxZoom:19}).setView(DAVANAGERE_CENTER,14);
  const tiles=L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",{
    attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
    minZoom:12,maxZoom:19
  });
  tiles.on("tileerror",()=>{
    if(mapTilesFailed)return;
    mapTilesFailed=true;
    showGlobal("OpenStreetMap tiles could not be loaded. Check the network connection.","error");
  });
  tiles.addTo(adminMap);
  adminMap.on("click",handleAdminMapClick);
  setTimeout(()=>adminMap.invalidateSize(),150);
}
function addAmbulanceMarker(item,point,source) {
  if(!isInDavanagere(point[0],point[1]))return;
  const recommended=recommendationData?.recommendedAmbulanceId===item.id;
  const icon=L.divIcon({
    className:`ambulance-map-icon${recommended?" recommended-ambulance-map-icon":""}`,
    html:'<svg viewBox="0 0 24 24" role="img" aria-label="Ambulance"><path fill="#d94b48" d="M3 6h11a2 2 0 0 1 2 2v1h2.2a2 2 0 0 1 1.6.8l1.8 2.4a2 2 0 0 1 .4 1.2V17h-2.1a3 3 0 0 0-5.8 0H9.9a3 3 0 0 0-5.8 0H2V8a2 2 0 0 1 1-2Zm13 5v3h5l-1.6-2.3a1 1 0 0 0-.8-.4H16Zm-7-3v2H7v2h2v2h2v-2h2v-2h-2V8H9ZM7 18.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Zm10 0a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Z"/></svg>',
    iconSize:[38,38],iconAnchor:[19,19],popupAnchor:[0,-19],title:"Ambulance"
  });
  const positionLabel="Saved coordinates";
  const popup=`<div class="ambulance-popup"><strong>${escapeHtml(item.vehicleNumber)}</strong><p>Driver: ${escapeHtml(item.driverName||"Not provided")}</p><p>Location: ${escapeHtml(item.currentLocation||"Not provided")}</p><p>Status: ${escapeHtml(item.status||"Unknown")}</p><p>${positionLabel}</p></div>`;
  const existing=ambulanceMarkers.get(item.id);
  if(existing){
    existing.marker.setIcon(icon);
    existing.marker.setLatLng(point);
    existing.marker.setPopupContent(popup);
    existing.point=point;
    existing.source=source;
    return;
  }
  const marker=L.marker(point,{icon}).addTo(adminMap).bindPopup(popup);
  ambulanceMarkers.set(item.id,{marker,point,source});
}
function removeAmbulanceMarker(id) {
  const existing=ambulanceMarkers.get(id);
  if(!existing)return;
  adminMap.removeLayer(existing.marker);
  ambulanceMarkers.delete(id);
}
function fitAdminMapToLocations() {
  const points=[
    ...Array.from(ambulanceMarkers.values(),entry=>entry.point),
    ...Array.from(emergencyMarkers.values(),entry=>entry.point),
    ...Array.from(hospitalMarkers.values(),entry=>entry.point),
  ];
  const signature=[
    ...Array.from(ambulanceMarkers.entries())
    .map(([id,entry])=>`${id}:${entry.point[0].toFixed(6)},${entry.point[1].toFixed(6)}`)
    .sort(),
    ...Array.from(emergencyMarkers.entries())
      .map(([id,entry])=>`emergency:${id}:${entry.point[0].toFixed(6)},${entry.point[1].toFixed(6)}`)
      .sort(),
    ...Array.from(hospitalMarkers.entries())
      .map(([id,entry])=>`hospital:${id}:${entry.point[0].toFixed(6)},${entry.point[1].toFixed(6)}`)
      .sort()
  ].join("|");
  if(signature===lastFittedMarkers)return;
  lastFittedMarkers=signature;
  if(!points.length){
    adminMap.setView(DAVANAGERE_CENTER,14);
  }else if(points.length===1){
    adminMap.setView(points[0],15);
  }else{
    adminMap.fitBounds(L.latLngBounds(points),{padding:[28,28],maxZoom:15});
  }
}
function renderMapLocationIssues(issues) {
  const container=$("mapLocationIssues");
  if(!issues.length){
    container.innerHTML="<p>All registered ambulance locations are shown on the map.</p>";
    return;
  }
  container.innerHTML=`<strong>Locations needing attention (${issues.length})</strong><ul class="map-location-list">${issues.map(({item,message})=>`
    <li><div class="map-location-details"><strong>${escapeHtml(item.vehicleNumber)}</strong><span>${escapeHtml(item.currentLocation||"Location not entered")} · ${escapeHtml(message)}</span></div><button class="outline-btn" type="button" data-map-location="${escapeHtml(item.id)}">Choose on map</button></li>`
  ).join("")}</ul>`;
  container.querySelectorAll("[data-map-location]").forEach(button=>button.addEventListener("click",()=>{
    const item=adminAmbulanceItems.get(button.dataset.mapLocation);
    if(!item)return;
    openEditForm(item);
    beginCoordinateSelection({kind:"edit"});
  }));
}
function beginCoordinateSelection(selection) {
  if(!adminMap){showGlobal("The ambulance map is not ready yet.","error");return;}
  coordinateSelection=selection;
  $("map").classList.add("map-picking");
  showGlobal(selection.kind==="emergency"
    ?"Click the emergency’s correct position on the Davanagere map to save its coordinates."
    :"Click the ambulance’s position on the Davanagere map to set its coordinates.");
  $("map").scrollIntoView({behavior:"smooth",block:"center"});
}
async function handleAdminMapClick(event) {
  if(!coordinateSelection)return;
  const {lat,lng}=event.latlng;
  if(!isInDavanagere(lat,lng)){
    showGlobal("Choose a point within the Davanagere map area.","error");
    return;
  }
  const selection=coordinateSelection;
  coordinateSelection=null;
  $("map").classList.remove("map-picking");
  showGlobal("");
  const latitude=lat.toString(),longitude=lng.toString();
  if(selection.kind==="emergency"){
    try{
      await api(`/api/emergency-reports/${encodeURIComponent(selection.id)}/location`,{
        method:"PATCH",
        body:JSON.stringify({latitude,longitude})
      });
      showGlobal("Emergency coordinates saved.","success");
      await loadAdmin();
    }catch(error){
      showGlobal(`Could not save emergency location: ${error.message}`,"error");
    }
    return;
  }
  const isNew=selection.kind==="new";
  const latitudeInput=$(isNew?"latitude":"editLatitude");
  const longitudeInput=$(isNew?"longitude":"editLongitude");
  const locationInput=$(isNew?"currentLocation":"editCurrentLocation");
  const messageElement=$(isNew?"ambulanceMessage":"editMessage");
  const saveButton=$(isNew?"saveAmbulanceBtn":"saveEditAmbulanceBtn");
  latitudeInput.value=latitude;
  longitudeInput.value=longitude;
  locationInput.value="";
  pendingAddressLookup=selection.kind;
  saveButton.disabled=true;
  showMessage(messageElement,"Coordinates selected. Looking up the new address…");
  const lookupVersion=++locationLookupVersion;
  try{
    const address=await reverseGeocodeLocation(lat,lng);
    if(lookupVersion!==locationLookupVersion)return;
    if(address){
      locationInput.value=address;
      showMessage(messageElement,"Address found. Save the form to apply this location.");
    }else{
      showMessage(messageElement,isNew
        ?"Address lookup returned no result. The selected coordinates are kept; enter an address manually before registering."
        :"Address lookup returned no result. The previous address remains saved; the selected coordinates are kept. Enter a replacement address before saving.","error");
    }
  }catch(error){
    if(lookupVersion!==locationLookupVersion)return;
    const recoveryMessage=isNew
      ?"The selected coordinates are kept; enter an address manually before registering."
      :"The previous address remains saved; the selected coordinates are kept. Enter a replacement address before saving.";
    showMessage(messageElement,`Address lookup failed: ${error.message}. ${recoveryMessage}`,"error");
  }finally{
    if(lookupVersion===locationLookupVersion){
      pendingAddressLookup=null;
      saveButton.disabled=false;
    }
  }
}
function cancelCoordinateSelection(kind) {
  if(coordinateSelection&&coordinateSelection.kind===kind){
    coordinateSelection=null;
    $("map").classList.remove("map-picking");
    showGlobal("");
  }
}
function invalidateAddressLookup(kind) {
  if(pendingAddressLookup!==kind)return;
  locationLookupVersion++;
  pendingAddressLookup=null;
  $(kind==="new"?"saveAmbulanceBtn":"saveEditAmbulanceBtn").disabled=false;
}
function isInDavanagere(latitude,longitude) {
  return latitude>=DAVANAGERE_BOUNDS[0][0]&&latitude<=DAVANAGERE_BOUNDS[1][0]&&
    longitude>=DAVANAGERE_BOUNDS[0][1]&&longitude<=DAVANAGERE_BOUNDS[1][1];
}
function reverseGeocodeLocation(latitude,longitude) {
  const key=`${latitude},${longitude}`;
  if(!reverseGeocodeCache.has(key)){
    const result=geocodeQueue.then(async()=>{
      const wait=Math.max(0,1000-(Date.now()-lastGeocodeAt));
      if(wait)await new Promise(resolve=>setTimeout(resolve,wait));
      lastGeocodeAt=Date.now();
      const params=new URLSearchParams({
        format:"jsonv2",
        lat:String(latitude),
        lon:String(longitude),
        zoom:"18",
        addressdetails:"1"
      });
      const response=await fetch(`https://nominatim.openstreetmap.org/reverse?${params}`,{
        referrer:window.location.href,
        referrerPolicy:"strict-origin-when-cross-origin"
      });
      if(!response.ok)throw new Error(`Address lookup failed (${response.status})`);
      const result=await response.json();
      return typeof result.display_name==="string"&&result.display_name.trim()
        ?result.display_name.trim():null;
    });
    reverseGeocodeCache.set(key,result);
    result.catch(()=>{
      if(reverseGeocodeCache.get(key)===result)reverseGeocodeCache.delete(key);
    });
    geocodeQueue=result.catch(()=>{});
  }
  return reverseGeocodeCache.get(key);
}
function loadDriverMap(assignment) {
  if(!window.L)return;
  if(!driverMap){
    driverMap=L.map("driverMap",{maxBounds:DAVANAGERE_BOUNDS,maxBoundsViscosity:1,minZoom:12,maxZoom:19}).setView(DAVANAGERE_CENTER,14);
    L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png",{
      attribution:'&copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors',
      minZoom:12,maxZoom:19
    }).addTo(driverMap);
  }
  if(driverAssignmentMarker){driverMap.removeLayer(driverAssignmentMarker);driverAssignmentMarker=null;}
  if(driverAmbulanceMarker){driverMap.removeLayer(driverAmbulanceMarker);driverAmbulanceMarker=null;}
  if(driverRouteLayer){driverMap.removeLayer(driverRouteLayer);driverRouteLayer=null;}
  if(driverHospitalRouteLayer){driverMap.removeLayer(driverHospitalRouteLayer);driverHospitalRouteLayer=null;}
  if(driverHospitalMarker){driverMap.removeLayer(driverHospitalMarker);driverHospitalMarker=null;}
  if(!assignment)return;

  const emergencyPoint=Number.isFinite(Number(assignment.emergencyLatitude))&&
    Number.isFinite(Number(assignment.emergencyLongitude))
    ?[Number(assignment.emergencyLatitude),Number(assignment.emergencyLongitude)]:null;
  const ambulancePoint=Number.isFinite(Number(assignment.ambulanceLatitude))&&
    Number.isFinite(Number(assignment.ambulanceLongitude))
    ?[Number(assignment.ambulanceLatitude),Number(assignment.ambulanceLongitude)]:null;
  const points=[];
  const mapPoints=[];
  if(emergencyPoint&&isInDavanagere(...emergencyPoint)){
    points.push(emergencyPoint);
    mapPoints.push(emergencyPoint);
    driverAssignmentMarker=L.circleMarker(emergencyPoint,{radius:9,color:"#b93f3b",weight:3,fillColor:"#ef7168",fillOpacity:.95})
      .addTo(driverMap).bindPopup(`Emergency: ${escapeHtml(assignment.pickupLocation||"Location not provided")}`).openPopup();
  }
  if(ambulancePoint&&isInDavanagere(...ambulancePoint)){
    points.push(ambulancePoint);
    mapPoints.push(ambulancePoint);
    const ambulanceDisplayPoint=hasConfirmedPickupArrival(assignment)&&emergencyPoint
      ?emergencyPoint:ambulancePoint;
    driverAmbulanceMarker=L.marker(ambulanceDisplayPoint,{icon:driverAmbulanceIcon(false)}).addTo(driverMap)
      .bindPopup(`${hasConfirmedPickupArrival(assignment)?"Ambulance at emergency pickup":"Ambulance location"}: ${escapeHtml(assignment.vehicleNumber)}`);
  }
  const routePoints=assignmentRoutePoints(assignment);
  if(routePoints){
    driverRouteLayer=L.polyline(routePoints,{color:"#36c9f4",weight:6,opacity:.9}).addTo(driverMap);
    mapPoints.push(...routePoints);
  }
  const hospitalRoutePoints=assignmentHospitalRoutePoints(assignment);
  if(hospitalRoutePoints){
    driverHospitalRouteLayer=L.polyline(hospitalRoutePoints,{color:"#34d399",weight:6,opacity:.92})
      .addTo(driverMap).bindPopup("Saved OSRM route from pickup to assigned hospital");
    mapPoints.push(...hospitalRoutePoints);
  }
  const destination=assignment.destinationHospital;
  if(destination&&hasNumericValue(destination.latitude)&&hasNumericValue(destination.longitude)){
    const hospitalPoint=[Number(destination.latitude),Number(destination.longitude)];
    if(isInDavanagere(...hospitalPoint)){
      const hospitalIcon=L.divIcon({
        className:"hospital-marker-shell",
        html:'<span class="hospital-map-icon"><span>+</span></span>',
        iconSize:[36,36],
        iconAnchor:[18,33],
        popupAnchor:[0,-30],
      });
      driverHospitalMarker=L.marker(hospitalPoint,{icon:hospitalIcon})
        .addTo(driverMap).bindPopup(`Assigned hospital: ${escapeHtml(destination.officialName||destination.name||"Hospital")}`);
      mapPoints.push(hospitalPoint);
    }
  }
  if(mapPoints.length>1){
    driverMap.fitBounds(L.latLngBounds(mapPoints),{padding:[35,35],maxZoom:16});
  }else if(mapPoints.length){
    driverMap.setView(mapPoints[0],15);
  }else{
    showMessage($("driverMessage"),"Saved emergency or ambulance coordinates are unavailable; no route can be shown.","error");
  }
}
function assignmentRoutePoints(assignment) {
  if(!assignment||!window.L)return null;
  const start=[Number(assignment.ambulanceLatitude),Number(assignment.ambulanceLongitude)];
  const destination=[Number(assignment.emergencyLatitude),Number(assignment.emergencyLongitude)];
  if(
    !hasNumericValue(assignment.ambulanceLatitude)
    || !hasNumericValue(assignment.ambulanceLongitude)
    || !hasNumericValue(assignment.emergencyLatitude)
    || !hasNumericValue(assignment.emergencyLongitude)
    || !isInDavanagere(...start)
    || !isInDavanagere(...destination)
    || !Array.isArray(assignment.route)
    || !assignment.route.length
  )return null;

  const savedRoutePoints=[];
  assignment.route.forEach(coordinate=>{
    if(!Array.isArray(coordinate)||coordinate.length<2)return;
    const point=[Number(coordinate[1]),Number(coordinate[0])];
    if(
      Number.isFinite(point[0])&&Number.isFinite(point[1])
      && Math.abs(point[0])<=90&&Math.abs(point[1])<=180
    )savedRoutePoints.push(point);
  });
  if(!savedRoutePoints.length)return null;
  const routePoints=[start,...savedRoutePoints,destination];
  const uniquePoints=routePoints.filter((point,index)=>{
    if(index===0)return true;
    return L.latLng(routePoints[index-1]).distanceTo(L.latLng(point))>0.5;
  });
  return uniquePoints.length>1?uniquePoints:null;
}
function assignmentHospitalRoutePoints(assignment) {
  const hospital=assignment?.destinationHospital;
  const route=assignment?.hospitalRoute;
  if(
    !hospital
    || !Array.isArray(route?.geometry)
    || !hasNumericValue(assignment.emergencyLatitude)
    || !hasNumericValue(assignment.emergencyLongitude)
    || !hasNumericValue(hospital.latitude)
    || !hasNumericValue(hospital.longitude)
  )return null;

  const pickup=[Number(assignment.emergencyLatitude),Number(assignment.emergencyLongitude)];
  const destination=[Number(hospital.latitude),Number(hospital.longitude)];
  const geometry=route.geometry.flatMap(coordinate=>{
    if(!Array.isArray(coordinate)||coordinate.length<2)return [];
    const point=[Number(coordinate[1]),Number(coordinate[0])];
    return Number.isFinite(point[0])&&Number.isFinite(point[1])
      &&isInDavanagere(...point)?[point]:[];
  });
  if(!isInDavanagere(...pickup)||!isInDavanagere(...destination)||geometry.length<2)return null;
  return [pickup,...geometry,destination];
}
function driverAmbulanceIcon(patientPickedUp) {
  return L.divIcon({
    className:`driver-ambulance-icon${patientPickedUp?" patient-onboard":""}`,
    html:`<svg viewBox="0 0 24 24" role="img" aria-label="Ambulance"><path fill="#d94b48" d="M3 6h11a2 2 0 0 1 2 2v1h2.2a2 2 0 0 1 1.6.8l1.8 2.4a2 2 0 0 1 .4 1.2V17h-2.1a3 3 0 0 0-5.8 0H9.9a3 3 0 0 0-5.8 0H2V8a2 2 0 0 1 1-2Zm13 5v3h5l-1.6-2.3a1 1 0 0 0-.8-.4H16Zm-7-3v2H7v2h2v2h2v-2h2v-2h-2V8H9ZM7 18.5a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Zm10 0a1.5 1.5 0 1 1 0-3 1.5 1.5 0 0 1 0 3Z"/></svg>${patientPickedUp?'<span class="patient-onboard-badge" aria-label="Patient picked up">✓</span>':""}`,
    iconSize:[42,42],
    iconAnchor:[21,21],
    popupAnchor:[0,-20]
  });
}
async function loadDriver() {
  cancelArrivalSimulation();
  try {
    currentDriverAssignment=await api("/api/driver/assignment");
    if(!currentDriverAssignment){
      $("driverAssignmentTitle").textContent="No active assignment";
      $("driverAssignmentDetails").innerHTML="<p>You do not have an active emergency assignment right now.</p>";
      $("updateDutyBtn").disabled=true;
      $("arrivalSimulationBtn").disabled=true;
      $("driverStatus").disabled=false;
      $("arrivalSimulationMessage").textContent="Your assigned emergency will appear here when one is available.";
      loadDriverMap(null);
      return;
    }
    const a=currentDriverAssignment;
    $("driverAssignmentTitle").textContent=a.vehicleNumber;
    const roadDistance=!hasNumericValue(a.roadDistanceMeters)
      ?"Unavailable":`${(a.roadDistanceMeters/1000).toFixed(1)} km`;
    const arrival=!hasNumericValue(a.estimatedTravelSeconds)
      ?"Unavailable":formatEstimatedArrival(a.estimatedTravelSeconds);
    const destination=a.destinationHospital;
    const hospitalRoute=a.hospitalRoute;
    const hospitalName=destination?.officialName||destination?.name;
    const hospitalDistance=hasNumericValue(hospitalRoute?.distanceMeters)
      ?`${(Number(hospitalRoute.distanceMeters)/1000).toFixed(1)} km`
      :"Unavailable";
    const hospitalEta=hasNumericValue(hospitalRoute?.durationSeconds)
      ?formatDuration(hospitalRoute.durationSeconds)
      :"Not confirmed";
    const simulationDisclosure=a.pickupSource==="admin-simulation"
      ?'<p class="simulation-disclosure">Demo Simulation · status changes are simulated, not real driver actions or live GPS.</p>'
      :"";
    $("driverAssignmentDetails").innerHTML=`<p><strong>Emergency:</strong> ${escapeHtml(a.emergencyType)}</p><p><strong>Reported by:</strong> ${escapeHtml(a.emergencyName)}</p><p><strong>Emergency location:</strong> ${escapeHtml(a.pickupLocation)}</p><p><strong>Pickup road distance:</strong> ${escapeHtml(roadDistance)}</p><p><strong>OSRM pickup ETA:</strong> ${escapeHtml(hasNumericValue(a.estimatedTravelSeconds)?formatDuration(a.estimatedTravelSeconds):"Unavailable")}</p><p><strong>OSRM estimated pickup arrival:</strong> ${escapeHtml(arrival)}</p><p><strong>ML Prediction:</strong> ${escapeHtml(formatMlPrediction(a.demoMlTravelTimePrediction))}</p><p><strong>Assigned hospital:</strong> ${escapeHtml(hospitalName||"Not assigned")}</p><p><strong>Hospital OSRM route:</strong> ${escapeHtml(hospitalDistance)} · ${escapeHtml(hospitalEta)}</p><p><strong>Current status:</strong> <span id="driverCurrentStatus">${escapeHtml(a.status)}</span></p>${simulationDisclosure}${a.routeError?`<p class="route-message error">${escapeHtml(a.routeError)}</p>`:""}`;
    $("driverStatus").value=a.status==="Assigned"?"Accepted":
      a.status==="On the Way"?"En Route":
      a.status==="Reached Location"?"Arrived":
      a.status==="Patient Picked Up"?"Picked Up":a.status;
    const arrivedStatusOption=$("driverStatus").querySelector('option[value="Arrived"]');
    arrivedStatusOption.disabled=!a.enRouteAt;
    const arrivalConfirmed=hasConfirmedPickupArrival(a);
    const pickedUpOption=$("driverStatus").querySelector('option[value="Picked Up"]');
    pickedUpOption.disabled=!arrivalConfirmed||["Picked Up","Patient Picked Up"].includes(a.status);
    $("driverStatus").disabled=a.pickupSource==="admin-simulation";
    updateDriverStatusButton();
    const hasAssignmentRoute=Boolean(assignmentRoutePoints(a));
    const canSimulateArrival=Boolean(hasAssignmentRoute&&a.enRouteAt&&!arrivalConfirmed);
    $("arrivalSimulationBtn").disabled=!canSimulateArrival;
    $("arrivalSimulationBtn").textContent=arrivalConfirmed
      ?"Arrival confirmed"
      :"Simulate route to pickup";
    $("arrivalSimulationMessage").textContent=!hasAssignmentRoute
      ?"A saved route and exact Davanagere coordinates are required for the visual simulation."
      :!a.enRouteAt
        ?"Select En Route to start the journey and enable route simulation."
        :arrivalConfirmed
          ?"Arrival is recorded. Confirm Picked Up separately when the patient is aboard."
          :"The ambulance marker will follow the saved OSRM route and record simulated arrival. Manual Arrived confirmation remains available.";
    if(a.pickupSource==="admin-simulation"){
      $("arrivalSimulationMessage").textContent="The admin Demo Simulation updates this monitoring view automatically.";
    }
    loadDriverMap(a);
  } catch(error){showMessage($("driverMessage"),error.message,"error");}
}
function hasConfirmedPickupArrival(assignment) {
  return Boolean(
    assignment?.arrivedAt
    || (
      assignment?.pickupSource==="admin-simulation"
      && assignment?.simulationEnRouteAt
      && assignment?.simulationArrivedAt
    )
  );
}
function updateDriverStatusButton() {
  const assignment=currentDriverAssignment;
  const status=$("driverStatus").value;
  const adminSimulation=assignment?.pickupSource==="admin-simulation";
  const pickupComplete=["Picked Up","Patient Picked Up"].includes(assignment?.status);
  const alreadyConfirmed=(
    status==="En Route"&&Boolean(assignment?.enRouteAt)
  )||(
    status==="Arrived"&&hasConfirmedPickupArrival(assignment)
  )||(
    status==="Picked Up"&&pickupComplete
  );
  $("updateDutyBtn").disabled=!assignment||adminSimulation||pickupComplete||alreadyConfirmed
    ||(status==="Picked Up"&&!hasConfirmedPickupArrival(assignment));
}
function startDriverAssignmentPolling() {
  if (driverAssignmentRefreshTimer) return;
  driverAssignmentRefreshTimer = setInterval(refreshDriverAssignment, 2000);
}
async function refreshDriverAssignment() {
  if (driverAssignmentRefreshInProgress) return;
  driverAssignmentRefreshInProgress = true;
  try {
    const latest = await api("/api/driver/assignment", {cache:"no-store"});
    const currentId = currentDriverAssignment?.id || null;
    const latestId = latest?.id || null;
    if (
      latestId !== currentId
      || (
        latest
        && latest.status !== currentDriverAssignment?.status
        && !activeSimulationContext
      )
    ) {
      await loadDriver();
    }
  } catch (error) {
    showMessage($("driverMessage"), error.message, "error");
  } finally {
    driverAssignmentRefreshInProgress = false;
  }
}
function formatEstimatedArrival(seconds) {
  if(!hasNumericValue(seconds))return "Unavailable";
  const eta=new Date(Date.now()+Number(seconds)*1000);
  return Number.isNaN(eta.getTime())?"Unavailable":`about ${eta.toLocaleTimeString([], {hour:"numeric",minute:"2-digit"})}`;
}
function showSimulationNotice(context,text,state) {
  const notice=context.noticeElement;
  notice.textContent=text;
  notice.className=`map-simulation-notice ${state}`;
  notice.hidden=false;
}
function animateMarkerAlongRoute(marker,points,duration,runId) {
  const segmentDistances=[];
  let totalDistance=0;
  for(let index=0;index<points.length-1;index++){
    const distance=L.latLng(points[index]).distanceTo(L.latLng(points[index+1]));
    segmentDistances.push(distance);
    totalDistance+=distance;
  }
  if(!totalDistance){
    marker.setLatLng(points[points.length-1]);
    return Promise.resolve(true);
  }

  return new Promise(resolve=>{
    let elapsed=0;
    let previousTimestamp=null;
    const finish=complete=>{
      simulationAnimationFrame=null;
      simulationAnimationResolve=null;
      resolve(complete);
    };
    simulationAnimationResolve=finish;
    const animate=timestamp=>{
      if(runId!==arrivalSimulationId){
        finish(false);
        return;
      }
      if(previousTimestamp!==null&&!simulationPaused)elapsed+=timestamp-previousTimestamp;
      previousTimestamp=timestamp;
      const progress=Math.min(1,elapsed/duration);
      const easedProgress=progress*progress*(3-2*progress);
      let distance=easedProgress*totalDistance;
      let segment=0;
      while(segment<segmentDistances.length-1&&distance>segmentDistances[segment]){
        distance-=segmentDistances[segment];
        segment++;
      }
      const segmentLength=segmentDistances[segment];
      const fraction=segmentLength?Math.min(1,distance/segmentLength):1;
      const start=points[segment];
      const end=points[segment+1];
      marker.setLatLng([
        start[0]+(end[0]-start[0])*fraction,
        start[1]+(end[1]-start[1])*fraction
      ]);

      if(progress>=1){
        marker.setLatLng(points[points.length-1]);
        finish(true);
      }else{
        simulationAnimationFrame=requestAnimationFrame(animate);
      }
    };
    simulationAnimationFrame=requestAnimationFrame(animate);
  });
}
function patientMapIcon() {
  return L.divIcon({
    className:"pickup-patient-map-icon",
    html:'<svg viewBox="0 0 32 32" role="img" aria-label="Patient"><circle cx="16" cy="7" r="5" fill="#fff"/><path d="M8 29v-8a8 8 0 0 1 16 0v8h-5v-7h-6v7z" fill="#fff"/><path d="M10 15l6 4 6-4" fill="none" stroke="#fff" stroke-width="2.5" stroke-linecap="round"/></svg>',
    iconSize:[36,36],
    iconAnchor:[18,18]
  });
}
function cancelArrivalSimulation() {
  arrivalSimulationId++;
  simulationPaused=false;
  if(simulationAnimationFrame!==null)cancelAnimationFrame(simulationAnimationFrame);
  simulationAnimationFrame=null;
  if(simulationAnimationResolve){
    const resolve=simulationAnimationResolve;
    simulationAnimationResolve=null;
    resolve(false);
  }
  const context=activeSimulationContext;
  if(simulationPatientMarker&&context?.map)context.map.removeLayer(simulationPatientMarker);
  simulationPatientMarker=null;
  if(context){
    if(context.ambulanceMarker)context.ambulanceMarker.setIcon(driverAmbulanceIcon(false));
    context.noticeElement.hidden=true;
    context.button.textContent=context.defaultButtonLabel;
    context.button.disabled=!assignmentRoutePoints(context.assignment)
      ||(!context.adminControls&&!(
        context.assignment?.enRouteAt&&!context.assignment?.arrivedAt
      ));
    if(context.adminControls){
      context.pauseButton.disabled=true;
      context.resumeButton.disabled=true;
      context.replayButton.disabled=true;
      context.resetButton.disabled=!assignmentRoutePoints(context.assignment);
    }
  }
  activeSimulationContext=null;
}
async function animatePatientPickup(assignment) {
  const route=assignment&&assignmentRoutePoints(assignment);
  if(!route||!driverMap||!driverAmbulanceMarker||!window.L)return;
  const destination=route[route.length-1];
  driverAmbulanceMarker.setLatLng(destination);
  const destinationPixel=driverMap.latLngToContainerPoint(L.latLng(destination));
  const patientStart=driverMap.containerPointToLatLng(
    L.point(destinationPixel.x-38,destinationPixel.y-10)
  );
  const runId=++arrivalSimulationId;
  simulationPatientMarker=L.marker(patientStart,{icon:patientMapIcon(),zIndexOffset:1200}).addTo(driverMap);
  const patientPickedUp=await animateMarkerAlongRoute(
    simulationPatientMarker,
    [[patientStart.lat,patientStart.lng],destination],
    1400,
    runId
  );
  if(simulationPatientMarker){
    driverMap.removeLayer(simulationPatientMarker);
    simulationPatientMarker=null;
  }
  if(!patientPickedUp)throw new Error("Patient pickup animation was interrupted.");
  driverAmbulanceMarker.setLatLng(destination);
  driverAmbulanceMarker.setIcon(driverAmbulanceIcon(true));
}
async function runJourneySimulation(context) {
  const assignment=context.assignment;
  const route=assignment&&assignmentRoutePoints(assignment);
  if(!route||!context.map||!context.ambulanceMarker){
    if(context.messageElement)context.messageElement.textContent="A saved route and exact emergency coordinates are required for this visual simulation.";
    return;
  }

  cancelArrivalSimulation();
  activeSimulationContext=context;
  if(!context.adminControls)$("updateDutyBtn").disabled=true;
  const runId=arrivalSimulationId;
  const destination=route[route.length-1];
  context.ambulanceMarker.setIcon(driverAmbulanceIcon(false));
  context.ambulanceMarker.setLatLng(route[0]);
  context.button.disabled=true;
  context.button.textContent="Simulation in progress…";
  if(context.adminControls){
    context.pauseButton.disabled=false;
    context.resumeButton.disabled=true;
    context.replayButton.disabled=true;
    context.resetButton.disabled=false;
  }
  showSimulationNotice(context,"DEMO SIMULATION · AMBULANCE EN ROUTE","simulation-moving");

  const arrived=await animateMarkerAlongRoute(context.ambulanceMarker,route,6500,runId);
  if(!arrived||runId!==arrivalSimulationId)return;

  if(context.onArrived)await context.onArrived();
  context.ambulanceMarker.setLatLng(destination);
  showSimulationNotice(context,"DEMO SIMULATION · ARRIVED AT EMERGENCY LOCATION","simulation-arrived");
  context.ambulanceMarker.setIcon(driverAmbulanceIcon(false));
  context.button.disabled=true;
  context.button.textContent=context.replayButtonLabel;
  if(context.adminControls){
    context.pauseButton.disabled=true;
    context.resumeButton.disabled=true;
    context.replayButton.disabled=true;
    context.resetButton.disabled=false;
    if(context.messageElement)context.messageElement.textContent=
      "Demo Simulation arrival is saved. Patient pickup will be confirmed automatically.";
  }else if(context.messageElement){
    context.messageElement.textContent=
      "Arrival is recorded. Confirm Picked Up separately when the patient is aboard.";
    updateDriverStatusButton();
  }
  if(context.afterArrival)await context.afterArrival();
  if(activeSimulationContext===context)activeSimulationContext=null;
}
async function runArrivalAndPickupSimulation() {
  if(!currentDriverAssignment?.enRouteAt||currentDriverAssignment?.arrivedAt){
    $("arrivalSimulationMessage").textContent=
      currentDriverAssignment?.arrivedAt
        ?"Arrival is already confirmed. Use the Picked Up action when the patient is aboard."
        :"Select En Route to begin the pickup journey.";
    return;
  }
  try{
    await runJourneySimulation({
      assignment:currentDriverAssignment,
      map:driverMap,
      ambulanceMarker:driverAmbulanceMarker,
      noticeElement:$("driverSimulationNotice"),
      button:$("arrivalSimulationBtn"),
      messageElement:$("arrivalSimulationMessage"),
      defaultButtonLabel:"Simulate route to pickup",
      replayButtonLabel:"Arrival confirmed",
      onArrived:async()=>{
        await api("/api/driver/status",{
          method:"PATCH",
          body:JSON.stringify({
            status:"Arrived",
            assignmentId:currentDriverAssignment.id,
            source:"route-simulation",
          }),
        });
        const persistedAssignment=await api("/api/driver/assignment",{cache:"no-store"});
        if(!persistedAssignment?.arrivedAt){
          throw new Error("The refreshed assignment does not show the simulated arrival.");
        }
        Object.assign(currentDriverAssignment,persistedAssignment);
        $("driverStatus").value="Arrived";
        const arrivedOption=$("driverStatus").querySelector('option[value="Arrived"]');
        arrivedOption.disabled=true;
        const pickupOption=$("driverStatus").querySelector('option[value="Picked Up"]');
        pickupOption.disabled=false;
        updateDriverStatusButton();
      },
    });
  }catch(error){
    if(activeSimulationContext)cancelArrivalSimulation();
    showMessage($("driverMessage"),`The route simulation could not record arrival: ${error.message}`,"error");
    $("arrivalSimulationBtn").disabled=false;
    $("arrivalSimulationMessage").textContent="Retry the route simulation or confirm Arrived manually.";
    updateDriverStatusButton();
  }
}
async function saveAdminSimulationPickup(assignment,simulationId) {
  if(["picked up","patient picked up"].includes(String(assignment.status||"").trim().toLowerCase()))return;
  $("adminSimulationMessage").textContent=
    "The ambulance has arrived. Demo Simulation will confirm patient pickup shortly.";
  await new Promise(resolve=>setTimeout(resolve,2500));
  const result=await api("/api/driver/status",{
    method:"PATCH",
    body:JSON.stringify({
      status:"Picked Up",
      assignmentId:assignment.id,
      source:"pickup-simulation",
      simulationId,
    }),
  });
  assignment.status=result.status;
  assignment.simulationPickedUpAt=result.simulationPickedUpAt;
  if(selectedAdminAssignmentId===assignment.id){
    updateAdminSimulationStatusDisplay(assignment);
    showSimulationNotice(
      {noticeElement:$("adminSimulationNotice")},
      "DEMO SIMULATION · PATIENT PICKED UP",
      "simulation-arrived"
    );
    $("adminSimulationMessage").textContent=
      "Patient pickup is saved by Demo Simulation. Open Hospital Navigation manually when ready.";
    $("adminWatchSimulationBtn").disabled=true;
    $("adminWatchSimulationBtn").textContent="Demo Simulation complete";
    $("adminReplaySimulationBtn").disabled=true;
    updateHospitalNavigationCta(assignment);
  }
}
function updateAdminSimulationStatusDisplay(assignment) {
  if(selectedAdminAssignmentId!==assignment.id)return;
  const status=assignment.status||"Unknown";
  const statusElement=$("adminSimulationAssignmentStatus");
  if(statusElement)statusElement.textContent=status;
  const option=Array.from($("adminSimulationAssignment").options)
    .find(item=>item.value===assignment.id);
  if(option){
    option.textContent=`${assignment.vehicleNumber||"Ambulance"} · ${assignment.emergencyType||"Emergency"} · ${assignment.pickupLocation||"Location not provided"} · ${status}`;
  }
}
async function runAdminJourneySimulation() {
  const assignment=adminAssignmentItems.get(selectedAdminAssignmentId);
  if(!assignment||pickupSimulationStartPending)return;
  if(activeSimulationContext?.adminControls
    &&activeSimulationContext.assignment.id===assignment.id)return;
  if(!assignmentRoutePoints(assignment)||!adminMap||!adminSimulationAmbulanceMarker){
    $("adminSimulationMessage").textContent=
      "A saved road route and ambulance location are required for pickup simulation.";
    return;
  }
  if(["picked up","patient picked up"].includes(String(assignment.status||"").trim().toLowerCase()))return;

  const button=$("adminWatchSimulationBtn");
  pickupSimulationStartPending=true;
  button.disabled=true;
  try{
    let simulationId=assignment.pickupSimulationId;
    const existingDemo=assignment.pickupSource==="admin-simulation"&&Boolean(simulationId);
    if(!existingDemo){
      const started=await api(
        `/api/assignments/${encodeURIComponent(assignment.id)}/pickup-simulation/start`,
        {method:"POST"}
      );
      simulationId=started.simulationId;
      if(!simulationId)throw new Error("The simulation API did not return an ID.");
      assignment.pickupSimulationId=simulationId;
      assignment.pickupSource="admin-simulation";
      assignment.simulationEnRouteAt=started.simulationEnRouteAt;
      assignment.status="En Route";
      updateAdminSimulationStatusDisplay(assignment);
    }else{
      if(String(assignment.status||"").trim().toLowerCase()==="arrived"){
        await saveAdminSimulationPickup(assignment,simulationId);
        return;
      }
      if(String(assignment.status||"").trim().toLowerCase()!=="en route"){
        $("adminSimulationMessage").textContent=
          `Demo Simulation cannot resume from status ${assignment.status||"Unknown"}.`;
        return;
      }
    }

    await runJourneySimulation({
      assignment,
      simulationId,
      map:adminMap,
      ambulanceMarker:adminSimulationAmbulanceMarker,
      noticeElement:$("adminSimulationNotice"),
      button,
      messageElement:$("adminSimulationMessage"),
      defaultButtonLabel:"Watch Simulation",
      replayButtonLabel:"Watch Simulation",
      adminControls:true,
      onArrived:async()=>{
        const result=await api(
          `/api/assignments/${encodeURIComponent(assignment.id)}/pickup-simulation/arrived`,
          {
            method:"POST",
            body:JSON.stringify({simulationId}),
          }
        );
        assignment.status=result.status;
        assignment.simulationArrivedAt=result.simulationArrivedAt;
        updateAdminSimulationStatusDisplay(assignment);
      },
      afterArrival:()=>saveAdminSimulationPickup(assignment,simulationId),
      pauseButton:$("adminPauseSimulationBtn"),
      resumeButton:$("adminResumeSimulationBtn"),
      replayButton:$("adminReplaySimulationBtn"),
      resetButton:$("adminResetSimulationBtn"),
    });
  }catch(error){
    if(activeSimulationContext?.adminControls)cancelArrivalSimulation();
    $("adminSimulationMessage").textContent=
      `Could not complete the pickup simulation: ${error.message}`;
    button.disabled=false;
  }finally{
    pickupSimulationStartPending=false;
  }
}
$("arrivalSimulationBtn").addEventListener("click",runArrivalAndPickupSimulation);
$("updateDutyBtn").addEventListener("click",async()=>{
  const button=$("updateDutyBtn");
  const assignment=currentDriverAssignment;
  const status=$("driverStatus").value;
  if(!assignment?.id){
    showMessage($("driverMessage"),"The current assignment ID is unavailable. Refresh before updating duty status.","error");
    return;
  }
  button.disabled=true;
  try{
    if(status==="Picked Up"){
      if(!assignment.arrivedAt){
        throw new Error("Confirm Arrived before confirming patient pickup.");
      }
      await animatePatientPickup(assignment);
    }
    const result=await api("/api/driver/status",{
      method:"PATCH",
      body:JSON.stringify({status,assignmentId:assignment.id})
    });
    const message=status==="En Route"
      ?result.timestampRecorded
        ?"Journey start confirmed. The departure timestamp was recorded."
        :"Journey start confirmed. The existing departure timestamp was preserved."
      :status==="Arrived"
        ?result.timestampRecorded
          ?"Arrival at the emergency pickup location confirmed. The arrival timestamp was recorded."
          :"Arrival confirmed. The existing arrival timestamp was preserved."
        :status==="Picked Up"
          ?"Patient pickup confirmed. Hospital Navigation is now available."
        :"Duty status updated successfully.";
    showMessage($("driverMessage"),message,"success");
    await loadDriver();
    if(status==="En Route")await runArrivalAndPickupSimulation();
  }catch(error){
    showMessage($("driverMessage"),error.message,"error");
  }finally{
    updateDriverStatusButton();
  }
});
$("driverStatus").addEventListener("change",updateDriverStatusButton);
function escapeHtml(value){return String(value??"").replace(/[&<>"']/g,char=>({"&":"&amp;","<":"&lt;",">":"&gt;",'"':"&quot;","'":"&#39;"}[char]));}

// Restore an existing login session after refreshing the page.
(async function restoreSession(){
  try{
    const state=await api("/api/session");
    if(!state.loggedIn)return;
    $("loginPanel").hidden=true;$("logoutBtn").hidden=false;
    if(state.role==="admin"){$("adminPanel").hidden=false;await loadAdmin();setTimeout(()=>adminMap?.invalidateSize(),150);}
    if(state.role==="driver"){$("driverPanel").hidden=false;$("driverWelcome").textContent=state.name||"Driver";await loadDriver();startDriverAssignmentPolling();setTimeout(()=>driverMap?.invalidateSize(),150);}
  }catch(error){showGlobal(`Could not restore the login session: ${error.message}`,"error");}
})();
