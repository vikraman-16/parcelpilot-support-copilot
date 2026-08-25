const state = {
  userId: null,
  history: [], // [{role, content}] text-only turns sent back to the API
};

const el = {
  userSelect: document.getElementById("user-select"),
  snapshot: document.getElementById("snapshot-time"),
  messages: document.getElementById("messages"),
  form: document.getElementById("chat-form"),
  input: document.getElementById("chat-input"),
  signalsList: document.getElementById("signals-list"),
  refreshSignals: document.getElementById("refresh-signals"),
};

function apiHeaders() {
  return { "Content-Type": "application/json", "X-User-Id": state.userId };
}

async function loadUsers() {
  const res = await fetch("/api/users");
  const data = await res.json();
  el.userSelect.innerHTML = data.users
    .map((u) => `<option value="${u.id}">${u.name} — ${u.title}</option>`)
    .join("");
  state.userId = data.users[0].id;
  el.userSelect.value = state.userId;
  await loadMe();
}

async function loadMe() {
  const res = await fetch("/api/me", { headers: apiHeaders() });
  const data = await res.json();
  el.snapshot.textContent = data.snapshot_time ? `Dataset snapshot: ${data.snapshot_time}` : "";
}

el.userSelect.addEventListener("change", async () => {
  state.userId = el.userSelect.value;
  state.history = [];
  el.messages.innerHTML = "";
  await loadMe();
  addSystemNote(`Switched user — ${el.userSelect.selectedOptions[0].textContent}`);
});

function addMessage(role, text) {
  const div = document.createElement("div");
  div.className = `msg ${role}`;
  div.textContent = text;
  el.messages.appendChild(div);
  el.messages.scrollTop = el.messages.scrollHeight;
  return div;
}

function addSystemNote(text) {
  addMessage("system", text);
}

function renderTierBadge(container, data) {
  const badge = document.createElement("div");
  badge.className = `tier-badge ${data.tier}`;
  badge.textContent = data.tier === "tier1" ? `⚡ tier1 · ${data.model}` : `🧠 tier2 · ${data.model}`;
  if (data.routing_note) badge.title = data.routing_note;
  container.appendChild(badge);
}

function renderTrace(container, trace) {
  if (!trace || trace.length === 0) return;
  const wrap = document.createElement("div");
  wrap.className = "trace";
  trace.forEach((step) => {
    const chip = document.createElement("span");
    chip.className = "trace-chip";
    chip.title = step.result_summary;
    chip.textContent = `🔧 ${step.tool}(${Object.values(step.input || {}).map(String).join(", ")})`;
    wrap.appendChild(chip);
  });
  container.appendChild(wrap);
}

function renderPendingActions(actions) {
  actions.forEach((action) => {
    const card = document.createElement("div");
    card.className = "pending-action";
    card.innerHTML = `
      <div class="label">⏸ Confirmation needed — ${action.action_type}</div>
      <div>${action.summary || ""}</div>
      <div class="actions">
        <button class="confirm">Confirm</button>
        <button class="cancel">Cancel</button>
      </div>
    `;
    el.messages.appendChild(card);
    el.messages.scrollTop = el.messages.scrollHeight;

    card.querySelector(".confirm").addEventListener("click", async () => {
      const res = await fetch(`/api/actions/${action.action_id}/confirm`, {
        method: "POST",
        headers: apiHeaders(),
      });
      const data = await res.json();
      card.classList.add("resolved");
      card.querySelector(".actions").remove();
      if (res.ok) {
        card.querySelector(".label").textContent = `✅ Confirmed — ${data.action_type}`;
        addSystemNote(`Action ${data.action_id} confirmed and logged (mocked).`);
      } else {
        addSystemNote(`Could not confirm action: ${data.detail || "unknown error"}`);
      }
    });

    card.querySelector(".cancel").addEventListener("click", async () => {
      await fetch(`/api/actions/${action.action_id}/cancel`, { method: "POST", headers: apiHeaders() });
      card.classList.add("resolved");
      card.querySelector(".actions").remove();
      card.querySelector(".label").textContent = `❌ Cancelled — ${action.action_type}`;
    });
  });
}

el.form.addEventListener("submit", async (e) => {
  e.preventDefault();
  const text = el.input.value.trim();
  if (!text) return;
  el.input.value = "";
  addMessage("user", text);

  const submitBtn = el.form.querySelector("button");
  submitBtn.disabled = true;
  const thinking = addMessage("assistant", "Thinking...");

  try {
    const res = await fetch("/api/chat", {
      method: "POST",
      headers: apiHeaders(),
      body: JSON.stringify({ history: state.history, message: text }),
    });
    thinking.remove();

    let data;
    try {
      data = await res.json();
    } catch {
      addSystemNote(`Error: server returned an unreadable response (HTTP ${res.status}).`);
      return;
    }

    if (!res.ok) {
      addSystemNote(`Error: ${data.detail || "request failed"}`);
      return;
    }

    const replyDiv = addMessage("assistant", data.reply);
    renderTierBadge(replyDiv, data);
    renderTrace(replyDiv, data.trace);
    if (data.routing_note) addSystemNote(`ℹ️ ${data.routing_note}`);
    renderPendingActions(data.pending_actions || []);

    state.history.push({ role: "user", content: text });
    state.history.push({ role: "assistant", content: data.reply });
  } catch (err) {
    thinking.remove();
    addSystemNote(`Error: ${err.message}`);
  } finally {
    submitBtn.disabled = false;
  }
});

// --- Tabs --------------------------------------------------------------

document.querySelectorAll(".tab-btn").forEach((btn) => {
  btn.addEventListener("click", () => {
    document.querySelectorAll(".tab-btn").forEach((b) => b.classList.remove("active"));
    document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
    btn.classList.add("active");
    document.getElementById(`tab-${btn.dataset.tab}`).classList.add("active");
    if (btn.dataset.tab === "signals") loadSignals();
  });
});

// --- Signals -------------------------------------------------------------

async function loadSignals() {
  el.signalsList.innerHTML = `<div class="empty-state">Loading...</div>`;
  const res = await fetch("/api/signals", { headers: apiHeaders() });
  const data = await res.json();
  if (!data.signals || data.signals.length === 0) {
    el.signalsList.innerHTML = `<div class="empty-state">No signals right now.</div>`;
    return;
  }
  el.signalsList.innerHTML = "";
  data.signals.forEach((s) => {
    const card = document.createElement("div");
    card.className = "signal-card";
    card.innerHTML = `
      <div class="top">
        <span class="signal-badge ${s.severity}">${s.severity}</span>
        <span class="signal-title">${s.title}</span>
      </div>
      <div class="signal-detail">${s.detail}</div>
      <div class="signal-meta">
        <span>Accounts: ${s.accounts.join(", ") || "—"}</span>
        <span>Evidence: ${s.evidence.join(", ") || "—"}</span>
      </div>
      <div class="signal-action">→ ${s.suggested_action}</div>
    `;
    el.signalsList.appendChild(card);
  });
}

el.refreshSignals.addEventListener("click", loadSignals);

loadUsers();
