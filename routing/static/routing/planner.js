(() => {
  const root = document.documentElement;


  /* ---------- Theme ---------- */
  const media = matchMedia("(prefers-color-scheme: dark)");
  const themeButtons = document.querySelectorAll("[data-theme-choice]");
  function applyTheme(pref) {
    const dark = pref === "dark" || (pref === "system" && media.matches);
    root.dataset.theme = dark ? "dark" : "light";
    root.dataset.themePref = pref;
    themeButtons.forEach((b) => b.setAttribute("aria-pressed", String(b.dataset.themeChoice === pref)));
    document.dispatchEvent(new CustomEvent("themechange"));
  }
  themeButtons.forEach((b) => b.addEventListener("click", () => {
    localStorage.setItem("theme", b.dataset.themeChoice);
    applyTheme(b.dataset.themeChoice);
  }));
  media.addEventListener("change", () => root.dataset.themePref === "system" && applyTheme("system"));
  applyTheme(root.dataset.themePref || "system");

  /* ---------- Searchable dropdown (ARIA combobox) ---------- */
  const cache = new Map();
  const POPULAR = [
    ["New York", "NY", "New York", 40.66271, -73.93868], ["Los Angeles", "CA", "California", 34.01939, -118.41083],
    ["Chicago", "IL", "Illinois", 41.83705, -87.68494], ["Houston", "TX", "Texas", 29.78574, -95.38881],
    ["Dallas", "TX", "Texas", 32.79333, -96.76651], ["Atlanta", "GA", "Georgia", 33.76291, -84.42267],
    ["Denver", "CO", "Colorado", 39.76185, -104.88111], ["Phoenix", "AZ", "Arizona", 33.57215, -112.09013],
    ["Seattle", "WA", "Washington", 47.61933, -122.35154], ["Miami", "FL", "Florida", 25.77516, -80.20861],
    ["Kansas City", "MO", "Missouri", 39.12515, -94.55031], ["Salt Lake City", "UT", "Utah", 40.77693, -111.93099],
  ].map(([name, state, state_name, lat, lon]) => ({ label: `${name}, ${state}`, name, state_name, lat, lon }));
  const looksPicked = (v) => /,\s*[A-Za-z]{2}$/.test(v.trim());  // "Chicago, IL"

  function combobox(input) {
    const list = document.getElementById(input.getAttribute("aria-controls"));
    let items = [], active = -1, timer = null, controller = null;

    const escape = (s) => s.replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
    function highlight(name, typed) {
      const t = typed.split(",")[0].trim();
      return name.toLowerCase().startsWith(t.toLowerCase()) && t
        ? `<mark>${escape(name.slice(0, t.length))}</mark>${escape(name.slice(t.length))}` : escape(name);
    }
    function open(isOpen) {
      list.hidden = !isOpen;
      input.setAttribute("aria-expanded", String(isOpen));
      if (!isOpen) { clearTimeout(timer); controller?.abort(); active = -1; input.removeAttribute("aria-activedescendant"); }
    }
    function render(typed, heading) {
      active = -1;
      input.removeAttribute("aria-activedescendant");
      if (!items.length) {
        list.innerHTML = typed.trim().length >= 2
          ? `<li class="empty" role="presentation">No US city matches. Press Enter to search “${escape(typed)}” as an address.</li>` : "";
        open(typed.trim().length >= 2);
        return;
      }
      list.innerHTML = (heading ? `<li class="group" role="presentation">${heading}</li>` : "") + items.map((p, i) =>
        `<li role="option" id="${list.id}-${i}" aria-selected="false"><span>${highlight(p.name, typed)}</span><span class="state">${escape(p.state_name)}</span></li>`
      ).join("");
      open(true);
    }
    function setActive(i) {
      const opts = list.querySelectorAll('[role="option"]');
      if (!opts.length) return;
      active = (i + opts.length) % opts.length;
      opts.forEach((o, k) => o.setAttribute("aria-selected", String(k === active)));
      input.setAttribute("aria-activedescendant", opts[active].id);
      opts[active].scrollIntoView({ block: "nearest" });
    }
    function choose(i) {
      const p = items[i];
      if (!p) return;
      const changed = input.value !== p.label;
      input.value = p.label;
      input.removeAttribute("aria-invalid");
      open(false);
      document.dispatchEvent(new CustomEvent("placepicked", { detail: { field: input.id, place: p } }));
      // Both ends known: plan straight away so the map follows the selection.
      if (changed && bothFilled()) { autoPlan(); return; }
      const next = input.id === "start" ? document.getElementById("finish") : document.getElementById("submit");
      if (input.id === "start" && next.value) document.getElementById("submit").focus(); else next.focus();
    }
    function showPopular() {
      items = POPULAR;
      render("", "Popular cities · or type to search");
    }
    function openList() {
      const v = input.value.trim();
      v.length >= 2 && !looksPicked(v) ? search() : showPopular();
    }
    async function search() {
      const q = input.value;
      if (q.trim().length < 2) { showPopular(); return; }
      if (cache.has(q)) { items = cache.get(q); render(q); return; }
      controller?.abort();
      controller = new AbortController();
      try {
        const res = await fetch(`${form.dataset.places}?q=${encodeURIComponent(q)}`, { signal: controller.signal });
        if (!res.ok) throw new Error("Suggestions unavailable");
        const results = (await res.json()).results;
        if (input.value !== q || document.activeElement !== input) return;
        items = results;
        cache.set(q, items);
        if (input.value === q && document.activeElement === input) render(q);
      } catch (e) { if (e.name !== "AbortError") { items = []; open(false); } }
    }

    input.addEventListener("input", () => { open(false); input.removeAttribute("aria-invalid"); timer = setTimeout(search, 120); });
    input.addEventListener("focus", () => { if (looksPicked(input.value)) input.select(); openList(); });
    input.addEventListener("click", () => { if (list.hidden) openList(); });
    input.parentElement.querySelector(".chevron").addEventListener("click", () => {
      if (!list.hidden) { open(false); return; }
      document.activeElement === input ? openList() : input.focus();
    });
    input.parentElement.querySelector(".chevron").addEventListener("mousedown", (e) => e.preventDefault());
    input.addEventListener("keydown", (e) => {
      const isOpen = !list.hidden && items.length;
      if (e.key === "ArrowDown") { e.preventDefault(); isOpen ? setActive(active + 1) : openList(); }
      else if (e.key === "ArrowUp") { if (isOpen) { e.preventDefault(); setActive(active - 1); } }
      else if (e.key === "Enter" && isOpen && active >= 0) { e.preventDefault(); choose(active); }
      else if (e.key === "Escape" && !list.hidden) { e.preventDefault(); open(false); }
      else if (e.key === "Tab") open(false);
    });
    input.addEventListener("blur", () => setTimeout(() => open(false), 120));
    list.addEventListener("mousedown", (e) => e.preventDefault()); // keep focus in the input
    list.addEventListener("click", (e) => {
      const opt = e.target.closest('[role="option"]');
      if (opt) choose([...list.querySelectorAll('[role="option"]')].indexOf(opt));
    });
    list.addEventListener("mousemove", (e) => {
      const opt = e.target.closest('[role="option"]');
      if (opt) setActive([...list.querySelectorAll('[role="option"]')].indexOf(opt));
    });
  }
  combobox(document.getElementById("start"));
  combobox(document.getElementById("finish"));

  /* ---------- Form: swap, tank hint, loading state, auto-plan ---------- */
  const form = document.getElementById("plan-form");
  const edit = document.getElementById("edit");
  if (edit) {
    const setEditing = (open) => {
      form.hidden = !open;
      edit.textContent = open ? "Cancel" : "Edit trip";
      edit.setAttribute("aria-expanded", String(open));
    };
    setEditing(false);
    edit.addEventListener("click", () => {
      if (!form.hidden) {
        form.reset();
        const selected = form.querySelector('input[name="start_fuel_gallons"]:checked');
        if (selected) document.getElementById("tank-hint").textContent = selected.dataset.hint;
        syncTank();
        document.getElementById("validation").hidden = true;
        form.querySelectorAll("[aria-invalid]").forEach(el => el.removeAttribute("aria-invalid"));
        document.dispatchEvent(new Event("cancelpreview"));
      }
      setEditing(form.hidden);
    });
  }
  const views = document.querySelectorAll(".views button");
  function switchView(view) {
    document.body.dataset.view = view;
    views.forEach(b => b.setAttribute("aria-pressed", String(b.dataset.view === view)));
    document.dispatchEvent(new CustomEvent("viewchange", { detail: view }));
  }
  if (views.length) {
    switchView("map");
    views.forEach(b => b.addEventListener("click", () => switchView(b.dataset.view)));
  }
  function bothFilled() {
    return ["start", "finish"].every((id) => document.getElementById(id).value.trim());
  }
  function autoPlan() {
    document.activeElement?.blur();
    form.requestSubmit();
  }
  document.getElementById("swap").addEventListener("click", () => {
    const a = document.getElementById("start"), b = document.getElementById("finish");
    [a.value, b.value] = [b.value, a.value];
    if (bothFilled()) autoPlan();
  });
  form.querySelectorAll('input[name="start_fuel_gallons"]').forEach((r) =>
    r.addEventListener("change", () => {
      document.getElementById("tank-hint").textContent = r.dataset.hint;
      if (bothFilled()) autoPlan();  // re-plan with the new starting fuel
    }));

  // Vehicle range: the tank presets (¼, ½, Full) are gallons of *this* vehicle's tank.
  const rangeInput = document.getElementById("range_miles");
  function syncTank() {
    const range = Number(rangeInput.value);
    const valid = rangeInput.value !== "" && range >= Number(rangeInput.min) && range <= Number(rangeInput.max);
    rangeInput.setAttribute("aria-invalid", String(!valid));
    if (!valid) return false;
    const capacity = range / Number(rangeInput.dataset.mpg);
    form.querySelectorAll('input[name="start_fuel_gallons"]').forEach((r) => {
      if (!r.dataset.fraction) return;
      const gallons = +(capacity * Number(r.dataset.fraction)).toFixed(2);
      r.value = String(gallons);
      r.dataset.hint = `${gallons} gal`;
      if (r.checked) document.getElementById("tank-hint").textContent = r.dataset.hint;
    });
    return true;
  }
  rangeInput.addEventListener("input", syncTank);
  rangeInput.addEventListener("change", () => { if (syncTank() && bothFilled()) autoPlan(); });
  rangeInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") { e.preventDefault(); if (syncTank()) bothFilled() ? autoPlan() : form.requestSubmit(); }
  });
  form.addEventListener("submit", (e) => {
    let firstInvalid = null;
    for (const id of ["start", "finish"]) {
      const el = document.getElementById(id);
      const bad = !el.value.trim();
      el.setAttribute("aria-invalid", String(bad));
      if (bad && !firstInvalid) firstInvalid = el;
    }
    const error = document.getElementById("validation");
    if (firstInvalid || !syncTank()) {
      e.preventDefault();
      error.textContent = firstInvalid ? "Enter both a start and a finish." : "Choose a range between 100 and 2,000 miles.";
      error.hidden = false;
      (firstInvalid || rangeInput).focus();
      return;
    }
    error.hidden = true;
    form.querySelectorAll("input").forEach((el) => { if (!el.value) el.disabled = true; }); // keep the URL clean
    if (Number(rangeInput.value) === Number(rangeInput.dataset.default)) rangeInput.disabled = true;
    const btn = document.getElementById("submit");
    btn.setAttribute("aria-busy", "true");
    btn.querySelector(".label").textContent = "Planning route…";
    document.getElementById("map-loading").classList.add("on");
  });
  addEventListener("pageshow", () => {
    form.querySelectorAll("input").forEach(el => el.disabled = false);
    const btn = document.getElementById("submit");
    btn.removeAttribute("aria-busy");
    btn.querySelector(".label").textContent = "Find fuel stops";
    document.getElementById("map-loading").classList.remove("on");
  });

})();
