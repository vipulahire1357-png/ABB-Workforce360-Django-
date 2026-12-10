/* ============================================================
   Workforce360 — expandable sidebar groups
   Works with the existing app.js navigation: sub-items are normal
   `.navitem[data-page]` buttons, so openPage() still activates them.
   ============================================================ */
(() => {
  "use strict";
  const STORAGE_KEY = "wf-nav-groups";
  const readState = () => { try { return JSON.parse(localStorage.getItem(STORAGE_KEY) || "{}"); } catch { return {}; } };
  const saveState = (name, open) => {
    try {
      const state = readState();
      state[name] = open;
      localStorage.setItem(STORAGE_KEY, JSON.stringify(state));
    } catch {}
  };

  document.querySelectorAll("[data-nav-group]").forEach((group) => {
    const name = group.dataset.navGroup;
    const toggle = group.querySelector(".nav-group-toggle");
    const menu = group.querySelector(".nav-submenu");
    if (!toggle || !menu) return;

    const setOpen = (open, persist) => {
      toggle.setAttribute("aria-expanded", String(open));
      menu.hidden = !open;
      group.classList.toggle("open", open);
      if (persist) saveState(name, open);
    };
    const syncActive = () => {
      const active = menu.querySelector(".navitem.active");
      group.classList.toggle("has-active", Boolean(active));
      if (active && menu.hidden) setOpen(true, false);  // never hide the page the user is on
    };

    const saved = readState()[name];
    setOpen(saved === undefined ? false : Boolean(saved), false);  // collapsed by default off this section
    toggle.addEventListener("click", () => setOpen(menu.hidden, true));
    new MutationObserver(syncActive).observe(menu, { subtree: true, attributes: true, attributeFilter: ["class"] });
    syncActive();
  });
})();
