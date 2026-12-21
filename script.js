
const locationBtn = document.getElementById("locationBtn");
const locationInput = document.getElementById("location");
const message = document.getElementById("message");
const emergencyForm = document.getElementById("emergencyFormData");
const submitButton = document.getElementById("submitBtn");
const reporterStep = document.getElementById("reporterStep");
const reporterRoleBadge = document.getElementById("reporterRoleBadge");
const backToReporter = document.getElementById("backToReporter");
const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;
let selectedReporterRole = "";
let selectedPreferredHospital = null;
let preferredHospitalResults = new Map();

async function loadPreferredHospitals() {
    const select = document.getElementById("preferredHospitalSelect");
    const status = document.getElementById("preferredHospitalSearchStatus");
    try {
        const response = await fetch(`${API}/api/hospitals/search`);
        const result = await response.json().catch(() => ({}));
        if (!response.ok) {
            throw new Error(result.message || `Hospital directory failed (HTTP ${response.status}).`);
        }
        const hospitals = Array.isArray(result.hospitals) ? result.hospitals : [];
        preferredHospitalResults = new Map(
            hospitals.map(hospital => [hospital.hospitalId, hospital])
        );
        select.innerHTML = `<option value="">No preferred hospital</option>` +
            hospitals.map(hospital =>
                `<option value="${escapeHtml(hospital.hospitalId)}">${escapeHtml(hospital.officialName)} — ${escapeHtml(hospital.address)}</option>`
            ).join("");
        status.textContent = hospitals.length
            ? `${hospitals.length} active saved hospital${hospitals.length === 1 ? "" : "s"} available.`
            : "No active hospitals are currently saved.";
    } catch (error) {
        status.textContent = `Could not load the hospital directory: ${error.message}`;
        select.innerHTML = `<option value="">No preferred hospital</option>`;
    }
}

document.getElementById("preferredHospitalSelect").addEventListener("change", function () {
    if (!this.value) {
        clearPreferredHospitalSelection("No destination hospital selected.");
        return;
    }
    const hospital = preferredHospitalResults.get(this.value);
    if (hospital) choosePreferredHospital(hospital);
});

loadPreferredHospitals();

function escapeHtml(value) {
    return String(value ?? "").replace(/[&<>"']/g, function (character) {
        return {
            "&": "&amp;",
            "<": "&lt;",
            ">": "&gt;",
            '"': "&quot;",
            "'": "&#39;"
        }[character];
    });
}

function clearPreferredHospitalSelection(messageText = "") {
    selectedPreferredHospital = null;
    const select = document.getElementById("preferredHospitalSelect");
    if (select) select.value = "";
    document.getElementById("preferredHospitalSearchStatus").textContent = messageText;
}

function choosePreferredHospital(hospital) {
    selectedPreferredHospital = hospital;
    document.getElementById("preferredHospitalSearchStatus").textContent =
        `Selected: ${hospital.officialName} — ${hospital.address}`;
}

document.querySelectorAll(".reporter-card").forEach(function (card) {
    card.addEventListener("click", function () {
        selectedReporterRole = card.dataset.role;
        reporterRoleBadge.textContent = selectedReporterRole === "affected"
            ? "Reporting as: Person affected"
            : "Reporting as: Witness";
        reporterStep.hidden = true;
        emergencyForm.hidden = false;
        emergencyForm.scrollIntoView({ behavior: "smooth", block: "start" });
        document.getElementById("name").focus({ preventScroll: true });
    });
});

backToReporter.addEventListener("click", function () {
    emergencyForm.hidden = true;
    reporterStep.hidden = false;
    reporterStep.scrollIntoView({ behavior: "smooth", block: "start" });
});

locationBtn.addEventListener("click", function () {
    if (!navigator.geolocation) {
        message.textContent = "Location is not supported by your browser.";
        return;
    }

    message.textContent = "Getting your location...";

    navigator.geolocation.getCurrentPosition(
        function (position) {
            locationInput.value =
                `${position.coords.latitude}, ${position.coords.longitude}`;
            message.textContent = "Location captured successfully!";
        },
        function () {
            message.textContent = "Location unavailable. Enter it manually.";
        }
    );
});

emergencyForm.addEventListener("submit", async function (event) {
    event.preventDefault();

    if (!selectedReporterRole) {
        message.textContent = "Please select who you are reporting as.";
        message.style.color = "#dc2626";
        return;
    }

    const photoInput = document.getElementById("photo");
    const photo = photoInput.files[0];
    if (photo) {
        const allowedTypes = ["image/jpeg", "image/png", "image/webp"];
        if (!allowedTypes.includes(photo.type)) {
            message.textContent = "Photo must be a JPG, JPEG, PNG, or WebP image.";
            message.style.color = "#dc2626";
            return;
        }
        if (photo.size > 5 * 1024 * 1024) {
            message.textContent = "The uploaded photo must be no larger than 5 MB.";
            message.style.color = "#dc2626";
            return;
        }
    }

    const formData = new FormData();
    formData.append("reporterRole", selectedReporterRole);
    formData.append("name", document.getElementById("name").value.trim());
    formData.append("phone", document.getElementById("phone").value.trim());
    formData.append("email", document.getElementById("email").value.trim());
    formData.append("emergencyType", document.getElementById("emergencyType").value);
    formData.append("location", locationInput.value.trim());
    formData.append("description", document.getElementById("description").value.trim());

    if (selectedPreferredHospital) {
        formData.append("preferredHospitalId", selectedPreferredHospital.hospitalId);
    }

    if (photo) {
        formData.append("photo", photo);
    }

    message.textContent = "Submitting report...";
    message.style.color = "";
    submitButton.disabled = true;

    try {
        const response = await fetch(`${API}/submit-emergency`, {
            method: "POST",
            body: formData
        });

        const responseText = await response.text();
        let result;
        try {
            result = responseText ? JSON.parse(responseText) : {};
        } catch {
            throw new Error(`The backend returned an invalid response (HTTP ${response.status}).`);
        }

        if (!response.ok) {
            throw new Error(result.message || `Submission failed (HTTP ${response.status}).`);
        }

        if (!result.id) {
            throw new Error("The report was submitted, but the backend did not return a Report ID.");
        }

        const successMessage = `Emergency report submitted successfully. Report ID: ${result.id}. Pending Allocation — an administrator will review and confirm an ambulance.`;
        emergencyForm.reset();
        preferredHospitalResults.clear();
        await loadPreferredHospitals();
        clearPreferredHospitalSelection();
        message.textContent = successMessage;
        message.style.color = "#15803d";
    } catch (error) {
        message.textContent = error instanceof TypeError
            ? "Cannot reach the backend. Check that Flask is running."
            : error instanceof Error ? error.message : "An unexpected error occurred while submitting the report.";
        message.style.color = "#dc2626";
    } finally {
        submitButton.disabled = false;
    }
});
