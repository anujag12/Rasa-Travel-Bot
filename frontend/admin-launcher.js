// Opens the admin portal in an overlay from the "Admin" button. It has its own file so it works
// without app.js. The portal is a separate page on port 8090 and loads only on first use.
(function setupAdminPortal() {
  "use strict";
  const openBtn = document.getElementById("admin-btn");
  const overlay = document.getElementById("admin-overlay");
  const frame = document.getElementById("admin-frame");
  const closeBtn = document.getElementById("admin-close");
  const fallback = document.getElementById("admin-fallback");
  const fallbackMsg = document.getElementById("admin-fallback-msg");
  const newTabLinks = document.querySelectorAll(".admin-newtab");
  if (!openBtn || !overlay || !frame || !closeBtn || !fallback) return;

  const portalUrl = `${location.protocol === "https:" ? "https:" : "http:"}//${location.hostname || "localhost"}:8090/`;
  const appRoot = document.querySelector(".app");
  newTabLinks.forEach((a) => { a.href = portalUrl; });

  function showFallback(message) {
    fallbackMsg.textContent = message;
    fallback.hidden = false;
    frame.hidden = true;
  }

  async function open() {
    overlay.hidden = false;
    if (appRoot) appRoot.inert = true;
    closeBtn.focus();

    // A file:// page is a different site from the portal, so its SameSite login cookie cannot work in a frame.
    if (location.protocol === "file:") {
      showFallback("This chat page was opened from a file, so the portal can't be shown inside it. Open the portal in its own tab instead, or serve this page at http://localhost:8080/index.html.");
      return;
    }
    // Say so if the portal is not running, instead of showing an empty frame.
    try {
      await fetch(portalUrl, { mode: "no-cors", cache: "no-store" });
    } catch (err) {
      showFallback("The admin portal isn't reachable. Start it with: python admin/server.py (then try again).");
      return;
    }
    fallback.hidden = true;
    frame.hidden = false;
    if (!frame.getAttribute("src")) frame.setAttribute("src", portalUrl);
  }

  function close() {
    overlay.hidden = true;
    if (appRoot) appRoot.inert = false;
    openBtn.focus();
  }

  openBtn.addEventListener("click", open);
  closeBtn.addEventListener("click", close);
  overlay.addEventListener("keydown", (e) => { if (e.key === "Escape") close(); });
  overlay.addEventListener("click", (e) => { if (e.target === overlay) close(); });
})();
