// Design browser shared by the schematic and layout canvases: a searchable grid of small thumbnails
// instead of a long list. The page supplies the index URL, how to describe a card and how to draw its
// thumbnail; the browser handles search, filters, sorting, keyboard and lazy drawing.
//
//   const browser = DesignBrowser({ container, indexUrl, current, go, describe, thumbnail });
//   describe(card) -> { state, meta, tags, bar: [[colour, weight], ...] }
//     state: "verified" | "problem" | "unbuilt" | "ok" (drawn, check passes, not built)
//   thumbnail(svg, card): draw into a 160 x 96 viewBox; called only when the card scrolls into view.
(function () {
  const NS = "http://www.w3.org/2000/svg";
  const esc = (s) => String(s).replace(/[&<>"]/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
  const natural = (a, b) => a.localeCompare(b, undefined, { numeric: true });

  window.DesignBrowser = function ({ container, indexUrl, current, go, describe, thumbnail, onLoad }) {
    const root = document.createElement("div");
    root.className = "design-browser";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-label", "Designs");
    root.innerHTML = `
      <header>
        <input type="search" placeholder="Search designs: name, layer or device (several words narrow it)" autocomplete="off">
        <button class="chip" data-filter="all" aria-pressed="true">All</button>
        <button class="chip" data-filter="verified">Verified</button>
        <button class="chip" data-filter="problem">Problems</button>
        <button class="chip" data-filter="unbuilt">Not built</button>
        <button class="chip" data-sort title="Sort order">Name</button>
        <span class="count"></span>
      </header>
      <div class="cards"></div>`;
    container.appendChild(root);
    const search = root.querySelector("input"), cardsBox = root.querySelector(".cards"), count = root.querySelector(".count");
    let index = [], filter = "all", sortBy = "name";

    async function load() {
      const response = await fetch(indexUrl, { cache: "no-store" });
      if (!response.ok) throw new Error(`Design index returned HTTP ${response.status}. Restart the vdraw server and reload this page.`);
      const data = await response.json();
      if (onLoad) onLoad(data);
      index = data.designs || [];
      for (const card of index) card._d = describe(card);
      return index;
    }
    function visible() {
      const words = search.value.trim().toLowerCase().split(/\s+/).filter(Boolean);
      const keep = index.filter((c) => {
        const text = [c.name, ...(c._d.tags || [])].join(" ").toLowerCase();
        const state = c._d.state;
        return words.every((w) => text.includes(w)) && (filter === "all" || filter === state
          || (filter === "unbuilt" && state === "ok"));
      });
      return keep.sort(sortBy === "name" ? (a, b) => natural(a.name, b.name) : (a, b) => (b.modified || 0) - (a.modified || 0));
    }
    const observer = "IntersectionObserver" in window ? new IntersectionObserver((entries) => {
      for (const e of entries) if (e.isIntersecting) { observer.unobserve(e.target); thumbnail(e.target, e.target._card); }
    }, { root: cardsBox, rootMargin: "200px" }) : null;
    function render() {
      const list = visible();
      count.textContent = `${list.length} of ${index.length}`;
      cardsBox.replaceChildren();
      for (const c of list) {
        const card = document.createElement("div");
        card.className = "card" + (c.name === current() ? " current" : "");
        card.tabIndex = 0;
        const svg = document.createElementNS(NS, "svg");
        svg.setAttribute("viewBox", "0 0 160 96");
        svg._card = c;
        card.appendChild(svg);
        observer ? observer.observe(svg) : thumbnail(svg, c);
        const bar = (c._d.bar || []).map(([colour, weight]) => `<span style="flex:${weight};background:${colour}"></span>`).join("");
        card.insertAdjacentHTML("beforeend",
          `<div class="name" title="${esc(c.name)}"><span class="dot ${esc(c._d.state)}"></span>` +
          `<span class="text">${esc(window.DesignBrowser.shortName(c.name, 50)).replace(/_/g, "_<wbr>")}</span></div>` +
          (bar ? `<div class="bar">${bar}</div>` : "") + `<div class="meta">${esc(c._d.meta || "")}</div>` +
          (c._d.status ? `<div class="meta">${esc(c._d.status)}</div>` : ""));
        card.onclick = () => choose(c.name);
        card.onkeydown = (e) => { if (e.key === "Enter") choose(c.name); };
        cardsBox.appendChild(card);
      }
    }
    function choose(name) { close(); if (name !== current()) go(name); }  // picking a design always closes the browser
    async function open() {
      root.classList.add("open");
      cardsBox.textContent = "Loading designs…";
      try { await load(); render(); }
      catch (error) { cardsBox.textContent = `Could not load designs: ${error.message}`; count.textContent = "Load failed"; }
      search.focus(); search.select();
    }
    function close() { root.classList.remove("open"); }
    async function step(delta) {
      if (!index.length) await load();
      const names = index.map((c) => c.name).sort(natural);
      const i = names.indexOf(current());
      if (names.length) go(names[(i + delta + names.length) % names.length]);
    }
    search.addEventListener("input", render);
    search.addEventListener("keydown", (e) => {
      if (e.key === "Enter") { const first = visible()[0]; if (first) choose(first.name); }
      if (e.key === "Escape") close();
      e.stopPropagation();
    });
    root.addEventListener("keydown", (e) => { if (e.key === "Escape") { close(); e.stopPropagation(); } });
    for (const chip of root.querySelectorAll(".chip[data-filter]")) chip.onclick = () => {
      filter = chip.dataset.filter;
      for (const c of root.querySelectorAll(".chip[data-filter]")) c.setAttribute("aria-pressed", String(c === chip));
      render();
    };
    root.querySelector("[data-sort]").onclick = (e) => {
      sortBy = sortBy === "name" ? "recent" : "name"; e.target.textContent = sortBy === "name" ? "Name" : "Recent"; render();
    };
    return { open, close, step, load, isOpen: () => root.classList.contains("open"),
             toggle: () => (root.classList.contains("open") ? close() : open()) };
  };

  // A long name with its middle left out, so the start and the distinguishing end both stay visible:
  // AMP_STAGE_DIFF_SHARED_BIAS_DRAW_V8_RL -> AMP_…_BIAS_DRAW_V8_RL
  window.DesignBrowser.shortName = function (name, max) {
    if (name.length <= max) return name;
    const parts = name.split("_");
    let head = parts.shift(), tail = [];
    if (parts.length && head.length + parts[0].length + 1 < max / 3) head += "_" + parts.shift();
    while (parts.length && head.length + 2 + [parts[parts.length - 1], ...tail].join("_").length <= max) tail.unshift(parts.pop());
    return parts.length ? `${head}_…_${tail.join("_")}` : name;
  };

  // Fit a box [[x0, y0], [x1, y1]] (y up) into the 160 x 96 thumbnail; returns a point mapper and the scale.
  window.DesignBrowser.frame = function (box) {
    const [[x0, y0], [x1, y1]] = box, w = Math.max(x1 - x0, 1e-3), h = Math.max(y1 - y0, 1e-3);
    const k = Math.min(148 / w, 84 / h), ox = 80 - (x0 + x1) / 2 * k, oy = 48 + (y0 + y1) / 2 * k;
    return { k, x: (x) => ox + x * k, y: (y) => oy - y * k };
  };
})();
