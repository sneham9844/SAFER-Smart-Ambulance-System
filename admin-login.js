const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;
const $ = id => document.getElementById(id);
let selectedRole = "admin";

async function api(path, options = {}) {
  const response = await fetch(`${API}${path}`, {
    credentials: "include",
    headers: {"Content-Type": "application/json", ...(options.headers || {})},
    ...options,
  });
  const result = await response.json().catch(() => ({}));
  if (!response.ok) {
    throw new Error(result.message || `Request failed (${response.status}).`);
  }
  return result;
}

function showMessage(text, type = "") {
  $("loginMessage").textContent = text;
  $("loginMessage").className = `form-message ${type}`;
}

function selectLoginRole(role) {
  selectedRole = role;
  document.querySelectorAll(".role-tab").forEach(button => {
    button.classList.toggle("active", button.dataset.role === role);
  });
  document.querySelectorAll(".admin-field").forEach(field => {
    field.hidden = role !== "admin";
  });
  document.querySelectorAll(".driver-field").forEach(field => {
    field.hidden = role !== "driver";
  });
}

document.querySelectorAll(".role-tab").forEach(button => {
  button.addEventListener("click", () => selectLoginRole(button.dataset.role));
});

const requestedRole = new URLSearchParams(window.location.search).get("role");
if (requestedRole === "driver") selectLoginRole("driver");

$("loginForm").addEventListener("submit", async event => {
  event.preventDefault();
  showMessage("Signing in…");
  const payload = selectedRole === "admin"
    ? {
      role: "admin",
      username: $("username").value.trim(),
      password: $("password").value,
    }
    : {
      role: "driver",
      driverId: $("driverId").value.trim(),
      pin: $("pin").value,
    };

  try {
    const result = await api("/api/login", {
      method: "POST",
      body: JSON.stringify(payload),
    });
    if (result.role !== selectedRole) {
      throw new Error("The authentication service returned an unexpected role.");
    }
    window.location.replace(
      result.role === "admin" ? "admin-dashboard.html" : "ambulance.html"
    );
  } catch (error) {
    showMessage(error.message, "error");
  }
});

(async function restoreSession() {
  try {
    const state = await api("/api/session");
    if (state.loggedIn && state.role === "admin") {
      window.location.replace("admin-dashboard.html");
    } else if (state.loggedIn && state.role === "driver") {
      window.location.replace("ambulance.html");
    }
  } catch (error) {
    showMessage(`Could not check the existing login session: ${error.message}`, "error");
  }
})();
