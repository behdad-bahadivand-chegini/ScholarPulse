// ScholarPulse page. All feed text is inserted with textContent (never as HTML).
"use strict";

const CATS = {
  paper: { icon: "📄", label: "Paper" },
  news: { icon: "📰", label: "News" },
  research_blog: { icon: "🔬", label: "Research blog" },
  deadline: { icon: "⏰", label: "Deadline" },
};

const state = {
  items: [],
  known: null,        // ids already on the page (null until the first load)
  category: "all",
  unreadOnly: false,
  query: "",
  status: {},
  pollMs: 30000,
};

const $ = (sel) => document.querySelector(sel);

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  };
  const res = await fetch(path, opts);
  if (!res.ok) throw new Error(`${path}: HTTP ${res.status}`);
  return res.json();
}

function safeHref(url) {
  return typeof url === "string" && /^https?:\/\//i.test(url) ? url : null;
}

function relTime(iso) {
  if (!iso) return "";
  const diff = (Date.now() - new Date(iso).getTime()) / 1000;
  if (diff < 60) return "just now";
  if (diff < 3600) return `${Math.round(diff / 60)} min ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)} h ago`;
  return `${Math.round(diff / 86400)} d ago`;
}

function localTime(iso) {
  if (!iso) return "";
  try {
    return new Date(iso).toLocaleString(undefined, {
      timeZone: state.status.timezone || undefined,
      dateStyle: "medium",
      timeStyle: "short",
    });
  } catch (e) {
    return new Date(iso).toLocaleString();
  }
}

// -- rendering ----------------------------------------------------------------------

function matches(item) {
  if (state.category !== "all" && item.category !== state.category) return false;
  if (state.unreadOnly && item.seen) return false;
  if (state.query) {
    const hay = `${item.title} ${item.summary} ${item.reason}`.toLowerCase();
    if (!hay.includes(state.query)) return false;
  }
  return true;
}

function badge(text, cls) {
  const b = document.createElement("span");
  b.className = `badge ${cls}`;
  b.textContent = text;
  return b;
}

function renderCard(item) {
  const node = $("#card-tpl").content.firstElementChild.cloneNode(true);
  node.dataset.id = item.id;
  if (!item.seen) node.classList.add("unseen");
  const cat = CATS[item.category] || { icon: "•", label: item.category };
  node.querySelector(".cat").textContent = `${cat.icon} ${cat.label}`;
  node.querySelector(".sources").textContent = item.links.map((l) => l.label).join(" · ");
  node.querySelector(".date").textContent = item.published_at
    ? localTime(item.published_at)
    : `added ${relTime(item.shown_at)}`;

  const badges = node.querySelector(".badges");
  if (!item.seen) badges.append(badge("New", "new"));
  if (item.urgent) badges.append(badge("Urgent", "urgent"));
  if (item.top) badges.append(badge("Top pick", "top"));
  if (item.score) {
    const s = badge(`${item.score}/10`, "score");
    s.title = item.judge === "fallback" ? "estimated without the AI judge" : "AI relevance score";
    badges.append(s);
  }

  const a = node.querySelector(".title a");
  a.textContent = item.title;
  a.dir = "auto";
  const href = safeHref(item.url);
  if (href) a.href = href;

  let summary = item.summary || "";
  if (item.deadline) summary = `Deadline: ${localTime(item.deadline)}. ${summary}`;
  node.querySelector(".summary").textContent = summary;
  node.querySelector(".reason").textContent = item.reason || "";

  const links = node.querySelector(".links");
  if (href) {
    const open = document.createElement("a");
    open.href = href;
    open.target = "_blank";
    open.rel = "noopener noreferrer";
    open.textContent = "Open ↗";
    links.append(open);
  }
  for (const l of item.links) {
    const lh = safeHref(l.url);
    if (!lh) continue;
    const el = document.createElement("a");
    el.href = lh;
    el.target = "_blank";
    el.rel = "noopener noreferrer";
    el.textContent = `${l.label} ↗`;
    links.append(el);
  }
  // opening any link counts as reading the item
  links.addEventListener("click", (e) => { if (e.target.tagName === "A") markSeen([item.id]); });
  a.addEventListener("click", () => markSeen([item.id]));
  return node;
}

function render() {
  const list = $("#list");
  const visible = state.items.filter(matches);
  list.replaceChildren(...visible.map(renderCard));

  const counts = { all: 0, paper: 0, news: 0, research_blog: 0, deadline: 0 };
  for (const it of state.items) {
    if (state.unreadOnly && it.seen) continue;
    counts.all += 1;
    counts[it.category] = (counts[it.category] || 0) + 1;
  }
  document.querySelectorAll("[data-count]").forEach((el) => {
    const n = counts[el.dataset.count] || 0;
    el.textContent = n ? `(${n})` : "";
  });

  const empty = $("#empty");
  if (visible.length === 0) {
    empty.hidden = false;
    empty.textContent = state.items.length === 0
      ? "Nothing here yet. The first check of all sources takes a few minutes; new items will pop up here."
      : "No items match this filter.";
  } else {
    empty.hidden = true;
  }

  const unseen = state.items.filter((i) => !i.seen).length;
  document.title = unseen ? `(${unseen}) ScholarPulse` : "ScholarPulse";
}

function renderStatus() {
  const s = state.status;
  const el = $("#status");
  el.replaceChildren();
  const dot = document.createElement("span");
  dot.className = "dot" + (s.busy ? " busy" : "");
  el.append(dot);
  let text;
  if (s.busy) text = "Checking sources…";
  else if (s.last_cycle) {
    text = `Updated ${relTime(s.last_cycle)}`;
    if (s.next_cycle) text += ` · next check ${new Date(s.next_cycle).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}`;
  } else text = "Starting…";
  text += ` · ${s.sources_enabled || 0} sources`;
  el.append(document.createTextNode(text));
  $("#refresh").disabled = !!s.busy;

  const problems = [];
  if (s.ai && s.ai !== "ok" && s.ai !== "unknown") {
    problems.push(s.ai === "unreachable"
      ? "The local AI (Ollama) is not running, so new items are waiting. Start Ollama and they will appear."
      : `Ollama is missing a model (${s.ai.replace("missing ", "")}). Run: ollama pull <model>`);
  }
  const bad = (s.source_problems || []).filter((p) => p.failures >= 3);
  if (bad.length) problems.push(`Sources failing: ${bad.map((p) => p.name).join(", ")} (they are retried less often).`);
  const banner = $("#banner");
  banner.hidden = problems.length === 0;
  banner.textContent = problems.join(" ");
}

// -- pop-ups ---------------------------------------------------------------------------

function toast(newItems) {
  const box = document.createElement("div");
  box.className = "toast";
  box.setAttribute("role", "status");
  const title = document.createElement("strong");
  title.textContent = newItems.length === 1 ? "1 new item" : `${newItems.length} new items`;
  const ul = document.createElement("ul");
  for (const it of newItems.slice(0, 4)) {
    const li = document.createElement("li");
    li.textContent = it.title.length > 90 ? it.title.slice(0, 88) + "…" : it.title;
    li.dir = "auto";
    ul.append(li);
  }
  const hint = document.createElement("div");
  hint.className = "hint";
  hint.textContent = newItems.length > 4 ? `and ${newItems.length - 4} more · click to view` : "click to view";
  box.append(title, ul, hint);
  box.addEventListener("click", () => {
    state.category = "all";
    selectTab("all");
    render();
    window.scrollTo({ top: 0, behavior: "smooth" });
    box.remove();
  });
  $("#toasts").append(box);
  setTimeout(() => box.remove(), 15000);
}

function flash(ids) {
  for (const id of ids) {
    const el = document.querySelector(`.card[data-id="${id}"]`);
    if (!el) continue;
    el.classList.add("flash");
    setTimeout(() => el.classList.remove("flash"), 2500);
  }
}

// -- data --------------------------------------------------------------------------------

async function loadItems() {
  const data = await api("/api/items");
  const items = data.items || [];
  const fresh = state.known === null ? [] : items.filter((i) => !state.known.has(i.id));
  state.items = items;
  state.known = new Set(items.map((i) => i.id));
  render();
  if (fresh.length) {
    toast(fresh);
    flash(fresh.map((i) => i.id));
  }
}

async function loadStatus() {
  state.status = await api("/api/status");
  if (state.status.poll_seconds) state.pollMs = Math.max(5, state.status.poll_seconds) * 1000;
  renderStatus();
}

async function markSeen(ids) {
  const targets = ids || state.items.filter((i) => !i.seen).map((i) => i.id);
  if (!targets.length) return;
  for (const it of state.items) if (targets.includes(it.id)) it.seen = true;
  render();
  try {
    await api("/api/seen", ids ? { ids } : {});
  } catch (e) {
    console.warn(e);
  }
}

async function poll() {
  try {
    await Promise.all([loadStatus(), loadItems()]);
  } catch (e) {
    $("#status").textContent = "Cannot reach ScholarPulse. Is it still running?";
  }
  setTimeout(poll, state.status.busy ? 5000 : state.pollMs);
}

// -- controls ----------------------------------------------------------------------------

function selectTab(cat) {
  document.querySelectorAll("#tabs button").forEach((b) => {
    b.setAttribute("aria-selected", String(b.dataset.cat === cat));
  });
}

$("#tabs").addEventListener("click", (e) => {
  const btn = e.target.closest("button[data-cat]");
  if (!btn) return;
  state.category = btn.dataset.cat;
  selectTab(state.category);
  render();
});
$("#unread").addEventListener("change", (e) => { state.unreadOnly = e.target.checked; render(); });
$("#search").addEventListener("input", (e) => { state.query = e.target.value.trim().toLowerCase(); render(); });
$("#markall").addEventListener("click", () => markSeen(null));
$("#refresh").addEventListener("click", async () => {
  $("#refresh").disabled = true;
  try {
    await api("/api/refresh", {});
    state.status.busy = true;
    renderStatus();
    setTimeout(loadStatus, 1500);
  } catch (e) {
    $("#refresh").disabled = false;
  }
});

poll();
