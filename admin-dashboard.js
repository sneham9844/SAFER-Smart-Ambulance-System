const API_HOST = window.location.hostname || "127.0.0.1";
const API_PROTOCOL = window.location.protocol === "https:" ? "https:" : "http:";
const API = `${API_PROTOCOL}//${API_HOST}:5000`;

async function logout() {
  const buttons = [
    document.getElementById("dashboardLogout"),
    document.getElementById("dashboardLogoutTop"),
  ];
  buttons.forEach(button => { button.disabled = true; });
  try {
    const response = await fetch(`${API}/api/logout`, {
      method: "POST",
      credentials: "include",
      headers: {"Content-Type": "application/json"},
      body: "{}",
    });
    const result = await response.json().catch(() => ({}));
    if (!response.ok) {
      throw new Error(result.message || `Logout failed (${response.status}).`);
    }
    window.location.replace("index.html");
  } catch (error) {
    const message = document.getElementById("dashboardMessage");
    message.textContent = `Could not log out: ${error.message}`;
    message.className = "global-message error";
    buttons.forEach(button => { button.disabled = false; });
  }
}

document.getElementById("dashboardLogout").addEventListener("click", logout);
document.getElementById("dashboardLogoutTop").addEventListener("click", logout);
