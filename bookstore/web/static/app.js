// bookstore web app: plain DOM, no build step. Every value from the API is inserted as text.
"use strict";

const API = "/api/v1";
const $ = (sel) => document.querySelector(sel);

function h(tag, attrs = {}, ...children) {
  const el = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs)) {
    if (value === null || value === undefined || value === false) continue;
    if (key.startsWith("on")) el.addEventListener(key.slice(2), value);
    else if (key === "class") el.className = value;
    else if (key === "style") Object.assign(el.style, value); // CSSOM, which the CSP allows
    else el.setAttribute(key, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child === null || child === undefined || child === false) continue;
    el.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return el;
}

const money = (cents) => (cents === null || cents === undefined ? "—" : `$${(cents / 100).toFixed(2)}`);

async function api(path, options = {}) {
  const init = { headers: { Accept: "application/json" }, ...options };
  if (options.json !== undefined) {
    init.method = options.method || "POST";
    init.headers["Content-Type"] = "application/json";
    init.body = JSON.stringify(options.json);
  }
  const response = await fetch(API + path, init);
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) {
    const err = data.error || {};
    const detail = (err.details || []).map((d) => `${d.field}: ${d.message}`).join("; ");
    throw new Error(err.message ? err.message + (detail ? ` (${detail})` : "") : `HTTP ${response.status}`);
  }
  return data;
}

let toastTimer;
function toast(message, bad = false) {
  const el = $("#toast");
  el.textContent = message;
  el.className = "toast" + (bad ? " bad" : "");
  el.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => (el.hidden = true), 4000);
}

async function guarded(fn) {
  try {
    return await fn();
  } catch (error) {
    toast(error.message, true);
    return undefined;
  }
}

// -- navigation ----------------------------------------------------------------------------------
const views = ["search", "book", "scan", "review", "stock", "insights"];
function show(view, { push = true, param = "" } = {}) {
  for (const name of views) $(`#view-${name}`).hidden = name !== view;
  for (const button of document.querySelectorAll("nav button")) {
    if (button.dataset.view === view) button.setAttribute("aria-current", "page");
    else button.removeAttribute("aria-current");
  }
  if (push) history.pushState({ view, param }, "", `#${view}${param ? "/" + param : ""}`);
  if (view === "review") loadReview();
  if (view === "stock") loadStock();
  if (view === "insights") loadInsights();
  if (view === "scan") $("#code").focus();
}
for (const button of document.querySelectorAll("nav button")) button.addEventListener("click", () => show(button.dataset.view));
window.addEventListener("popstate", () => route(false));

function route(push) {
  const [view, param] = (location.hash.slice(1) || "search").split("/");
  if (view === "book" && param) openBook(param, push);
  else show(views.includes(view) ? view : "search", { push });
}

// -- search --------------------------------------------------------------------------------------
let nextCursor = null;
async function runSearch(append = false) {
  const params = new URLSearchParams({ q: $("#q").value, limit: "24" });
  if ($("#in-stock").checked) params.set("in_stock", "true");
  if (append && nextCursor) params.set("cursor", nextCursor);
  const data = await guarded(() => api(`/search?${params}`));
  if (!data) return;
  nextCursor = data.next_cursor;
  if (!append) $("#results").replaceChildren();
  $("#search-meta").textContent = `${data.total} book${data.total === 1 ? "" : "s"}` + (data.fuzzy ? " — closest spellings (nothing matched exactly)" : "");
  for (const item of data.items) $("#results").append(bookCard(item));
  $("#more").hidden = !nextCursor;
}
$("#search-form").addEventListener("submit", (event) => { event.preventDefault(); runSearch(); });
$("#more").addEventListener("click", () => runSearch(true));

function cover(url, title) {
  return url ? h("img", { class: "cover", src: url, alt: "", loading: "lazy", title }) : h("div", { class: "cover", "aria-hidden": "true" });
}

function bookCard(item) {
  return h("li", { class: "card" },
    cover(item.cover_url, item.title),
    h("div", {},
      h("h3", {}, h("a", { href: `#book/${item.id}`, onclick: (e) => { e.preventDefault(); openBook(item.id); } }, item.title)),
      h("div", { class: "meta" }, [item.authors.join(", "), item.published_year].filter(Boolean).join(" · ")),
      h("div", {},
        item.in_stock ? h("span", { class: "pill ok" }, `${item.in_stock} in stock${item.price_from !== null ? " from " + money(item.price_from) : ""}`) : h("span", { class: "pill" }, "none in stock"),
        item.verified ? null : h("span", { class: "pill warn" }, "unverified"),
        item.locations.map((loc) => h("span", { class: "pill" }, loc)))));
}

// -- one book ------------------------------------------------------------------------------------
async function openBook(id, push = true) {
  const book = await guarded(() => api(`/books/${id}`));
  if (!book) return;
  const view = $("#view-book");
  const facts = [["By", book.authors.join(", ")], ["ISBN", book.isbn13], ["Published", [book.publisher, book.published_year].filter(Boolean).join(", ")],
    ["Binding", book.binding], ["Pages", book.pages], ["Subjects", book.subjects.slice(0, 10).join("; ")], ["Tags", book.tags.join(", ")],
    ["Collections", book.collections.join(", ")], ["Source", `${book.source}${book.verified ? " (verified)" : " (unverified)"}`]].filter(([, v]) => v);
  const receive = h("form", { class: "row", onsubmit: async (e) => {
    e.preventDefault();
    const f = e.target.elements;
    const done = await guarded(() => api(`/books/${book.id}/copies`, { json: { quantity: Number(f.qty.value), price: f.price.value || null, condition: f.cond.value, location: f.loc.value || null } }));
    if (done) { toast(`Received ${done.items.map((c) => c.sku).join(", ")}`); openBook(book.id, false); }
  } },
    h("label", {}, "Copies", h("input", { name: "qty", type: "number", min: "1", max: "500", value: "1" })),
    h("label", {}, "Price", h("input", { name: "price", placeholder: "3.50", inputmode: "decimal" })),
    h("label", {}, "Condition", h("select", { name: "cond" }, ["new", "fine", "very_good", "good", "fair", "poor"].map((c) => h("option", c === "good" ? { selected: true } : {}, c)))),
    h("label", {}, "Shelf", h("input", { name: "loc", list: "location-list" })),
    h("button", { type: "submit" }, "Receive"));
  const tagForm = h("form", { class: "row", onsubmit: async (e) => {
    e.preventDefault();
    const tags = e.target.elements.tags.value.split(",").map((t) => t.trim()).filter(Boolean);
    if (tags.length && await guarded(() => api(`/books/${book.id}/tags`, { json: { tags } }))) openBook(book.id, false);
  } }, h("label", {}, "Add tags", h("input", { name: "tags", placeholder: "signed, first edition" })), h("button", { type: "submit", class: "ghost" }, "Tag"));
  view.replaceChildren(
    h("button", { type: "button", class: "ghost small", onclick: () => history.back() }, "← Back"),
    h("div", { class: "card wide" },
      h("h2", {}, book.title + (book.subtitle ? `: ${book.subtitle}` : "")),
      h("dl", { class: "facts" }, facts.flatMap(([k, v]) => [h("dt", {}, k), h("dd", {}, String(v))])),
      book.description ? h("p", {}, book.description) : null),
    h("h3", {}, "Copies"),
    copyTable(book.copies, () => openBook(book.id, false)),
    h("h3", {}, "Receive copies"), receive,
    h("h3", {}, "Organize"), tagForm);
  show("book", { push, param: String(book.id) });
}

function copyTable(copies, refresh) {
  if (!copies.length) return h("p", { class: "meta" }, "No copies yet.");
  const act = (label, fn) => h("button", { type: "button", class: "ghost small", onclick: async () => { if (await guarded(fn)) refresh(); } }, label);
  return h("div", { class: "table-wrap" }, h("table", {},
    h("thead", {}, h("tr", {}, ["SKU", "Condition", "Price", "Shelf", "Status", ""].map((t) => h("th", {}, t)))),
    h("tbody", {}, copies.map((c) => h("tr", {},
      h("td", {}, c.sku), h("td", {}, c.condition), h("td", { class: "num" }, money(c.price_cents)), h("td", {}, c.location || "—"), h("td", {}, c.status),
      h("td", {},
        c.status === "in_stock" || c.status === "reserved" ? act("Sell", () => {
          const price = prompt(`Sale price for ${c.sku}`, c.price_cents !== null ? (c.price_cents / 100).toFixed(2) : "");
          return price === null ? Promise.resolve(undefined) : api(`/copies/${c.sku}/sell`, { json: { price: price || null } });
        }) : null,
        c.status === "in_stock" || c.status === "reserved" ? act("Move", () => {
          const loc = prompt(`Shelf for ${c.sku}`, c.location || "");
          return loc === null ? Promise.resolve(undefined) : api(`/copies/${c.sku}`, { method: "PATCH", json: { location: loc } });
        }) : null,
        c.status === "sold" ? act("Return", () => api(`/copies/${c.sku}/return`, { method: "POST" })) : null))))));
}

// -- scan ----------------------------------------------------------------------------------------
function scanEntry(scan) {
  const what = scan.parsed.isbn || scan.parsed.title || "";
  const pill = { accepted: "ok", review: "warn", rejected: "bad" }[scan.status] || "";
  return h("li", {}, h("span", { class: `pill ${pill}` }, scan.status), " ", what, " ",
    scan.book_id ? h("a", { href: `#book/${scan.book_id}`, onclick: (e) => { e.preventDefault(); openBook(scan.book_id); } }, "open book") : null,
    scan.status === "review" ? h("a", { href: "#review", onclick: (e) => { e.preventDefault(); show("review"); } }, " review it") : null,
    scan.note && scan.status !== "accepted" ? h("div", { class: "meta" }, scan.note) : null);
}

$("#scan-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  const code = $("#code").value.trim();
  if (!code) return;
  const body = { code, receive: Number($("#receive").value || 0), price: $("#price").value || null, condition: $("#condition").value, location: $("#location").value || null };
  const scan = await guarded(() => api("/scans", { json: body }));
  if (scan) { $("#scan-log").prepend(scanEntry(scan)); refreshReviewCount(); }
  $("#code").value = "";
  $("#code").focus();
});

$("#photo").addEventListener("change", async (event) => {
  const file = event.target.files[0];
  if (!file) return;
  const form = new FormData();
  form.append("image", file);
  form.append("receive", $("#receive").value || "0");
  if ($("#price").value) form.append("price", $("#price").value);
  form.append("condition", $("#condition").value);
  if ($("#location").value) form.append("location", $("#location").value);
  const data = await guarded(async () => {
    const response = await fetch(`${API}/scans/image`, { method: "POST", body: form });
    const json = await response.json();
    if (!response.ok) throw new Error(json.error ? json.error.message : `HTTP ${response.status}`);
    return json;
  });
  event.target.value = "";
  if (!data) return;
  if (!data.isbns.length) toast("No ISBN barcode found in that photo.", true);
  for (const scan of data.items) $("#scan-log").prepend(scanEntry(scan));
  refreshReviewCount();
});

// -- review --------------------------------------------------------------------------------------
async function loadReview() {
  const data = await guarded(() => api("/scans?status=review&limit=50"));
  if (!data) return;
  const list = $("#review-list");
  list.replaceChildren();
  if (!data.items.length) list.append(h("li", { class: "meta" }, "Nothing to review."));
  for (const scan of data.items) list.append(reviewCard(scan));
  refreshReviewCount();
}

function reviewCard(scan) {
  const p = scan.parsed;
  const done = async (fn) => { if (await guarded(fn)) loadReview(); };
  const seen = [p.isbn, p.title, (p.authors || []).join(", ")].filter(Boolean).join(" / ");
  return h("li", { class: "card wide" },
    h("h4", {}, `Scan ${scan.id} · ${scan.source}`),
    h("div", {}, h("b", {}, "Scanned: "), seen || "(nothing legible)"),
    scan.raw && scan.raw.text ? h("div", { class: "meta" }, "Card: " + scan.raw.text.split("\n").filter(Boolean).join(" / ")) : null,
    scan.note ? h("div", { class: "meta" }, scan.note) : null,
    h("ul", { class: "cands" }, (scan.candidates || []).map((c, i) => h("li", {},
      h("span", {}, h("span", { class: `pill ${c.score >= 0.8 ? "ok" : c.score >= 0.5 ? "warn" : "bad"}` }, c.score.toFixed(2)), " ",
        h("b", {}, c.title), " — ", (c.authors || []).join(", "), c.year ? ` (${c.year})` : ""),
      h("button", { type: "button", class: "small", onclick: () => done(() => api(`/scans/${scan.id}/accept`, { json: { candidate: i } })) }, "This one")))),
    h("div", { class: "row" },
      p.title ? h("button", { type: "button", class: "ghost small", onclick: () => done(() => api(`/scans/${scan.id}/accept`, { json: {} })) }, "Catalog as scanned") : null,
      h("button", { type: "button", class: "ghost small", onclick: () => done(() => api(`/scans/${scan.id}/retry`, { method: "POST" })) }, "Match again"),
      h("button", { type: "button", class: "ghost small", onclick: () => done(() => api(`/scans/${scan.id}/reject`, { json: {} })) }, "Set aside")));
}

async function refreshReviewCount() {
  const summary = await api("/analytics/summary").catch(() => null);
  if (!summary) return;
  const badge = $("#review-count");
  badge.textContent = String(summary.scans.review);
  badge.hidden = !summary.scans.review;
}

// -- stock ---------------------------------------------------------------------------------------
async function loadStock() {
  const params = new URLSearchParams({ limit: "200" });
  if ($("#stock-status").value) params.set("status", $("#stock-status").value);
  if ($("#stock-location").value) params.set("location", $("#stock-location").value);
  const [copies, shelves] = await Promise.all([guarded(() => api(`/copies?${params}`)), guarded(() => api("/locations"))]);
  if (copies) {
    const table = copyTable(copies.items.map((c) => ({ ...c })), loadStock);
    const rows = table.querySelector ? table.querySelector("tbody") : null;
    $("#stock-table tbody").replaceChildren(...(rows ? rows.children : []));
    for (const row of $("#stock-table tbody").children) {
      const sku = row.children[0].textContent;
      const copy = copies.items.find((c) => c.sku === sku);
      row.children[0].after(h("td", {}, h("a", { href: `#book/${copy.book_id}`, onclick: (e) => { e.preventDefault(); openBook(copy.book_id); } }, copy.title)));
    }
  }
  if (shelves) {
    $("#shelves").replaceChildren(...shelves.items.map((l) => h("li", { style: { paddingLeft: `${l.depth * 1.2}rem` } }, `${l.name} (${l.in_stock})`)));
    $("#location-list").replaceChildren(...shelves.items.map((l) => h("option", { value: l.path })));
  }
}
$("#stock-form").addEventListener("submit", (event) => { event.preventDefault(); loadStock(); });

// -- insights ------------------------------------------------------------------------------------
function bars(container, rows, label, value, format = String) {
  const max = Math.max(1, ...rows.map(value));
  container.replaceChildren(...(rows.length ? rows.map((r) => h("div", { class: "bar" }, h("span", {}, label(r)),
    h("i", { style: { width: `${(100 * value(r)) / max}%` } }), h("span", {}, format(value(r))))) : [h("p", { class: "meta" }, "No data yet.")]));
}

async function loadInsights() {
  const [summary, aging, sales] = await Promise.all([api("/analytics/summary"), api("/analytics/aging"), api("/analytics/sales?period=month&limit=12")].map((p) => guarded(() => p)));
  if (summary) {
    const k = (n, t) => h("div", { class: "kpi" }, h("b", {}, n), h("span", {}, t));
    $("#kpis").replaceChildren(
      k(summary.books, "books catalogued"), k(summary.copies.in_stock, "copies in stock"), k(money(summary.stock_value.retail_cents), "stock at retail"),
      k(summary.sales.units, "copies sold"), k(money(summary.sales.revenue_cents), "revenue"), k(summary.scans.review, "scans to review"));
    $("#quality").replaceChildren(...Object.entries(summary.quality).map(([key, n]) => h("li", {}, h("span", { class: `pill ${n ? "warn" : "ok"}` }, n), " ", key.replaceAll("_", " "))));
  }
  if (aging) bars($("#aging"), aging.items, (r) => r.bucket, (r) => r.copies);
  if (sales) bars($("#sales"), sales.items, (r) => r.period, (r) => r.revenue_cents, money);
  loadBreakdown();
}

async function loadBreakdown() {
  const data = await guarded(() => api(`/analytics/breakdown?by=${encodeURIComponent($("#by").value)}&limit=25`));
  if (!data) return;
  $("#by-table tbody").replaceChildren(...data.items.map((r) => h("tr", {}, h("td", {}, r.key), h("td", { class: "num" }, r.titles),
    h("td", { class: "num" }, r.in_stock), h("td", { class: "num" }, money(r.retail_cents)), h("td", { class: "num" }, r.sold))));
}
$("#by").addEventListener("change", loadBreakdown);

// -- start ---------------------------------------------------------------------------------------
route(false);
runSearch();
refreshReviewCount();
