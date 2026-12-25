/* ============================================================
   Workforce360 — Application Logic v3
   ============================================================ */
(() => {
  "use strict";

  /* ---- Helpers ---- */
  const $ = (s, r = document) => r.querySelector(s);
  const $$ = (s, r = document) => [...r.querySelectorAll(s)];
  const photoCameraClosers = new Set();
  let cameraLifecycle = 0;
  const csrf = () =>
    $('meta[name="csrf-token"]')?.content ||
    $('input[name="csrfmiddlewaretoken"]')?.value || "";

  async function api(url, options = {}) {
    const headers = new Headers(options.headers || {});
    headers.set("X-CSRFToken", csrf());
    if (options.body && !(options.body instanceof FormData))
      headers.set("Content-Type", "application/json");
    let res;
    try {
      res = await fetch(url, { ...options, headers, credentials: "same-origin" });
    } catch (cause) {
      if (cause.name === "AbortError") throw cause;
      throw new Error("Connection error. Check the network and try again.");
    }
    if (!res.ok) {
      let msg = `Request failed (${res.status})`;
      try {
        const d = await res.json();
        const detail = d.detail || d.message;
        if (typeof detail === "string") msg = detail;
        else if (detail && typeof detail === "object") msg = "Check the submitted information.";
      } catch {}
      if (res.status === 401 || res.status === 403) {
        document.dispatchEvent(new Event("workforce-access-denied"));
        msg = res.status === 401 ? "Session expired. Sign in again." : "Access denied. Check your session and permissions.";
      }
      const error = new Error(msg);
      error.status = res.status;
      throw error;
    }
    if (res.status === 204) return null;
    try { return await res.json(); }
    catch (error) {
      if (error.name === "AbortError") throw error;
      throw new Error("The server returned an unexpected response.");
    }
  }

  const fmt = v => v ? new Date(v).toLocaleString() : "—";
  const fmtTime = v => v ? new Date(v).toLocaleTimeString() : "—";
  const escapeHtml = value => String(value ?? "—").replace(/[&<>"']/g, ch => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  })[ch]);

  function closeButton(label, action) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "window-close";
    button.textContent = "✕";
    button.title = label;
    button.setAttribute("aria-label", label);
    button.addEventListener("click", action);
    return button;
  }

  function installModal(overlay, dialog, dismiss = () => overlay.remove()) {
    const previous = document.activeElement;
    dialog.classList.add("window-dialog");
    if (!dialog.hasAttribute("role")) dialog.setAttribute("role", "dialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.prepend(closeButton("Dismiss dialog", dismiss));
    const focusable = () => [...dialog.querySelectorAll("button:not(:disabled), input:not(:disabled), select:not(:disabled), [tabindex='0']")]
      .filter(el => el.getClientRects().length);
    overlay.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault(); event.stopImmediatePropagation(); dismiss();
      } else if (event.key === "Tab") {
        const items = focusable();
        if (!items.length) return;
        if (event.shiftKey && document.activeElement === items[0]) {
          event.preventDefault(); items.at(-1).focus();
        } else if (!event.shiftKey && document.activeElement === items.at(-1)) {
          event.preventDefault(); items[0].focus();
        }
      }
    });
    const observer = new MutationObserver(() => {
      if (!overlay.isConnected) {
        observer.disconnect();
        if (previous?.isConnected) previous.focus();
      }
    });
    observer.observe(document.body, { childList: true });
    focusable()[0]?.focus();
  }

  function debounce(fn, ms) {
    let timer;
    return (...args) => { clearTimeout(timer); timer = setTimeout(() => fn(...args), ms); };
  }

  /* ---- Confirmation dialog ---- */
  function confirmAction(title, message, confirmLabel, onConfirm) {
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    overlay.innerHTML = `<div class="confirm-dialog">
      <h3></h3>
      <p></p>
      <div class="confirm-actions">
        <button class="btn btn-secondary" data-action="cancel">Cancel</button>
        <button class="btn btn-danger" data-action="confirm"></button>
      </div>
    </div>`;
    overlay.querySelector("h3").textContent = title;
    overlay.querySelector("p").textContent = message;
    overlay.querySelector('[data-action="confirm"]').textContent = confirmLabel;
    document.body.append(overlay);
    installModal(overlay, overlay.querySelector(".confirm-dialog"));
    overlay.querySelector('[data-action="cancel"]').addEventListener("click", () => overlay.remove());
    overlay.querySelector('[data-action="confirm"]').addEventListener("click", () => {
      overlay.remove(); onConfirm();
    });
    overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  }

  /* ---- Prompt dialog ---- */
  function promptAction(title, message, inputLabel, confirmLabel, onConfirm) {
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    overlay.innerHTML = `<div class="confirm-dialog">
      <h3></h3>
      <p></p>
      <div class="form-group" style="margin:12px 0">
        <label class="form-label"></label>
        <input class="form-input" id="prompt-input" placeholder="Scan or paste ID…" autofocus>
      </div>
      <div class="confirm-actions">
        <button class="btn btn-secondary" data-action="cancel">Cancel</button>
        <button class="btn btn-primary" data-action="confirm"></button>
      </div>
    </div>`;
    overlay.querySelector("h3").textContent = title;
    overlay.querySelector("p").textContent = message;
    overlay.querySelector(".form-label").textContent = inputLabel;
    overlay.querySelector('[data-action="confirm"]').textContent = confirmLabel;
    document.body.append(overlay);
    installModal(overlay, overlay.querySelector(".confirm-dialog"));
    overlay.querySelector('[data-action="cancel"]').addEventListener("click", () => overlay.remove());
    overlay.querySelector('[data-action="confirm"]').addEventListener("click", () => {
      const val = overlay.querySelector("#prompt-input").value.trim();
      if (!val) return;
      overlay.remove(); onConfirm(val);
    });
    overlay.querySelector("#prompt-input").addEventListener("keydown", (e) => {
      if (e.key === "Enter") { e.preventDefault(); overlay.querySelector('[data-action="confirm"]').click(); }
    });
    overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  }

  /* ---- Button loading spinner ---- */
  function btnLoad(btn, loading) {
    if (!btn) return;
    btn.classList.toggle("loading", loading);
    btn.disabled = loading;
  }

  /* ---- Theme ---- */
  function initTheme() {
    const applyIcons = (dark) => {
      $$(".icon-sun").forEach(el => el.style.display = dark ? "none" : "block");
      $$(".icon-moon").forEach(el => el.style.display = dark ? "block" : "none");
    };
    const toggle = () => {
      const isDark = document.documentElement.dataset.theme !== "dark";
      document.documentElement.dataset.theme = isDark ? "dark" : "";
      try { localStorage.setItem("wf-theme", isDark ? "dark" : ""); } catch {}
      applyIcons(isDark);
    };
    $("#theme-toggle")?.addEventListener("click", toggle);
    $("#login-theme-toggle")?.addEventListener("click", toggle);
    applyIcons(document.documentElement.dataset.theme === "dark");
  }
  initTheme();

  /* ---- Toast / Notice ---- */
  function notice(message, isError = false) {
    const box = $("#notice");
    if (!box) return;
    box.innerHTML = "";
    box.className = `toast ${isError ? "error" : "success"}`;
    const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
    svg.setAttribute("viewBox", "0 0 20 20"); svg.setAttribute("fill", "currentColor");
    svg.setAttribute("width", "18"); svg.setAttribute("height", "18");
    const path = document.createElementNS("http://www.w3.org/2000/svg", "path");
    if (isError) {
      path.setAttribute("fill-rule", "evenodd"); path.setAttribute("clip-rule", "evenodd");
      path.setAttribute("d", "M18 10a8 8 0 11-16 0 8 8 0 0116 0zm-7 4a1 1 0 11-2 0 1 1 0 012 0zm-1-9a1 1 0 00-1 1v4a1 1 0 102 0V6a1 1 0 00-1-1z");
    } else {
      path.setAttribute("fill-rule", "evenodd"); path.setAttribute("clip-rule", "evenodd");
      path.setAttribute("d", "M10 18a8 8 0 100-16 8 8 0 000 16zm3.707-9.293a1 1 0 00-1.414-1.414L9 10.586 7.707 9.293a1 1 0 00-1.414 1.414l2 2a1 1 0 001.414 0l4-4z");
    }
    svg.appendChild(path);
    const txt = document.createElement("span"); txt.textContent = message;
    const closeBtn = document.createElement("button");
    closeBtn.className = "toast-close"; closeBtn.innerHTML = "✕"; closeBtn.title = "Dismiss";
    closeBtn.addEventListener("click", () => { box.hidden = true; });
    box.append(svg, txt, closeBtn);
    box.hidden = false;
    clearTimeout(notice._t);
    notice._t = setTimeout(() => { box.hidden = true; }, 6000);
  }

  /* ---- Audio feedback for scanners ---- */
  function beep(accepted) {
    try {
      const C = window.AudioContext || window.webkitAudioContext;
      if (!C) return;
      const ctx = new C(), osc = ctx.createOscillator(), gain = ctx.createGain();
      osc.connect(gain); gain.connect(ctx.destination);
      osc.type = accepted ? "sine" : "sawtooth";
      osc.frequency.value = accepted ? 660 : 190;
      gain.gain.value = 0.12; osc.start(); osc.stop(ctx.currentTime + 0.2);
      osc.onended = () => ctx.close();
    } catch {}
  }

  /* ---- DOM builders ---- */
  function cell(row, value, cls = "") {
    const td = document.createElement("td");
    td.textContent = value ?? "—";
    if (cls) td.className = cls;
    row.append(td);
    return td;
  }
  function mkButton(label, cls, action) {
    const b = document.createElement("button");
    b.type = "button"; b.className = cls; b.textContent = label;
    b.addEventListener("click", action);
    return b;
  }
  function downloadPdf(url, filename) {
    fetch(url, { credentials: "same-origin" })
      .then(r => {
        if (!r.ok) throw new Error("PDF download failed");
        const cd = r.headers.get("Content-Disposition") || "";
        if (!filename) {
          const m = cd.match(/filename="?([^";\n]+)"?/i);
          filename = m ? m[1] : "document.pdf";
        }
        if (!filename.endsWith(".pdf")) filename += ".pdf";
        return r.blob().then(blob => ({ blob, filename }));
      })
      .then(({ blob, filename }) => {
        const blobUrl = URL.createObjectURL(blob);
        const a = document.createElement("a");
        a.href = blobUrl; a.download = filename; a.style.display = "none";
        document.body.append(a); a.click();
        setTimeout(() => { a.remove(); URL.revokeObjectURL(blobUrl); }, 200);
      })
      .catch(() => notice("PDF download failed", true));
  }
  function mkLink(label, href) {
    const btn = document.createElement("button");
    btn.type = "button"; btn.textContent = label;
    btn.className = "btn btn-secondary btn-xs";
    btn.addEventListener("click", () => downloadPdf(href));
    return btn;
  }
  function setRows(sel, rows) {
    const t = $(sel);
    if (t) { t.replaceChildren(); rows.forEach(r => t.append(r)); }
  }
  function makeBadge(text, type) {
    const span = document.createElement("span");
    span.className = `badge badge-${type}`;
    span.textContent = text;
    return span;
  }
  function makeStatCard(label, value, colorClass = "") {
    const d = document.createElement("div"); d.className = "stat-card";
    const s = document.createElement("span"); s.className = "stat-label"; s.textContent = label;
    const b = document.createElement("span"); b.className = `stat-value ${colorClass}`; b.textContent = value;
    d.append(s, b);
    return d;
  }

  function replaceAssociateCredentials(associate) {
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    const dialog = document.createElement("div");
    dialog.className = "confirm-dialog";
    dialog.setAttribute("role", "alertdialog");
    dialog.setAttribute("aria-modal", "true");
    const heading = document.createElement("h3");
    heading.textContent = "Replace Associate ID & QR";
    const message = document.createElement("p");
    message.textContent = `Replace credentials for ${associate.name}? The current Associate ID and QR credential will become invalid. Historical records remain attached to this associate.`;
    const group = document.createElement("div");
    group.className = "form-group";
    group.style.margin = "12px 0";
    const label = document.createElement("label");
    label.className = "form-label";
    label.textContent = "Replacement reason";
    const reason = document.createElement("select");
    reason.className = "form-input";
    reason.setAttribute("aria-label", "Replacement reason");
    ["Lost ID Card", "Damaged ID Card", "QR Compromised", "Other"].forEach(value => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = value;
      reason.append(option);
    });
    label.append(reason);
    group.append(label);
    const actions = document.createElement("div");
    actions.className = "confirm-actions";
    const cancel = mkButton("Cancel", "btn btn-secondary", () => { if (!confirm.disabled) overlay.remove(); });
    const confirm = mkButton("Replace ID & QR", "btn btn-danger", async () => {
      confirm.disabled = true;
      try {
        const result = await api(`/api/associates/${encodeURIComponent(associate.associate_id)}/qr-credential`, {
          method: "POST",
          body: JSON.stringify({ action: "replace", reason: reason.value }),
        });
        overlay.remove();
        notice(result.message || "Associate credentials replaced.");
        await loadAssociates();
        downloadPdf(`/api/associates/${encodeURIComponent(result.associate_id)}/id-card`);
      } catch (error) {
        confirm.disabled = false;
        notice(error.message || "Credential replacement failed.", true);
      }
    });
    actions.append(cancel, confirm);
    dialog.append(heading, message, group, actions);
    overlay.append(dialog);
    document.body.append(overlay);
    installModal(overlay, dialog, () => { if (!confirm.disabled) overlay.remove(); });
    overlay.addEventListener("click", event => { if (event.target === overlay && !confirm.disabled) overlay.remove(); });
    reason.focus();
  }

  async function loadAllAssociates() {
    const first = await api("/api/associates?page=1&page_size=100");
    const pages = await Promise.all(Array.from({ length: Math.ceil(first.total / 100) - 1 }, (_, i) =>
      api(`/api/associates?page=${i + 2}&page_size=100`)));
    return [first, ...pages].flatMap(page => page.items);
  }

  /* ---- Login ---- */
  const loginForm = $("#login-form");
  if (loginForm && !$(".shell")) {
    loginForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errBox = $("#login-error"), errSpan = errBox?.querySelector("span");
      const submitBtn = $("#login-submit");
      errBox?.classList.remove("visible");
      btnLoad(submitBtn, true);
      try {
        const data = Object.fromEntries(new FormData(loginForm));
        await api("/api/auth/login", { method: "POST", body: JSON.stringify(data) });
        location.reload();
      } catch (err) {
        if (errSpan) errSpan.textContent = err.message;
        errBox?.classList.add("visible");
      } finally {
        btnLoad(submitBtn, false);
      }
    });
    return; // Stop here — login page only
  }

  /* ================================================================
     Application Shell (authenticated)
     ================================================================ */

  /* ---- Sidebar mobile toggle ---- */
  const sidebar = $("#sidebar"), overlay = $("#sidebar-overlay");
  const openSidebar = () => { sidebar?.classList.add("open"); overlay?.classList.add("active"); };
  const closeSidebar = () => { sidebar?.classList.remove("open"); overlay?.classList.remove("active"); };
  $("#mobile-toggle")?.addEventListener("click", openSidebar);
  overlay?.addEventListener("click", closeSidebar);

  /* ---- Registration panel toggles ---- */
  $("#toggle-associate-register")?.addEventListener("click", () => {
    const panel = $("#associate-register-panel");
    if (panel) { panel.hidden = !panel.hidden; if (!panel.hidden) panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }
  });
  $("#associate-register-close")?.addEventListener("click", () => {
    const panel = $("#associate-register-panel");
    if (panel) panel.hidden = true;
  });
  $("#toggle-visitor-register")?.addEventListener("click", () => {
    const panel = $("#visitor-register-panel");
    if (panel) { panel.hidden = !panel.hidden; if (!panel.hidden) panel.scrollIntoView({ behavior: 'smooth', block: 'nearest' }); }
  });
  $("#visitor-register-close")?.addEventListener("click", () => {
    const panel = $("#visitor-register-panel");
    if (panel) panel.hidden = true;
  });

  /* ---- Visitor Company Dropdown ---- */
  const companySelect = $("#vf-company-select");
  const companyOtherGroup = $("#vf-company-other-group");
  const companyOtherInput = $("#vf-company");
  const companyHidden = $("#vf-company-hidden");
  if (companySelect) {
    companySelect.addEventListener("change", () => {
      const val = companySelect.value;
      if (val === "ABB") {
        companyHidden.value = "ABB";
        if (companyOtherGroup) companyOtherGroup.hidden = true;
        if (companyOtherInput) { companyOtherInput.required = false; companyOtherInput.value = ""; }
      } else if (val === "OTHER") {
        companyHidden.value = "";
        if (companyOtherGroup) companyOtherGroup.hidden = false;
        if (companyOtherInput) companyOtherInput.required = true;
      } else {
        companyHidden.value = "";
        if (companyOtherGroup) companyOtherGroup.hidden = true;
        if (companyOtherInput) { companyOtherInput.required = false; companyOtherInput.value = ""; }
      }
    });
    if (companyOtherInput) {
      companyOtherInput.addEventListener("input", () => {
        companyHidden.value = companyOtherInput.value;
      });
    }
  }

  /* ---- Photo Crop Modal ---- */
  const CROP_RATIO = 8 / 9;
  const CROP_OUT_W = 480;
  const CROP_OUT_H = Math.round(CROP_OUT_W / CROP_RATIO);

  function openCropModal(imageSrc) {
    return new Promise((resolve) => {
      const overlay = document.createElement("div");
      overlay.className = "camera-overlay";
      overlay.innerHTML = `<div class="camera-dialog crop-dialog">
        <div class="camera-header">
          <div><h2>Crop Photo</h2><p>Drag to reposition · Scroll or slider to zoom · Fixed ID card ratio</p></div>

        </div>
        <div class="photo-crop-frame" id="crop-frame">
          <img id="crop-img" src="${imageSrc}" alt="Crop source" draggable="false">
        </div>
        <div class="crop-zoom">
          <span>−</span>
          <input type="range" id="crop-zoom" min="100" max="400" value="100" step="1">
          <span>+</span>
          <span id="crop-zoom-label" style="min-width:40px;text-align:right">100%</span>
        </div>
        <div class="camera-actions">
          <button class="btn btn-secondary" data-action="cancel">Cancel</button>
          <button class="btn btn-primary" data-action="crop">Crop &amp; Save</button>
        </div>
      </div>`;
      document.body.append(overlay);
      const cancelCrop = () => cleanup(null);
      photoCameraClosers.add(cancelCrop);
      installModal(overlay, overlay.querySelector(".camera-dialog"), cancelCrop);

      const frame = overlay.querySelector("#crop-frame");
      const img = overlay.querySelector("#crop-img");
      const slider = overlay.querySelector("#crop-zoom");
      const zoomLabel = overlay.querySelector("#crop-zoom-label");

      let scale = 1, offsetX = 0, offsetY = 0;
      let imgW = 0, imgH = 0;
      let dragging = false, startX = 0, startY = 0, dragOX = 0, dragOY = 0;

      function updateTransform() {
        img.style.transform = `translate(-50%, -50%) translate(${offsetX}px, ${offsetY}px) scale(${scale})`;
      }

      img.onload = () => {
        imgW = img.naturalWidth; imgH = img.naturalHeight;
        const frameW = frame.clientWidth, frameH = frame.clientHeight;
        const fitScale = Math.max(frameW / imgW, frameH / imgH);
        img.style.width = imgW * fitScale + "px";
        img.style.height = imgH * fitScale + "px";
        scale = 1; offsetX = 0; offsetY = 0;
        slider.value = 100;
        zoomLabel.textContent = "100%";
        updateTransform();
      };

      function clampOffset() {
        const frameW = frame.clientWidth, frameH = frame.clientHeight;
        const dispW = img.offsetWidth * scale, dispH = img.offsetHeight * scale;
        const maxX = Math.max(0, (dispW - frameW) / 2);
        const maxY = Math.max(0, (dispH - frameH) / 2);
        offsetX = Math.max(-maxX, Math.min(maxX, offsetX));
        offsetY = Math.max(-maxY, Math.min(maxY, offsetY));
      }

      slider.addEventListener("input", () => {
        scale = parseInt(slider.value) / 100;
        zoomLabel.textContent = slider.value + "%";
        clampOffset(); updateTransform();
      });

      frame.addEventListener("wheel", (e) => {
        e.preventDefault();
        const delta = e.deltaY > 0 ? -5 : 5;
        const newVal = Math.max(100, Math.min(400, parseInt(slider.value) + delta));
        slider.value = newVal; scale = newVal / 100;
        zoomLabel.textContent = newVal + "%";
        clampOffset(); updateTransform();
      }, { passive: false });

      frame.addEventListener("pointerdown", (e) => {
        dragging = true; startX = e.clientX; startY = e.clientY;
        dragOX = offsetX; dragOY = offsetY;
        frame.setPointerCapture(e.pointerId);
      });
      frame.addEventListener("pointermove", (e) => {
        if (!dragging) return;
        offsetX = dragOX + (e.clientX - startX);
        offsetY = dragOY + (e.clientY - startY);
        clampOffset(); updateTransform();
      });
      frame.addEventListener("pointerup", () => { dragging = false; });

      function cleanup(result) {
        photoCameraClosers.delete(cancelCrop);
        overlay.remove();
        resolve(result);
      }

      overlay.querySelectorAll('[data-action="cancel"]').forEach(b =>
        b.addEventListener("click", () => cleanup(null))
      );
      overlay.addEventListener("click", (e) => { if (e.target === overlay) cleanup(null); });

      overlay.querySelector('[data-action="crop"]').addEventListener("click", () => {
        const frameW = frame.clientWidth, frameH = frame.clientHeight;
        const dispW = img.offsetWidth * scale, dispH = img.offsetHeight * scale;
        const scaleToNat = imgW / (img.offsetWidth * scale);
        const visibleLeft = (dispW / 2 - offsetX - frameW / 2) * scaleToNat;
        const visibleTop = (dispH / 2 - offsetY - frameH / 2) * scaleToNat;
        const visibleW = frameW * scaleToNat;
        const visibleH = frameH * scaleToNat;

        const canvas = document.createElement("canvas");
        canvas.width = CROP_OUT_W; canvas.height = CROP_OUT_H;
        const ctx = canvas.getContext("2d");
        ctx.drawImage(img, visibleLeft, visibleTop, visibleW, visibleH, 0, 0, CROP_OUT_W, CROP_OUT_H);
        canvas.toBlob((blob) => cleanup(blob), "image/jpeg", 0.92);
      });
    });
  }

  function setPhotoPreview(preview, blob) {
    if (preview.dataset.objectUrl) URL.revokeObjectURL(preview.dataset.objectUrl);
    const url = URL.createObjectURL(blob);
    preview.dataset.objectUrl = url;
    preview.src = url;
    preview.style.display = "block";
  }

  function clearPhotoPreview(preview) {
    if (!preview) return;
    if (preview.dataset.objectUrl) URL.revokeObjectURL(preview.dataset.objectUrl);
    delete preview.dataset.objectUrl;
    preview.removeAttribute("src");
    preview.style.display = "none";
  }

  /* ---- Photo upload with crop ---- */
  function setupPhotoUpload(fileId, previewId, btnId, cameraBtn) {
    const input = $("#" + fileId), preview = $("#" + previewId), btn = $("#" + btnId);

    async function handleFile(file) {
      if (!file) return;
      const lifecycle = cameraLifecycle;
      const dataUrl = await new Promise((r) => {
        const fr = new FileReader(); fr.onload = e => r(e.target.result); fr.onerror = () => r(null); fr.readAsDataURL(file);
      });
      if (!dataUrl || lifecycle !== cameraLifecycle) return;
      const croppedBlob = await openCropModal(dataUrl);
      if (!croppedBlob || lifecycle !== cameraLifecycle) return;
      const dt = new DataTransfer();
      dt.items.add(new File([croppedBlob], "photo.jpg", { type: "image/jpeg" }));
      input.files = dt.files;
      if (preview) {
        setPhotoPreview(preview, croppedBlob);
        preview.style.display = "block";
      }
    }

    btn?.addEventListener("click", () => input?.click());
    input?.addEventListener("change", () => handleFile(input.files?.[0]));

    const camBtn = cameraBtn ? (typeof cameraBtn === "string" ? $(cameraBtn) : cameraBtn) : null;
    camBtn?.addEventListener("click", async () => {
      stopAllCameras();
      const camOverlay = document.createElement("div");
      camOverlay.className = "camera-overlay";
      camOverlay.innerHTML = '<div class="camera-dialog">' +
        '<div class="camera-header"><div><h2>Take Photo</h2><p>Position the subject, then capture.</p></div></div>' +
        '<div class="camera-view"><video autoplay playsinline muted></video></div>' +
        '<div class="camera-actions"><button class="btn btn-secondary" data-action="cancel">Cancel</button>' +
        '<button class="btn btn-primary" data-action="capture" disabled>Capture</button></div></div>';
      document.body.append(camOverlay);
      const video = camOverlay.querySelector("video");
      const capture = camOverlay.querySelector('[data-action="capture"]');
      let stream = null, closed = false;
      const closeCamera = () => {
        if (closed) return;
        closed = true;
        stream?.getTracks().forEach(track => track.stop());
        video.srcObject = null;
        photoCameraClosers.delete(closeCamera);
        camOverlay.remove();
      };
      photoCameraClosers.add(closeCamera);
      installModal(camOverlay, camOverlay.querySelector(".camera-dialog"), closeCamera);
      camOverlay.querySelector('[data-action="cancel"]').addEventListener("click", closeCamera);
      camOverlay.addEventListener("click", event => { if (event.target === camOverlay) closeCamera(); });
      try {
        if (!navigator.mediaDevices?.getUserMedia) throw new Error("Camera unavailable");
        stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: "environment", width: { ideal: 1280 }, height: { ideal: 1440 } }
        });
        if (closed) { stream.getTracks().forEach(track => track.stop()); return; }
        video.srcObject = stream;
        stream.getVideoTracks().forEach(track => track.addEventListener("ended", closeCamera));
        await video.play();
        if (closed) return;
        capture.disabled = false;
        capture.addEventListener("click", async () => {
          if (!video.videoWidth || !video.videoHeight) return;
          const canvas = document.createElement("canvas");
          canvas.width = video.videoWidth; canvas.height = video.videoHeight;
          canvas.getContext("2d").drawImage(video, 0, 0);
          closeCamera();
          const croppedBlob = await openCropModal(canvas.toDataURL("image/jpeg", 0.92));
          if (!croppedBlob) return;
          const dt = new DataTransfer();
          dt.items.add(new File([croppedBlob], "photo.jpg", { type: "image/jpeg" }));
          input.files = dt.files;
          if (preview) setPhotoPreview(preview, croppedBlob);
        }, { once: true });
      } catch (error) {
        closeCamera();
        notice(error.name === "NotAllowedError" ? "Camera Permission Denied" : "Camera unavailable.", true);
      }
    });
  }
  setupPhotoUpload("wf-photo", "wf-photo-preview", "wf-upload-btn", '[data-camera="associate-form"]');
  setupPhotoUpload("vf-photo", "vf-photo-preview", "vf-upload-btn", '[data-camera="visitor-form"]');

  /* ---- Uppercase conversion helper ---- */
  function uppercaseFormData(formData) {
    const textFields = ["name", "contractor_name", "company_name", "location", "host", "purpose"];
    for (const field of textFields) {
      const val = formData.get(field);
      if (val && typeof val === "string") formData.set(field, val.toUpperCase());
    }
    return formData;
  }

  /* ---- Post-registration preview modal ---- */
  function showPreview(type, data) {
    const overlay = document.createElement("div");
    overlay.className = "preview-overlay";
    const isAssociate = type === "associate";
    const photoUrl = data.photo_url || "";
    const id = isAssociate ? data.associate_id : data.visitor_id;
    const idCardUrl = isAssociate
      ? `/api/associates/${encodeURIComponent(id)}/id-card`
      : `/api/visitors/${encodeURIComponent(id)}/id-card`;
    downloadPdf(idCardUrl);
    const fields = isAssociate ? [
      ["Associate ID", data.associate_id], ["Associate No.", data.associate_no],
      ["Name", data.name], ["Contractor", data.contractor_name],
      ["Joining Date", data.joining_date], ["Contact", data.contact_no],
      ["Emergency Contact", data.emergency_contact], ["Aadhaar", data.aadhaar_masked],
      ["Status", data.status],
    ] : [
      ["Visitor ID", data.visitor_id], ["Pass No.", data.visitor_no],
      ["Name", data.name], ["Company", data.company_name],
      ["Location", data.location], ["Host", data.host],
      ["Purpose", data.purpose], ["Contact", data.contact_no],
      ["Aadhaar", data.aadhaar_masked], ["Expires", fmt(data.expiration_timestamp)],
      ["Status", data.status],
    ];
    const photoHtml = photoUrl
      ? `<img src="${escapeHtml(photoUrl)}" alt="${escapeHtml(data.name)}">`
      : "";
    const dlLabel = isAssociate ? "Download ID Card" : "Download Pass";
    const no = isAssociate ? data.associate_no : data.visitor_no;
    overlay.innerHTML = `<div class="preview-card">
      <div class="preview-header">
        ${photoHtml}
        <div class="preview-header-text">
          <h3>${escapeHtml(data.name)}</h3>
          <p>${escapeHtml(isAssociate ? `Associate ${no}` : `Visitor Pass ${no}`)} — Registered successfully</p>
        </div>
      </div>
      <div class="preview-body">
        <div class="preview-grid">
          ${fields.map(([l, v]) => `<div class="preview-field"><label>${escapeHtml(l)}</label><span>${escapeHtml(v)}</span></div>`).join("")}
        </div>
      </div>
      <div class="preview-footer">
        <button class="btn btn-secondary" data-action="close">Close</button>
        <button class="btn btn-primary" data-action="download">
          <svg viewBox="0 0 20 20" fill="currentColor" width="14" height="14"><path fill-rule="evenodd" d="M3 17a1 1 0 011-1h12a1 1 0 110 2H4a1 1 0 01-1-1zm3.293-7.707a1 1 0 011.414 0L9 10.586V3a1 1 0 112 0v7.586l1.293-1.293a1 1 0 111.414 1.414l-3 3a1 1 0 01-1.414 0l-3-3a1 1 0 010-1.414z" clip-rule="evenodd"/></svg>
          ${dlLabel}
        </button>
      </div>
    </div>`;
    document.body.append(overlay);
    installModal(overlay, overlay.querySelector(".preview-card"));
    overlay.querySelector('[data-action="close"]').addEventListener("click", () => overlay.remove());
    overlay.querySelector('[data-action="download"]').addEventListener("click", () => downloadPdf(idCardUrl));
    overlay.addEventListener("click", (e) => { if (e.target === overlay) overlay.remove(); });
  }

  /* ---- Breadcrumb map ---- */
  const breadcrumbs = {
    dashboard: "Workforce360 · Overview",
    associates: "Workforce360 · Associate Records",
    attendance: "Workforce360 · Attendance Overview",
    "gate-scanner": "Workforce360 · Gate Scanner",
    visitors: "Workforce360 · Visitor Management",
    "gate-history": "Workforce360 · Gate Audit",
    canteen: "Workforce360 · Canteen",
    "canteen-transactions": "Workforce360 · Canteen Transactions",
  };

  /* ---- Page Navigation ---- */
  const pages = $$(".page");
  let associatePage = 1, visitorPage = 1;
  const listPageSize = 25;
  const loaders = {
    dashboard: loadDashboard, associates: loadAssociates, visitors: loadVisitors,
    "gate-history": loadGateHistory, "canteen-transactions": loadCanteenTransactions,
    "gate-scanner": loadGateRecent, canteen: loadCanteenRecent,
  };

  const activeQrScanners = new Map();
  const scanTransactions = new Map();
  const uncertainScans = new Set();
  let currentPage = "";
  const loadVersions = new Map();
  const readControllers = new Map();
  function beginLoad(name) {
    readControllers.get(name)?.abort();
    const controller = new AbortController();
    readControllers.set(name, controller);
    const version = (loadVersions.get(name) || 0) + 1;
    loadVersions.set(name, version);
    const current = () => !controller.signal.aborted && loadVersions.get(name) === version;
    current.signal = controller.signal;
    return current;
  }
  const scanPrefix = formId => formId === "gate-form" ? "gate" : "canteen";

  function stopQrScanner(formId) {
    const scanner = activeQrScanners.get(formId);
    if (scanner) {
      activeQrScanners.delete(formId);
      scanner.state = "STOPPED";
      clearTimeout(scanner.timer);
      scanner.decodeAbort?.abort();
      scanner.stream?.getTracks().forEach(track => track.stop());
      scanner.video.pause();
      scanner.video.srcObject = null;
      scanner.video.hidden = true;
      scanner.close?.remove();
    }
    const button = $('[data-qr-start="' + formId + '"]');
    if (button) button.textContent = "Start QR Scan";
    const status = $("#" + scanPrefix(formId) + "-qr-status");
    if (status) status.textContent = uncertainScans.has(formId) ? "Connection Error" : "Camera Off";
  }

  function stopAllCameras() {
    cameraLifecycle++;
    for (const formId of [...activeQrScanners.keys()]) stopQrScanner(formId);
    for (const close of [...photoCameraClosers]) close();
  }

  document.addEventListener("workforce-access-denied", stopAllCameras);
  window.addEventListener("pagehide", () => {
    stopAllCameras();
    $$("[data-object-url]").forEach(clearPhotoPreview);
  });
  $("#logout")?.addEventListener("click", stopAllCameras);

  function openPage(name) {
    stopAllCameras();
    clearTimeout(dashboardRefreshTimer);
    for (const controller of readControllers.values()) controller.abort();
    readControllers.clear();
    if (currentPage) loadVersions.set(currentPage, (loadVersions.get(currentPage) || 0) + 1);
    currentPage = name;
    pages.forEach(p => { p.hidden = p.id !== `page-${name}`; });
    $$(".navitem").forEach(b => b.classList.toggle("active", b.dataset.page === name));
    const bc = $("#header-breadcrumb");
    if (bc) bc.textContent = breadcrumbs[name] || "Workforce360";
    closeSidebar();
    try { sessionStorage.setItem("wf-page", name); } catch {}
    loaders[name]?.();
  }

  $$("[data-page]").forEach(b => b.addEventListener("click", () => openPage(b.dataset.page)));
  $$("[data-refresh]").forEach(b => b.addEventListener("click", () => loaders[b.dataset.refresh]?.()));
  $("#logout")?.addEventListener("click", async () => {
    try { await api("/api/auth/logout", { method: "POST" }); } finally { location.href = "/"; }
  });
  $("#associate-search")?.addEventListener("input", debounce(() => { associatePage = 1; loadAssociates(); }, 250));
  $("#visitor-search")?.addEventListener("input", debounce(() => { visitorPage = 1; loadVisitors(); }, 250));
  $("#visitor-status")?.addEventListener("change", () => { visitorPage = 1; loadVisitors(); });

  const transactionFilterIds = {
    gate: ["gate-date-mode", "gate-start-date", "gate-end-date", "gate-selected-date", "gate-month", "gate-year",
      "gate-person-search", "gate-result-filter", "gate-event-filter", "gate-type-filter", "gate-presence-filter"],
    canteen: ["canteen-date-mode", "canteen-start-date", "canteen-end-date", "canteen-selected-date", "canteen-month",
      "canteen-year", "canteen-person-search", "canteen-result-filter", "canteen-type-filter", "canteen-meal-filter"],
    visitor: ["visitor-date-mode", "visitor-start-date", "visitor-end-date", "visitor-selected-date", "visitor-month",
      "visitor-year", "visitor-search", "visitor-status"],
  };
  const transactionFilterStorageKeys = {
    gate: "wf-gate-transaction-filters-v2",
    canteen: "wf-canteen-transaction-filters",
    visitor: "wf-visitor-management-filters",
  };

  function syncDateFilterFields(prefix) {
    const mode = $(`#${prefix}-date-mode`)?.value || "today";
    $$(`[data-date-filter-fields="${prefix}"]`).forEach((fields) => {
      fields.hidden = fields.dataset.dateMode !== mode;
    });
  }

  function showDateFilterError(prefix, message = "") {
    const error = $(`#${prefix}-date-error`);
    if (!error) return;
    error.textContent = message;
    error.hidden = !message;
  }

  function initializeTransactionDateFilter(prefix) {
    const root = $(`[data-transaction-date-filter="${prefix}"]`);
    if (!root) return;
    const today = root.dataset.today;
    $(`#${prefix}-date-mode`).value = "today";
    $(`#${prefix}-selected-date`).value = today;
    $(`#${prefix}-month`).value = String(Number(today.slice(5, 7)));
    $(`#${prefix}-year`).value = today.slice(0, 4);
    try {
      const saved = JSON.parse(sessionStorage.getItem(transactionFilterStorageKeys[prefix]) || "{}");
      for (const id of transactionFilterIds[prefix]) {
        const control = $(`#${id}`);
        if (control && typeof saved[id] === "string") control.value = saved[id];
      }
    } catch {}
    syncDateFilterFields(prefix);
  }

  function saveTransactionFilterState(prefix) {
    const state = {};
    transactionFilterIds[prefix].forEach((id) => {
      const control = $(`#${id}`);
      if (control) state[id] = control.value;
    });
    try { sessionStorage.setItem(transactionFilterStorageKeys[prefix], JSON.stringify(state)); } catch {}
  }

  function buildTransactionDateParams(prefix) {
    const mode = $(`#${prefix}-date-mode`)?.value || "today";
    const params = new URLSearchParams({ date_mode: mode });
    if (mode === "custom_range") {
      const start = $(`#${prefix}-start-date`).value;
      const end = $(`#${prefix}-end-date`).value;
      if (!start || !end) return { params, error: "Select both a Start Date and an End Date." };
      if (end < start) return { params, error: "End Date must be the same as or later than Start Date." };
      params.set("start_date", start);
      params.set("end_date", end);
    } else if (mode === "day") {
      const selected = $(`#${prefix}-selected-date`).value;
      if (!selected) return { params, error: "Select a date." };
      params.set("selected_date", selected);
    } else if (mode === "month") {
      const month = $(`#${prefix}-month`).value;
      const year = $(`#${prefix}-year`).value;
      if (!month || !year || !Number.isInteger(Number(year)) || Number(year) < 1 || Number(year) > 9999) {
        return { params, error: "Select a valid month and year." };
      }
      params.set("month", month);
      params.set("year", year);
    } else if (mode !== "today" && mode !== "yesterday") {
      return { params, error: "Select a valid date filter option." };
    }
    return { params, error: "" };
  }

  function appliedDatePeriod(prefix) {
    const mode = $(`#${prefix}-date-mode`).value;
    const root = $(`[data-transaction-date-filter="${prefix}"]`);
    const today = root.dataset.today;
    if (mode === "today") return `Today (${today})`;
    if (mode === "yesterday") {
      const [year, month, day] = today.split("-").map(Number);
      const yesterday = new Date(Date.UTC(year, month - 1, day - 1)).toISOString().slice(0, 10);
      return `Yesterday (${yesterday})`;
    }
    if (mode === "custom_range") return `${$(`#${prefix}-start-date`).value} – ${$(`#${prefix}-end-date`).value}`;
    if (mode === "day") return `Day (${$(`#${prefix}-selected-date`).value})`;
    const monthName = $(`#${prefix}-month`).selectedOptions[0]?.textContent || "Month";
    return `${monthName} ${$(`#${prefix}-year`).value}`;
  }

  function setAppliedDatePeriod(prefix) {
    const period = $(`#${prefix}-applied-period`);
    if (period) period.textContent = `Applied period: ${appliedDatePeriod(prefix)}`;
  }

  ["gate", "canteen", "visitor"].forEach((prefix) => {
    initializeTransactionDateFilter(prefix);
    $(`#${prefix}-date-mode`)?.addEventListener("change", () => {
      syncDateFilterFields(prefix);
      showDateFilterError(prefix);
    });
    $(`#${prefix}-apply-date`)?.addEventListener("click", () => {
      if (prefix === "gate") loadGateHistory();
      else if (prefix === "canteen") loadCanteenTransactions();
      else { visitorPage = 1; loadVisitors(); }
    });
  });

  function resetTransactionFilters(prefix) {
    const root = $(`[data-transaction-date-filter="${prefix}"]`);
    $(`#${prefix}-date-mode`).value = "today";
    $(`#${prefix}-start-date`).value = "";
    $(`#${prefix}-end-date`).value = "";
    $(`#${prefix}-selected-date`).value = root.dataset.today;
    $(`#${prefix}-month`).value = String(Number(root.dataset.today.slice(5, 7)));
    $(`#${prefix}-year`).value = root.dataset.today.slice(0, 4);
    transactionFilterIds[prefix].slice(6).forEach((id) => {
      const control = $(`#${id}`);
      if (control) control.value = "";
    });
    syncDateFilterFields(prefix);
    showDateFilterError(prefix);
    if (prefix === "gate") loadGateHistory();
    else if (prefix === "canteen") loadCanteenTransactions();
    else { visitorPage = 1; loadVisitors(); }
  }

  $("#gate-filter-reset")?.addEventListener("click", () => resetTransactionFilters("gate"));
  $("#canteen-filter-reset")?.addEventListener("click", () => resetTransactionFilters("canteen"));
  $("#visitor-filter-reset")?.addEventListener("click", () => resetTransactionFilters("visitor"));
  $("#gate-person-search")?.addEventListener("input", debounce(loadGateHistory, 250));
  $("#canteen-person-search")?.addEventListener("input", debounce(loadCanteenTransactions, 250));
  $("#gate-result-filter")?.addEventListener("change", loadGateHistory);
  $("#gate-event-filter")?.addEventListener("change", loadGateHistory);
  $("#gate-type-filter")?.addEventListener("change", loadGateHistory);
  $("#gate-presence-filter")?.addEventListener("change", loadGateHistory);
  $("#canteen-date")?.addEventListener("change", loadCanteenTransactions);
  $("#canteen-result-filter")?.addEventListener("change", loadCanteenTransactions);
  $("#canteen-type-filter")?.addEventListener("change", loadCanteenTransactions);
  $("#canteen-meal-filter")?.addEventListener("change", loadCanteenTransactions);

  /* ---- Manual Exit: people inside + manual ID entry ---- */
  const manualExitButton = $("#manual-exit-btn");
  const manualExitPolicy = {
    associateFrom: manualExitButton?.dataset.associateFrom || "22:00",
    visitorFrom: manualExitButton?.dataset.visitorFrom || "20:00",
    systemExitAt: manualExitButton?.dataset.systemExitAt || "03:00",
  };

  function openManualExitDialog() {
    const overlay = document.createElement("div");
    overlay.className = "confirm-overlay";
    const dialog = document.createElement("div");
    dialog.className = "confirm-dialog manual-exit-dialog";
    dialog.setAttribute("role", "alertdialog");
    dialog.setAttribute("aria-modal", "true");
    dialog.setAttribute("aria-labelledby", "manual-exit-title");
    dialog.style.cssText = "max-width:900px;width:min(900px,95vw);max-height:92vh;overflow:auto;display:flex;flex-direction:column;gap:10px";

    const heading = document.createElement("h3");
    heading.id = "manual-exit-title";
    heading.textContent = "Manual Exit";
    const description = document.createElement("p");
    description.textContent = `Associates may exit from ${manualExitPolicy.associateFrom} site time; visitors from ${manualExitPolicy.visitorFrom} site time. Anyone still inside at ${manualExitPolicy.systemExitAt} is exited automatically (System Exit).`;

    /* Feedback must stay the first role=alert inside the dialog. */
    const feedback = document.createElement("div");
    feedback.setAttribute("role", "alert");
    feedback.hidden = true;
    function showFeedback(message, isError) {
      feedback.textContent = message;
      feedback.className = isError ? "transaction-filter-error" : "manual-exit-success";
      feedback.style.cssText = isError
        ? ""
        : "padding:8px 10px;border-radius:6px;background:rgba(22,163,74,.12);color:#15803d;font-size:13px";
      feedback.hidden = false;
    }

    /* People inside */
    const listHeader = document.createElement("div");
    listHeader.style.cssText = "display:flex;flex-wrap:wrap;gap:8px;align-items:center";
    const listTitle = document.createElement("b");
    listTitle.textContent = "People inside";
    const search = document.createElement("input");
    search.type = "search";
    search.className = "filter-input";
    search.placeholder = "Filter by name, ID or number…";
    search.setAttribute("aria-label", "Filter people inside");
    const typeFilter = document.createElement("select");
    typeFilter.className = "filter-input";
    typeFilter.setAttribute("aria-label", "Filter people inside by type");
    [["", "All types"], ["ASSOCIATE", "Associates"], ["VISITOR", "Visitors"]].forEach(([value, text]) => {
      const option = document.createElement("option");
      option.value = value;
      option.textContent = text;
      typeFilter.append(option);
    });
    const refreshList = mkButton("Refresh list", "btn btn-secondary btn-xs", () => loadInside());
    const listStatus = document.createElement("span");
    listStatus.setAttribute("role", "status");
    listStatus.style.cssText = "font-size:12px;color:var(--text-3);margin-left:auto";
    listHeader.append(listTitle, search, typeFilter, refreshList, listStatus);

    const tableWrap = document.createElement("div");
    tableWrap.className = "table-wrap";
    tableWrap.style.cssText = "max-height:340px;overflow:auto";
    const table = document.createElement("table");
    table.setAttribute("aria-label", "People currently inside");
    const thead = document.createElement("thead");
    const headRow = document.createElement("tr");
    ["Photo", "Name", "Type", "ID / No.", "Entry time", "Status", "Action"].forEach(label => {
      const th = document.createElement("th");
      th.textContent = label;
      headRow.append(th);
    });
    thead.append(headRow);
    const tbody = document.createElement("tbody");
    table.append(thead, tbody);
    tableWrap.append(table);

    /* Manual ID entry (lost card / USB scanner) */
    const group = document.createElement("div");
    group.className = "form-group";
    group.style.margin = "4px 0 0";
    const label = document.createElement("label");
    label.className = "form-label";
    label.textContent = "Or enter / scan an ID";
    const inputRow = document.createElement("div");
    inputRow.style.cssText = "display:flex;gap:8px;align-items:center";
    const input = document.createElement("input");
    input.className = "form-input";
    input.type = "text";
    input.autocomplete = "off";
    input.autocapitalize = "characters";
    input.placeholder = "WFQ-… / WF-A-… / VIS-… / WFQR…";
    input.setAttribute("aria-label", "Current Associate ID, Associate No., Visitor ID, or QR credential");
    input.style.flex = "1";
    const submit = mkButton("Process Exit", "btn btn-primary", () => processExit(input.value.trim(), submit, true));
    inputRow.append(input, submit);
    label.append(inputRow);
    group.append(label);

    const actions = document.createElement("div");
    actions.className = "confirm-actions";
    const close = mkButton("Close", "btn btn-secondary", () => { if (!busy) overlay.remove(); });
    actions.append(close);

    dialog.append(heading, description, feedback, listHeader, tableWrap, group, actions);
    overlay.append(dialog);
    document.body.append(overlay);
    installModal(overlay, dialog, () => { if (!busy) overlay.remove(); });
    overlay.addEventListener("click", (event) => { if (event.target === overlay && !busy) overlay.remove(); });
    input.addEventListener("keydown", (event) => {
      if (event.key === "Enter") {
        event.preventDefault();
        submit.click();
      }
    });
    search.addEventListener("input", renderInside);
    typeFilter.addEventListener("change", renderInside);
    input.focus();

    let insideItems = [];
    let busy = false;

    function renderInside() {
      const term = search.value.trim().toLowerCase();
      const type = typeFilter.value;
      const visible = insideItems.filter(item =>
        (!type || item.person_type === type) &&
        (!term || [item.name, item.person_id, item.number].some(v => String(v || "").toLowerCase().includes(term))));
      tbody.replaceChildren();
      listStatus.textContent = `${visible.length} of ${insideItems.length} inside`;
      if (!visible.length) {
        const tr = document.createElement("tr");
        const td = document.createElement("td");
        td.colSpan = 7;
        td.className = "empty-state";
        td.style.padding = "24px";
        td.textContent = insideItems.length ? "No people match the filter." : "Nobody is currently inside.";
        tr.append(td);
        tbody.append(tr);
        return;
      }
      visible.forEach(item => {
        const tr = document.createElement("tr");
        const photoTd = document.createElement("td");
        if (item.photo_url) {
          const img = document.createElement("img");
          img.className = "cell-thumb";
          img.src = item.photo_url;
          img.alt = item.name || "";
          img.loading = "lazy";
          photoTd.append(img);
        } else {
          photoTd.textContent = "—";
        }
        tr.append(photoTd);
        cell(tr, item.name || "—", "cell-strong");
        const typeTd = document.createElement("td");
        typeTd.append(makeBadge(item.person_type, String(item.person_type || "unknown").toLowerCase()));
        tr.append(typeTd);
        const idTd = cell(tr, item.person_id, "cell-mono");
        if (item.number) {
          const small = document.createElement("small");
          small.style.display = "block";
          small.textContent = item.number;
          idTd.append(small);
        }
        const timeTd = cell(tr, fmt(item.entry_time));
        if (item.pending_system_exit) {
          timeTd.append(" ", makeBadge("Pending System Exit", "rejected"));
        }
        const statusTd = document.createElement("td");
        statusTd.append(makeBadge(item.status || "Record unavailable", item.status === "Active" ? "accepted" : "rejected"));
        tr.append(statusTd);
        const actionTd = document.createElement("td");
        const exitButton = mkButton("Exit", "btn btn-primary btn-xs", () => processExit(item.person_id, exitButton, false));
        exitButton.setAttribute("aria-label", `Exit ${item.name || item.person_id}`);
        if (!item.manual_exit_available) {
          exitButton.disabled = true;
          if (item.status && item.status !== "Active") {
            exitButton.title = `${item.status} — will be exited automatically at ${manualExitPolicy.systemExitAt} (System Exit).`;
          } else if (item.pending_system_exit) {
            exitButton.title = "Entry belongs to an ended business day — System Exit pending.";
          } else {
            exitButton.title = `Manual exit available from ${item.manual_exit_available_from} site time.`;
          }
        }
        actionTd.append(exitButton);
        tr.append(actionTd);
        tbody.append(tr);
      });
    }

    async function loadInside() {
      listStatus.textContent = "Loading people inside…";
      try {
        const data = await api("/api/gate/inside");
        insideItems = data?.items || [];
        if (data?.policy) {
          manualExitPolicy.associateFrom = data.policy.associate_from || manualExitPolicy.associateFrom;
          manualExitPolicy.visitorFrom = data.policy.visitor_from || manualExitPolicy.visitorFrom;
          manualExitPolicy.systemExitAt = data.policy.system_exit_at || manualExitPolicy.systemExitAt;
        }
        renderInside();
      } catch (error) {
        listStatus.textContent = error.message || "Could not load people inside.";
      }
    }

    async function processExit(identity, trigger, fromInput) {
      if (!identity) {
        showFeedback("Enter or scan a current identity to continue.", true);
        input.focus();
        return;
      }
      const selected = insideItems.find(item => item.person_id === identity);
      const personLabel = selected ? `${selected.name || identity} (${selected.person_type.toLowerCase()})` : identity;
      if (!window.confirm(`Record a Manual Exit for ${personLabel}?`)) return;
      if (busy) return;
      busy = true;
      const originalLabel = trigger.textContent;
      btnLoad(trigger, true);
      trigger.textContent = "Processing…";
      if (fromInput) input.disabled = true;
      try {
        const result = await api("/api/gate/manual-exit", {
          method: "POST",
          body: JSON.stringify({ identity }),
        });
        renderGateResult(result);
        beep(result.accepted);
        const personLabel = result.person
          ? `${result.person.name} (${String(result.person.person_type).toLowerCase()}) — `
          : "";
        const message = `${personLabel}${result.message || result.reason}`;
        showFeedback(message, !result.accepted);
        notice(message, !result.accepted);
        if (result.accepted) {
          if (fromInput) input.value = "";
          await Promise.all([loadGateRecent(), loadInside()]);
        }
      } catch (error) {
        const message = error.message || "Manual exit could not be completed.";
        showFeedback(message, true);
        notice(message, true);
      } finally {
        busy = false;
        if (trigger.isConnected) {
          btnLoad(trigger, false);
          trigger.textContent = originalLabel;
        }
        if (overlay.isConnected) {
          input.disabled = false;
          if (fromInput) input.focus();
        }
      }
    }

    loadInside();
  }

  manualExitButton?.addEventListener("click", openManualExitDialog);

  /* ---- Pagination builder ---- */
  function renderPagination(target, page, total, size, change) {
    const box = $(target);
    if (!box) return;
    box.replaceChildren();
    const first = total ? (page - 1) * size + 1 : 0;
    const last = Math.min(page * size, total);
    const label = document.createElement("span");
    label.textContent = `Showing ${first}–${last} of ${total}`;
    box.append(label);
    const controls = document.createElement("div");
    controls.className = "pagination-controls";
    const prev = mkButton("← Previous", "btn btn-secondary btn-xs", () => change(page - 1));
    prev.disabled = page <= 1;
    const cur = document.createElement("span");
    cur.textContent = `Page ${page}`;
    cur.style.cssText = "font-weight:600;color:var(--text-1)";
    const next = mkButton("Next →", "btn btn-secondary btn-xs", () => change(page + 1));
    next.disabled = page * size >= total;
    controls.append(prev, cur, next);
    box.append(controls);
  }

  /* ---- Camera QR scanners ---- */
  function showUncertainScan(formId) {
    uncertainScans.add(formId);
    rememberScan(formId, true);
    const form = $("#" + formId);
    let warning = form.querySelector(".scan-warning");
    if (warning) return;
    warning = document.createElement("div");
    warning.className = "scan-warning";
    warning.setAttribute("role", "alert");
    const message = document.createElement("p");
    message.textContent = "The transaction outcome is unknown. Check Today's Activity before scanning again.";
    const acknowledge = mkButton("I verified recent activity", "btn btn-secondary", () => {
      confirmAction("Verify transaction", "Have you checked recent activity and confirmed it is safe to continue?", "Continue", () => {
        uncertainScans.delete(formId);
        rememberScan(formId, false);
        warning.remove();
        const scanner = activeQrScanners.get(formId);
        if (scanner) {
          scanner.paused = false;
          scanner.state = "WAITING_FOR_QR_REMOVAL";
        }
        $("#" + scanPrefix(formId) + "-qr-status").textContent = scanner ? "Remove QR Code" : "Camera Off";
      });
    });
    warning.append(message, acknowledge);
    form.append(warning);
  }

  function rememberScan(formId, pending) {
    try {
      const key = "wf-pending-scan-" + formId;
      if (pending) sessionStorage.setItem(key, "1");
      else sessionStorage.removeItem(key);
    } catch {}
  }

  async function submitScan(formId, qrCode) {
    if (!qrCode || scanTransactions.has(formId) || uncertainScans.has(formId)) return;
    const prefix = scanPrefix(formId);
    const render = prefix === "gate" ? renderGateResult : renderCanteenResult;
    const refresh = prefix === "gate" ? loadGateRecent : loadCanteenRecent;
    scanTransactions.set(formId, true);
    rememberScan(formId, true);
    try {
      const result = await api("/api/" + prefix + "/scan", {
        method: "POST", body: JSON.stringify({ qr_code: qrCode })
      });
      if (!result || typeof result.accepted !== "boolean") throw new Error("Unexpected scan response.");
      rememberScan(formId, false);
      render(result);
      beep(result.accepted);
      $("#" + formId)?.reset();
      if ($("#page-" + (prefix === "gate" ? "gate-scanner" : "canteen"))?.hidden)
        notice(result.accepted ? "Scan accepted." : "Scan rejected.", !result.accepted);
      await refresh();
    } catch (error) {
      if (error.status === 401 || error.status === 403 || error.status === 422 || error.status === 400) {
        rememberScan(formId, false);
        notice(error.message, true);
      } else {
        const scanner = activeQrScanners.get(formId);
        if (scanner) scanner.paused = true;
        showUncertainScan(formId);
        await refresh();
      }
    } finally {
      scanTransactions.delete(formId);
    }
  }

  for (const formId of ["gate-form", "canteen-form"]) {
    const form = $("#" + formId);
    const button = $('[data-qr-start="' + formId + '"]');
    const prefix = scanPrefix(formId);
    const video = $("#" + prefix + "-qr-preview");
    const status = $("#" + prefix + "-qr-status");
    try {
      if (form && sessionStorage.getItem("wf-pending-scan-" + formId)) showUncertainScan(formId);
    } catch {}
    form?.addEventListener("submit", event => {
      event.preventDefault();
      submitScan(formId, new FormData(form).get("qr_code"));
    });
    button?.addEventListener("click", async () => {
      if (activeQrScanners.has(formId)) { stopQrScanner(formId); return; }
      if (uncertainScans.has(formId)) { status.textContent = "Connection Error"; return; }
      if (!navigator.mediaDevices?.getUserMedia) {
        status.textContent = "Camera unavailable. Use a secure connection and supported browser.";
        return;
      }
      stopAllCameras();
      const scanner = { state: "STARTING", video, stream: null, timer: null, blocked: new Map(), paused: false };
      activeQrScanners.set(formId, scanner);
      const current = () => activeQrScanners.get(formId) === scanner;
      status.textContent = "Starting Camera";
      button.textContent = "Stop QR Scan";
      scanner.close = closeButton("Close camera", () => stopQrScanner(formId));
      scanner.close.classList.add("scanner-close");
      form.prepend(scanner.close);
      try {
        if ("BarcodeDetector" in window) {
          try { scanner.detector = new BarcodeDetector({ formats: ["qr_code"] }); } catch {}
        }
        const stream = await navigator.mediaDevices.getUserMedia({
          video: { facingMode: { ideal: "environment" } }, audio: false
        });
        if (!current()) { stream.getTracks().forEach(track => track.stop()); return; }
        scanner.stream = stream;
        stream.getVideoTracks().forEach(track => track.addEventListener("ended", () => {
          if (current()) { stopQrScanner(formId); status.textContent = "Camera disconnected"; }
        }));
        video.srcObject = stream;
        video.hidden = false;
        await video.play();
        if (!current()) return;
        const canvas = document.createElement("canvas");
        const context = canvas.getContext("2d");
        scanner.state = "READY";
        status.textContent = "Ready for Next QR";
        let failures = 0;
        const schedule = () => {
          if (current()) scanner.timer = setTimeout(scanFrame, scanner.detector ? 200 : 700);
        };
        async function scanFrame() {
          if (!current()) return;
          if (scanner.paused || scanTransactions.has(formId)) { schedule(); return; }
          try {
            let values;
            if (scanner.detector) {
              try {
                const codes = await scanner.detector.detect(video);
                values = codes.map(code => code.rawValue?.trim()).filter(Boolean);
              } catch {
                if (!current()) return;
                scanner.detector = null;
                schedule(); return;
              }
            } else if (video.videoWidth && video.videoHeight && context) {
              const scale = Math.min(1, 640 / video.videoWidth, 480 / video.videoHeight);
              canvas.width = Math.max(1, Math.round(video.videoWidth * scale));
              canvas.height = Math.max(1, Math.round(video.videoHeight * scale));
              context.drawImage(video, 0, 0, canvas.width, canvas.height);
              const blob = await new Promise(resolve => canvas.toBlob(resolve, "image/jpeg", 0.7));
              if (!current()) return;
              if (!blob) throw new Error("Camera frame unavailable.");
              const frame = new FormData();
              frame.append("frame", blob, "qr-frame.jpg");
              scanner.decodeAbort = new AbortController();
              const decoded = await api("/api/qr/decode", {
                method: "POST", body: frame, signal: scanner.decodeAbort.signal
              });
              values = decoded?.qr_code ? [decoded.qr_code.trim()] : [];
            } else { schedule(); return; }
            if (!current()) return;
            failures = 0;
            const visible = new Set(values);
            for (const [value, missing] of scanner.blocked) {
              if (visible.has(value)) scanner.blocked.set(value, 0);
              else if (missing >= 1) scanner.blocked.delete(value);
              else scanner.blocked.set(value, missing + 1);
            }
            const next = [...visible].find(value => !scanner.blocked.has(value));
            if (next) {
              scanner.blocked.set(next, 0);
              scanner.state = "PROCESSING";
              status.textContent = "Processing Scan";
              await submitScan(formId, next);
              if (!current()) return;
            }
            if (!scanner.paused) {
              scanner.state = scanner.blocked.size ? "WAITING_FOR_QR_REMOVAL" : "READY";
              status.textContent = scanner.blocked.size ? "Remove QR Code" : "Ready for Next QR";
            } else status.textContent = "Connection Error";
          } catch (error) {
            if (!current()) return;
            if (error.status === 401 || error.status === 403 || ++failures >= 3) {
              stopQrScanner(formId);
              status.textContent = "Connection Error";
              notice("QR decoder unavailable. Check the connection and restart the camera.", true);
              return;
            }
          }
          schedule();
        }
        schedule();
      } catch (error) {
        if (!current()) return;
        stopQrScanner(formId);
        status.textContent = error?.name === "NotAllowedError" ? "Camera Permission Denied" : "Camera unavailable";
      }
    });
  }

  /* ================================================================
     Data Loaders
     ================================================================ */

  let dashboardRefreshTimer = null;
  async function loadDashboard() {
    const current = beginLoad("dashboard");
    try {
      const summary = await api("/api/summary", { signal: current.signal });
      if (!current() || currentPage !== "dashboard") return;
      $("#dash-total").textContent = summary.total;
      $("#dash-active").textContent = summary.active;
      $("#dash-inactive").textContent = summary.inactive;
      $("#daily-associates-onsite").textContent = summary.associates_on_site;
      $("#daily-visitors-onsite").textContent = summary.visitors_on_site;
      $("#daily-canteen-transactions").textContent = summary.canteen_transactions;
      $("#daily-visitors-today").textContent = summary.visitors_today;
      const date = $("#daily-activity-date");
      if (date) date.textContent = summary.date_label;
      clearTimeout(dashboardRefreshTimer);
      dashboardRefreshTimer = window.setTimeout(loadDashboard, summary.refresh_after_ms);
    } catch (e) {
      if (!current() || currentPage !== "dashboard") return;
      dashboardRefreshTimer = window.setTimeout(loadDashboard, 60_000);
      notice(e.message, true);
    }
  }

  async function loadAssociates() {
    const current = beginLoad("associates");
    try {
      const q = new URLSearchParams({ page: String(associatePage), page_size: String(listPageSize) });
      const term = $("#associate-search")?.value.trim();
      if (term) q.set("contact_no", term);
      const data = await api(`/api/associates?${q}`, { signal: current.signal });
      if (!current()) return;
      $("#associate-total").textContent = data.total;
      $("#associate-active").textContent = data.active;
      $("#associate-inactive").textContent = data.inactive;
      renderPagination("#associate-page", associatePage, data.total, listPageSize, (p) => { associatePage = p; loadAssociates(); });
      if (!data.items.length) {
        setRows("#associate-rows", []);
        const empty = document.createElement("tr");
        const td = document.createElement("td"); td.colSpan = 11;
        td.className = "empty-state"; td.style.padding = "40px";
        td.textContent = "No associates found.";
        empty.append(td);
        $("#associate-rows")?.append(empty);
        return;
      }
      setRows("#associate-rows", data.items.map(a => {
        const tr = document.createElement("tr");
        const photoTd = document.createElement("td");
        const img = document.createElement("img");
        img.className = "cell-thumb"; img.src = a.photo_url; img.alt = `${a.name}`;
        img.loading = "lazy";
        photoTd.append(img); tr.append(photoTd);
        cell(tr, a.associate_id, "cell-mono");
        cell(tr, a.associate_no, "cell-mono");
        cell(tr, a.name, "cell-strong");
        cell(tr, a.contractor_name);
        cell(tr, a.joining_date);
        cell(tr, a.contact_no);
        cell(tr, a.emergency_contact);
        cell(tr, a.aadhaar_masked, "cell-mono");
        const statusTd = document.createElement("td");
        statusTd.append(makeBadge(a.status, a.status.toLowerCase()));
        tr.append(statusTd);
        const actions = document.createElement("td");
        actions.className = "cell-actions";
        actions.append(mkLink("ID Card", `/api/associates/${encodeURIComponent(a.associate_id)}/id-card`));
        const replaceCredentials = mkButton(
          "Replace ID & QR", "btn btn-secondary btn-xs",
          () => replaceAssociateCredentials(a),
        );
        if (a.status !== "Active") {
          replaceCredentials.disabled = true;
          replaceCredentials.title = "Activate the associate before replacing credentials.";
        }
        actions.append(replaceCredentials);
        actions.append(mkButton(
          a.status === "Active" ? "Deactivate" : "Activate",
          `btn btn-secondary btn-xs`,
          () => {
            const newStatus = a.status === "Active" ? "Inactive" : "Active";
            const action = async () => {
              try {
                await api(`/api/associates/${encodeURIComponent(a.associate_id)}/status`, {
                  method: "POST",
                  body: JSON.stringify({ status: newStatus }),
                });
                loadAssociates();
                notice(`Associate ${a.name} ${newStatus === "Active" ? "activated" : "deactivated"}.`);
              } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
            };
            if (newStatus === "Inactive") {
      confirmAction(
                "Deactivate Associate",
                `Are you sure you want to deactivate ${a.name} (${a.associate_no})? They will not be able to enter the facility.`,
                "Deactivate",
                action
              );
            } else {
              action();
            }
          }
        ));
        tr.append(actions);
        return tr;
      }));
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  /* ---- Associate Registration ---- */
  $("#associate-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submit = $('button[type="submit"]', form);
    btnLoad(submit, true);
    try {
      const fd = uppercaseFormData(new FormData(form));
      const result = await api("/api/associates", { method: "POST", body: fd });
      form.reset();
      const preview = $("#wf-photo-preview"); clearPhotoPreview(preview);
      $("#associate-register-panel")?.setAttribute("hidden", "");
      notice(`Associate registered — ID: ${result.associate_id}, Number: ${result.associate_no}`);
      showPreview("associate", result);
      loadAssociates();
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
    finally { btnLoad(submit, false); }
  });

  /* ---- Gate ---- */
  async function loadGateRecent() {
    const current = beginLoad("gate-recent");
    try {
      const data = await api("/api/gate/transactions?today_only=1&page=1&page_size=10", { signal: current.signal });
      if (!current()) return;
      renderGateFeed("#gate-recent", data.items);
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  async function loadGateHistory() {
    const current = beginLoad("gate-history");
    try {
      const dateFilter = buildTransactionDateParams("gate");
      showDateFilterError("gate", dateFilter.error);
      if (dateFilter.error) return;
      const q = new URLSearchParams({ page: "1", page_size: "100" });
      dateFilter.params.forEach((value, key) => q.set(key, value));
      const r = $("#gate-result-filter")?.value;
      const eventType = $("#gate-event-filter")?.value, personType = $("#gate-type-filter")?.value;
      const presence = $("#gate-presence-filter")?.value;
      const personId = $("#gate-person-search")?.value.trim();
      if (personId) q.set("person_id", personId);
      if (r) q.set("result", r);
      if (eventType) q.set("event_type", eventType);
      if (personType) q.set("person_type", personType);
      if (presence) q.set("presence", presence);
      const reportQuery = new URLSearchParams(dateFilter.params);
      const [data, report] = await Promise.all([
        api(`/api/gate/transactions?${q}`, { signal: current.signal }),
        api(`/api/gate/report?${reportQuery}`, { signal: current.signal }),
      ]);
      if (!current()) return;
      renderGateTableRows("#gate-history-rows", data.items);
      const counts = $("#gate-history-counts");
      if (counts) counts.replaceChildren(
        makeStatCard("Entries", report.accepted_entries, "green"),
        makeStatCard("Exits", report.accepted_exits, "blue"),
        makeStatCard("Associates Inside", report.estimated_associates_inside ?? report.estimated_workers_inside, "red"),
        makeStatCard("Visitors Inside", report.estimated_visitors_inside, "blue"),
      );
      saveTransactionFilterState("gate");
      setAppliedDatePeriod("gate");
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  function renderGateFeed(target, rows) {
    const container = $(target);
    if (!container) return;
    container.replaceChildren();
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "feed-empty"; empty.textContent = "No transactions yet today.";
      container.append(empty); return;
    }
    rows.forEach(t => {
      const item = document.createElement("div");
      item.className = "feed-item";
      const left = document.createElement("div");
      left.className = "feed-item-left";
      const info = document.createElement("div");
      const b = document.createElement("b"); b.textContent = t.name || t.person_id;
      const small = document.createElement("small"); small.textContent = fmtTime(t.scan_timestamp);
      info.append(b, small);
      left.append(info);
      const badge = makeBadge(
        t.validation_result === "ACCEPTED" ? (t.event_type || "OK") : "REJECTED",
        t.validation_result === "ACCEPTED" ? (t.event_type === "EXIT" ? "exit" : "entry") : "rejected"
      );
      item.append(left, badge);
      container.append(item);
    });
  }

  function renderGateTableRows(target, rows) {
    setRows(target, rows.map(t => {
      const tr = document.createElement("tr");
      const photoTd = document.createElement("td");
      if (t.photo_url) {
        const img = document.createElement("img");
        img.className = "cell-thumb"; img.src = t.photo_url; img.alt = t.name || ""; img.loading = "lazy";
        photoTd.append(img);
      } else { photoTd.textContent = "—"; }
      tr.append(photoTd);
      cell(tr, t.name || "—", "cell-strong");
      cell(tr, fmt(t.scan_timestamp));
      cell(tr, t.person_id, "cell-mono");
      const typeTd = document.createElement("td");
      typeTd.append(makeBadge(t.person_type, t.person_type?.toLowerCase() || "unknown"));
      tr.append(typeTd);
      cell(tr, t.event_type || "—");
      const resultTd = document.createElement("td");
      resultTd.append(makeBadge(t.validation_result, t.validation_result?.toLowerCase()));
      tr.append(resultTd);
      cell(tr, t.rejection_reason || (t.remark || "—"));
      return tr;
    }));
  }

  function renderGateResult(result) {
    const box = $("#gate-result");
    if (!box) return;
    box.style.display = "block";
    box.className = "result-card";
    if (result.accepted) {
      box.classList.add(result.event_type === "EXIT" ? "result-exit" : "result-entry");
    } else {
      box.classList.add("result-rejected");
    }
    let html = `<div class="result-badge">`;
    if (result.accepted) {
      html += `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>`;
      html += `<div><h2>${result.event_type === "EXIT" ? "Exit Accepted" : "Entry Accepted"}</h2><span>${escapeHtml(result.reason)}</span></div>`;
    } else {
      html += `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;
      html += `<div><h2>Scan Rejected</h2><span>${escapeHtml(result.reason)}</span></div>`;
    }
    html += `</div>`;
    if (result.person) {
      const p = result.person;
      const typeClass = ["ASSOCIATE", "VISITOR"].includes(p.person_type) ? p.person_type.toLowerCase() : "unknown";
      const statusClass = ["ACTIVE", "INACTIVE"].includes(String(p.status || "").toUpperCase()) ? p.status.toLowerCase() : "unknown";
      const photoHtml = p.photo_url
        ? `<img class="person-photo" src="${escapeHtml(p.photo_url)}" alt="${escapeHtml(p.name)}" loading="lazy">`
        : `<div class="person-photo-placeholder"><svg viewBox="0 0 20 20" fill="currentColor" width="24" height="24"><path d="M10 9a3 3 0 100-6 3 3 0 000 6zm-7 9a7 7 0 1114 0H3z"/></svg></div>`;
      html += `<div class="result-person">${photoHtml}<div class="person-info">
        <div class="person-badges"><span class="badge badge-${typeClass}">${escapeHtml(p.person_type)}</span><span class="badge badge-${statusClass}">${escapeHtml(p.status)}</span></div>
        <h3>${escapeHtml(p.name)}</h3><div class="person-meta"><span>ID: <b>${escapeHtml(p.person_id)}</b></span>${p.detail ? `<span>${escapeHtml(p.detail)}</span>` : ""}</div>
      </div></div>`;
    }
    if (result.remaining_seconds) {
      const mins = Math.ceil(result.remaining_seconds / 60);
      html += `<div class="cooldown-banner"><svg viewBox="0 0 20 20" fill="currentColor"><path fill-rule="evenodd" d="M10 18a8 8 0 100-16 8 8 0 000 16zm1-12a1 1 0 10-2 0v4a1 1 0 00.293.707l2.828 2.829a1 1 0 101.415-1.415L11 9.586V6z" clip-rule="evenodd"/></svg><div><b>Cooldown active — ${mins} min remaining</b><p>Minimum ${mins} minutes between entry and exit.</p></div></div>`;
    }
    box.innerHTML = html;
    addResultClose(box);
  }

  function addResultClose(box) {
    box.prepend(closeButton("Dismiss scan result", () => {
      box.style.display = "none";
      box.replaceChildren();
    }));
  }

  /* ---- Visitors ---- */
  async function loadVisitors() {
    const current = beginLoad("visitors");
    try {
      const dateFilter = buildTransactionDateParams("visitor");
      showDateFilterError("visitor", dateFilter.error);
      if (dateFilter.error) return;
      const q = new URLSearchParams({ page: String(visitorPage), page_size: String(listPageSize) });
      dateFilter.params.forEach((value, key) => q.set(key, value));
      const contact = $("#visitor-search")?.value.trim();
      const status = $("#visitor-status")?.value ?? "";
      if (contact) q.set("contact_no", contact);
      if (status) q.set("status", status);
      const data = await api(`/api/visitors?${q}`, { signal: current.signal });
      if (!current()) return;
      const counts = $("#visitor-counts");
      if (counts) {
        counts.replaceChildren(
          makeStatCard("Total Visitors", data.total_visitors ?? data.total),
          makeStatCard("Active Visitors", data.active, "green"),
          makeStatCard("Inactive Visitors", data.inactive),
        );
      }
      saveTransactionFilterState("visitor");
      setAppliedDatePeriod("visitor");
      renderPagination("#visitor-page", visitorPage, data.total, listPageSize, (p) => { visitorPage = p; loadVisitors(); });
      if (!data.items.length) {
        setRows("#visitor-rows", []);
        const empty = document.createElement("tr");
        const td = document.createElement("td"); td.colSpan = 13;
        td.className = "empty-state"; td.style.padding = "40px";
        td.textContent = "No visitors found.";
        empty.append(td);
        $("#visitor-rows")?.append(empty);
        return;
      }
      setRows("#visitor-rows", data.items.map(v => {
        const tr = document.createElement("tr");
        const photoTd = document.createElement("td");
        if (v.photo_url) {
          const img = document.createElement("img");
          img.className = "cell-thumb"; img.src = v.photo_url; img.alt = v.name; img.loading = "lazy";
          photoTd.append(img);
        } else {
          photoTd.textContent = "—";
        }
        tr.append(photoTd);
        cell(tr, v.visitor_id, "cell-mono"); cell(tr, v.visitor_no, "cell-mono");
        cell(tr, v.name, "cell-strong"); cell(tr, v.company_name); cell(tr, v.location);
        cell(tr, v.host); cell(tr, v.purpose); cell(tr, v.contact_no);
        cell(tr, v.aadhaar_masked, "cell-mono"); cell(tr, fmt(v.expiration_timestamp));
        const statusTd = document.createElement("td");
        statusTd.append(makeBadge(v.status, v.status.toLowerCase()));
        tr.append(statusTd);
        const actions = document.createElement("td");
        actions.className = "cell-actions";
        actions.append(mkLink("Pass", `/api/visitors/${encodeURIComponent(v.visitor_id)}/id-card`));
        tr.append(actions);
        return tr;
      }));
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  /* Visitor registration */
  $("#visitor-form")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const form = e.currentTarget;
    const submit = $('button[type="submit"]', form);
    btnLoad(submit, true);
    try {
      const fd = uppercaseFormData(new FormData(form));
      // Ensure company_name is set from hidden field
      const companyVal = companyHidden?.value || fd.get("company_name");
      if (companyVal) fd.set("company_name", companyVal.toUpperCase());
      // Remove the extra company_name field from select
      const v = await api("/api/visitors", { method: "POST", body: fd });
      form.reset();
      if (companySelect) companySelect.value = "";
      if (companyOtherGroup) companyOtherGroup.hidden = true;
      if (companyHidden) companyHidden.value = "";
      const preview = $("#vf-photo-preview"); clearPhotoPreview(preview);
      $("#visitor-register-panel")?.setAttribute("hidden", "");
      notice(`Visitor pass issued: ${v.visitor_no}. Valid through today.`);
      showPreview("visitor", v);
      await loadVisitors();
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
    finally { btnLoad(submit, false); }
  });

  /* ---- Canteen ---- */
  async function loadCanteenRecent() {
    const current = beginLoad("canteen-recent");
    try {
      const data = await api("/api/canteen/transactions?today_only=1&page=1&page_size=10", { signal: current.signal });
      if (!current()) return;
      renderCanteenFeed("#canteen-recent", data.items);
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  async function loadCanteenTransactions() {
    const current = beginLoad("canteen-transactions");
    try {
      const dateFilter = buildTransactionDateParams("canteen");
      showDateFilterError("canteen", dateFilter.error);
      if (dateFilter.error) return;
      const q = new URLSearchParams({ page: "1", page_size: "100" });
      dateFilter.params.forEach((value, key) => q.set(key, value));
      const resultVal = $("#canteen-result-filter")?.value;
      const personType = $("#canteen-type-filter")?.value;
      const mealType = $("#canteen-meal-filter")?.value;
      const personId = $("#canteen-person-search")?.value.trim();
      if (personId) q.set("person_id", personId);
      if (resultVal) q.set("result", resultVal);
      if (personType) q.set("person_type", personType);
      if (mealType) q.set("meal_type", mealType);
      const [data, day] = await Promise.all([
        api(`/api/canteen/transactions?${q}`, { signal: current.signal }),
        api(`/api/canteen/report?${dateFilter.params}`, { signal: current.signal })
      ]);
      if (!current()) return;
      renderCanteenTableRows("#canteen-transaction-rows", data.items);
      const counts = $("#canteen-counts");
      if (counts) {
        counts.replaceChildren(
          makeStatCard("Successful Meals", day.successful_scans, "green"),
          makeStatCard("Rejected Scans", day.rejected_scans, "red"),
          makeStatCard("Associates Had Meals", day.unique_associates ?? day.unique_workers, "blue"),
          makeStatCard("Visitors Had Meals", day.unique_visitors, "orange"),
        );
      }
      saveTransactionFilterState("canteen");
      setAppliedDatePeriod("canteen");
    } catch (e) { if (e.name !== "AbortError") notice(e.message, true); }
  }

  function renderCanteenFeed(target, rows) {
    const container = $(target);
    if (!container) return;
    container.replaceChildren();
    if (!rows.length) {
      const empty = document.createElement("div");
      empty.className = "feed-empty"; empty.textContent = "No canteen scans yet today.";
      container.append(empty); return;
    }
    rows.forEach(t => {
      const item = document.createElement("div"); item.className = "feed-item";
      const left = document.createElement("div"); left.className = "feed-item-left";
      const info = document.createElement("div");
      const b = document.createElement("b"); b.textContent = t.name || t.person_name || t.person_id;
      const small = document.createElement("small");
      small.textContent = `${fmtTime(t.scan_timestamp)}${t.meal_type ? ` · ${t.meal_type}` : ""}`;
      info.append(b, small); left.append(info);
      const badge = makeBadge(
        t.scan_result, t.scan_result === "ACCEPTED" ? "meal" : "rejected"
      );
      item.append(left, badge);
      container.append(item);
    });
  }

  function renderCanteenTableRows(target, rows) {
    setRows(target, rows.map(t => {
      const tr = document.createElement("tr");
      const photoTd = document.createElement("td");
      if (t.photo_url) {
        const img = document.createElement("img");
        img.className = "cell-thumb"; img.src = t.photo_url; img.alt = t.name || ""; img.loading = "lazy";
        photoTd.append(img);
      } else { photoTd.textContent = "—"; }
      tr.append(photoTd);
      cell(tr, t.name || t.person_name || "—", "cell-strong");
      cell(tr, fmt(t.scan_timestamp));
      cell(tr, t.person_id, "cell-mono");
      const typeTd = document.createElement("td");
      typeTd.append(makeBadge(t.person_type, t.person_type?.toLowerCase() || "unknown"));
      tr.append(typeTd);
      cell(tr, t.meal_type || "—");
      cell(tr, t.gate_entry_id ?? "—");
      const resultTd = document.createElement("td");
      resultTd.append(makeBadge(t.scan_result, t.scan_result?.toLowerCase()));
      tr.append(resultTd);
      cell(tr, t.rejection_reason || "—");
      return tr;
    }));
  }

  function renderCanteenResult(result) {
    const box = $("#canteen-result");
    if (!box) return;
    box.style.display = "block";
    box.className = `result-card ${result.accepted ? "result-accepted" : "result-rejected"}`;
    let html = `<div class="result-badge">`;
    if (result.accepted) {
      html += `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M22 11.08V12a10 10 0 1 1-5.93-9.14"/><polyline points="22 4 12 14.01 9 11.01"/></svg>`;
      html += `<div><h2>${escapeHtml(result.meal_type || "Meal")} Accepted</h2><span>${escapeHtml(result.reason)}</span></div>`;
    } else {
      html += `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><circle cx="12" cy="12" r="10"/><line x1="15" y1="9" x2="9" y2="15"/><line x1="9" y1="9" x2="15" y2="15"/></svg>`;
      html += `<div><h2>Scan Rejected</h2><span>${escapeHtml(result.reason)}${result.meal_type ? ` (${escapeHtml(result.meal_type)})` : ""}</span></div>`;
    }
    html += `</div>`;
    if (result.person) {
      const p = result.person;
      const typeClass = ["ASSOCIATE", "VISITOR"].includes(p.person_type) ? p.person_type.toLowerCase() : "unknown";
      const photoHtml = p.photo_url
        ? `<img class="person-photo" src="${escapeHtml(p.photo_url)}" alt="${escapeHtml(p.name)}" loading="lazy">`
        : `<div class="person-photo-placeholder"><svg viewBox="0 0 20 20" fill="currentColor" width="24" height="24"><path d="M10 9a3 3 0 100-6 3 3 0 000 6zm-7 9a7 7 0 1114 0H3z"/></svg></div>`;
      html += `<div class="result-person">${photoHtml}<div class="person-info">
        <div class="person-badges"><span class="badge badge-${typeClass}">${escapeHtml(p.person_type)}</span></div>
        <h3>${escapeHtml(p.name)}</h3><div class="person-meta"><span>ID: <b>${escapeHtml(p.person_id)}</b></span>${p.detail ? `<span>${escapeHtml(p.detail)}</span>` : ""}</div>
      </div></div>`;
    }
    if (result.gate_entry_time) {
      html += `<div style="margin-top:10px;font-size:11px;color:var(--text-3)">Gate entry: ${escapeHtml(fmt(result.gate_entry_time))}</div>`;
    }
    box.innerHTML = html;
    addResultClose(box);
  }

  /* ---- Initial page ---- */
  let initial = "dashboard";
  try {
    initial = sessionStorage.getItem("wf-page") || initial;
    if (initial === "canteen-history") initial = "canteen-transactions";
    if (initial === "gate") initial = "gate-scanner";
  } catch {}
  if (!$(`#page-${initial}`) || !$(`.navitem[data-page="${initial}"]`))
    initial = $$(".navitem")[0]?.dataset.page || "dashboard";
  openPage(initial);

})();
