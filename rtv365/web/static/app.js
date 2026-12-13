// Tiny helpers, no framework: [data-poll] auto-refreshes a block, [data-post] buttons POST then refresh.
(function () {
  const csrf = document.body.dataset.csrf;

  async function refresh(el) {
    try {
      const r = await fetch(el.dataset.poll, { credentials: "same-origin" });
      if (r.ok) el.innerHTML = await r.text();
    } catch (e) { /* server restarting: try again next tick */ }
  }

  document.querySelectorAll("[data-poll]").forEach((el) => {
    setInterval(() => {
      if (!document.hidden && !el.contains(document.activeElement && document.activeElement.closest("select"))) refresh(el);
    }, +el.dataset.every || 3000);
  });

  document.addEventListener("click", async (ev) => {
    const b = ev.target.closest("[data-post]");
    if (!b) return;
    if (b.dataset.confirm && !confirm(b.dataset.confirm)) return;
    b.disabled = true;
    try {
      const r = await fetch(b.dataset.post, { method: "POST", headers: { "X-CSRF": csrf }, credentials: "same-origin" });
      const j = await r.json().catch(() => ({}));
      if (!r.ok || j.ok === false) alert(j.error || "Action failed");
    } finally { b.disabled = false; }
    const live = document.querySelector("[data-poll]");
    if (live) refresh(live);
  });

  document.addEventListener("change", async (ev) => {
    const s = ev.target.closest("[data-change-post]");
    if (!s) return;
    const r = await fetch(s.dataset.changePost, {
      method: "POST", headers: { "X-CSRF": csrf, "Content-Type": "application/x-www-form-urlencoded" },
      body: "value=" + encodeURIComponent(s.value), credentials: "same-origin" });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || j.ok === false) alert("Could not change quality (the video may have started downloading).");
    s.blur();
  });

  const all = document.querySelector("[data-toggle-all]");
  if (all) all.addEventListener("change", () =>
    document.querySelectorAll("input[name=id]").forEach((c) => (c.checked = all.checked)));
})();
