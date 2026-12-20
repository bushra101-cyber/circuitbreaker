// Set this after deploying the API, e.g. https://abc.execute-api.region.amazonaws.com
const API_BASE_URL = "https://circuitbreaker-m1wa.onrender.com";

const SESSION_KEY = "cb_session";
const POLL_INTERVAL_MS = 3000;
const MAX_PLAYERS = 4;

let session = loadSession();
let currentState = null;
let pollTimer = null;
let lastInitializedRound = null;
let isBusy = false;

// --- DOM helpers ---
const el = (id) => document.getElementById(id);

function node(tag, className, text) {
  const elem = document.createElement(tag);
  if (className) elem.className = className;
  if (text !== undefined && text !== null) elem.textContent = String(text);
  return elem;
}

function showMessage(text, kind = "info") {
  const banner = el("message");
  if (!text) {
    banner.hidden = true;
    banner.textContent = "";
    banner.className = "message-banner";
    return;
  }
  banner.textContent = text;
  banner.className = `message-banner${kind === "info" ? "" : ` ${kind}`}`;
  banner.hidden = false;
}

function setStatusPill(text) {
  el("status-text").textContent = text;
}

function showView(viewId) {
  ["view-landing", "view-lobby", "view-game", "view-results"].forEach((id) => {
    el(id).hidden = id !== viewId;
  });
  el("leave-room").hidden = viewId === "view-landing";
}

// --- Session storage (per-tab so 4 tabs can simulate 4 players) ---
function loadSession() {
  try {
    const raw = sessionStorage.getItem(SESSION_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw);
    if (parsed && parsed.roomCode && parsed.playerId && parsed.playerToken) {
      return parsed;
    }
  } catch (_) {
    // Ignore storage errors (e.g. private browsing restrictions).
  }
  return null;
}

function saveSession(next) {
  session = next;
  try {
    if (next) {
      sessionStorage.setItem(SESSION_KEY, JSON.stringify(next));
    } else {
      sessionStorage.removeItem(SESSION_KEY);
    }
  } catch (_) {
    // Ignore storage errors.
  }
}

// --- API client ---
async function api(path, options = {}) {
  const baseUrl = API_BASE_URL.replace(/\/+$/, "");
  if (!baseUrl) {
    throw new Error("API_BASE_URL is not configured yet. Follow the deployment steps in README.md.");
  }
  const headers = { "Content-Type": "application/json", ...(options.headers || {}) };
  if (session && session.playerToken && !options.skipAuth) {
    headers["x-player-token"] = session.playerToken;
  }
  const response = await fetch(`${baseUrl}${path}`, {
    ...options,
    headers,
  });
  let data = {};
  try {
    data = await response.json();
  } catch (_) {
    data = {};
  }
  if (!response.ok) {
    const error = new Error(data.error || `Request failed (${response.status})`);
    error.status = response.status;
    throw error;
  }
  return data;
}

function getMe(state) {
  if (!state || !session) return null;
  return state.players.find((p) => p.player_id === session.playerId) || null;
}

// --- Polling ---
function stopPolling() {
  if (pollTimer !== null) {
    clearInterval(pollTimer);
    pollTimer = null;
  }
}

function startPolling() {
  stopPolling();
  if (!session) return;
  pollTimer = setInterval(() => {
    if (document.hidden || isBusy) return;
    refreshRoomState({ silent: true });
  }, POLL_INTERVAL_MS);
}

async function refreshRoomState({ silent = false } = {}) {
  if (!session) return;
  try {
    const data = await api(`/rooms/${encodeURIComponent(session.roomCode)}`);
    currentState = data.state;
    renderState(currentState);
    if (currentState.status === "COMPLETED") {
      stopPolling();
    }
  } catch (error) {
    if (error.status === 401 || error.status === 404) {
      leaveRoom(error.message, "error");
      return;
    }
    if (!silent) {
      showMessage(error.message, "error");
    }
  }
}

function leaveRoom(bannerText = "", bannerKind = "info") {
  stopPolling();
  saveSession(null);
  currentState = null;
  lastInitializedRound = null;
  showView("view-landing");
  setStatusPill(API_BASE_URL ? "API READY" : "SYSTEM STANDBY");
  showMessage(bannerText, bannerKind);
}

// --- Rendering ---
function renderState(state) {
  if (!state) {
    showView("view-landing");
    return;
  }
  if (state.status === "LOBBY") {
    renderLobby(state);
  } else if (state.status === "IN_PROGRESS") {
    renderGame(state);
  } else if (state.status === "COMPLETED") {
    renderResults(state);
  }
}

function renderLobby(state) {
  showView("view-lobby");
  setStatusPill(`LOBBY · ${state.player_count}/${MAX_PLAYERS}`);
  el("lobby-room-code").textContent = session ? session.roomCode : "------";
  el("lobby-player-count").textContent = `${state.player_count} / ${MAX_PLAYERS} players joined`;

  const me = getMe(state);
  const objCard = el("lobby-objective-card");
  if (me && me.private_objective) {
    objCard.hidden = false;
    el("lobby-building-name").textContent = me.building_name;
    el("lobby-private-objective").textContent = me.private_objective;
  } else {
    objCard.hidden = true;
  }

  const grid = el("lobby-players");
  grid.innerHTML = "";
  for (let i = 0; i < MAX_PLAYERS; i++) {
    const player = state.players[i];
    if (!player) {
      const empty = node("div", "player-card empty");
      const left = node("div");
      left.appendChild(node("strong", "", "Open slot"));
      left.appendChild(node("small", "", "Waiting for a neighbour to join"));
      empty.appendChild(left);
      empty.appendChild(node("span", "badge", "EMPTY"));
      grid.appendChild(empty);
      continue;
    }
    const isYou = session && player.player_id === session.playerId;
    const card = node("div", `player-card${isYou ? " you" : ""}`);
    const left = node("div");
    left.appendChild(node("strong", "", isYou ? `${player.name} (You)` : player.name));
    left.appendChild(node("small", "", player.building_name));
    const badge = node("span", `badge ${player.ready ? "ready" : "waiting"}`, player.ready ? "READY" : "WAITING");
    card.appendChild(left);
    card.appendChild(badge);
    grid.appendChild(card);
  }

  const readyBtn = el("toggle-ready");
  readyBtn.textContent = me && me.ready ? "Mark Not Ready" : "Mark Ready";
  readyBtn.disabled = !me;

  const allReady = state.player_count === MAX_PLAYERS && state.players.every((p) => p.ready);
  el("start-game").disabled = !allReady;
}

function describeEventEffects(event) {
  if (!event) return "";
  const parts = [];
  if (event.capacity_delta) {
    const sign = event.capacity_delta > 0 ? "+" : "";
    parts.push(`Grid capacity ${sign}${event.capacity_delta}`);
  }
  if (event.temperature_delta) {
    const sign = event.temperature_delta > 0 ? "+" : "";
    parts.push(`Temperature ${sign}${event.temperature_delta}°C`);
  }
  if (event.heating_delta) {
    const sign = event.heating_delta > 0 ? "+" : "";
    parts.push(`All heating need ${sign}${event.heating_delta}`);
  }
  const buildingDeltas = event.building_heating_deltas || {};
  Object.entries(buildingDeltas).forEach(([role, delta]) => {
    const sign = delta > 0 ? "+" : "";
    parts.push(`${role} heating need ${sign}${delta}`);
  });
  return parts.length ? parts.join(" · ") : "Standard winter conditions";
}

function updateAllocationUI() {
  const me = getMe(currentState);
  if (!me || !me.building_spec) return;
  const spec = me.building_spec;
  const essential = Number(el("input-essential").value);
  const heating = Number(el("input-heating").value);
  const optional = Number(el("input-optional").value);
  const total = essential + heating + optional;

  el("label-essential").textContent = String(essential);
  el("label-heating").textContent = String(heating);
  el("label-optional").textContent = String(optional);
  el("allocation-total").textContent = `${total} / ${spec.max_allocation}`;

  const totalBar = el("allocation-total").parentElement;
  const errEl = el("allocation-error");
  let errorText = "";
  if (essential > spec.max_essential) {
    errorText = `Essential allocation cannot exceed ${spec.max_essential}.`;
  } else if (heating > spec.max_heating) {
    errorText = `Heating allocation cannot exceed ${spec.max_heating}.`;
  } else if (total > spec.max_allocation) {
    errorText = `Total (${total}) exceeds your building limit of ${spec.max_allocation}. Reduce one category.`;
  }

  totalBar.classList.toggle("over-limit", Boolean(errorText));
  errEl.hidden = !errorText;
  errEl.textContent = errorText;
  el("submit-decision").disabled = Boolean(errorText) || isBusy;
}

function initAllocationSliders(state, me) {
  const spec = me.building_spec;
  if (!spec) return;

  el("input-essential").max = String(spec.max_essential);
  el("input-heating").max = String(spec.max_heating);
  el("input-optional").max = String(spec.max_allocation);
  el("limit-essential").textContent = `Allowed: 0 – ${spec.max_essential}`;
  el("limit-heating").textContent = `Allowed: 0 – ${spec.max_heating}`;

  if (lastInitializedRound !== state.round) {
    const defaultEss = Math.min(spec.essential, spec.max_allocation, spec.max_essential);
    const defaultHeat = Math.min(
      spec.effective_heating_need,
      spec.max_allocation - defaultEss,
      spec.max_heating
    );
    el("input-essential").value = String(defaultEss);
    el("input-heating").value = String(defaultHeat);
    el("input-optional").value = "0";
    lastInitializedRound = state.round;
  }
  updateAllocationUI();
}

function renderGame(state) {
  showView("view-game");
  setStatusPill(`ROUND ${state.round} OF ${state.max_rounds}`);

  el("game-round").textContent = "";
  el("game-round").append(String(state.round), " ", node("em", "", `/ ${state.max_rounds}`));

  el("game-temp").textContent = `${state.temperature_c}°C`;
  const coldDelta = state.cold_heating_delta || 0;
  const coldLabel = coldDelta === 0 ? "Mild" : coldDelta === 1 ? "Cold" : "Freezing";
  el("game-cold-delta").textContent = `${coldLabel} (+${coldDelta} heat)`;

  el("game-capacity").textContent = "";
  el("game-capacity").append(String(state.effective_capacity), " ", node("em", "", "units"));
  el("game-base-capacity").textContent = `Base ${state.grid_capacity}`;

  el("game-submitted").textContent = "";
  el("game-submitted").append(String(state.submitted_count), " ", node("em", "", `/ ${MAX_PLAYERS}`));

  // Event banner
  const event = state.current_event;
  el("event-name").textContent = event ? event.name : "—";
  el("event-description").textContent = event ? event.description : "";
  el("event-effects").textContent = describeEventEffects(event);

  // Own building card
  const me = getMe(state);
  if (me) {
    el("own-building-name").textContent = me.building_name;
    el("own-private-objective").textContent = me.private_objective || "—";
    el("own-objective-rounds").textContent = `Met: ${me.objective_met_rounds || 0} rounds`;
    el("own-objective-bonus").textContent = `Bonus: +${Number(me.objective_bonus_total || 0).toFixed(1)} pts`;

    if (me.building_spec) {
      el("need-essential").textContent = String(me.building_spec.essential);
      el("need-heating").textContent = String(me.building_spec.effective_heating_need);
      el("need-max").textContent = String(me.building_spec.max_allocation);
    }

    const form = el("allocation-form");
    const submittedBox = el("submitted-box");
    if (me.submitted && me.decision) {
      form.hidden = true;
      submittedBox.hidden = false;
      const d = me.decision;
      const sum = d.essential + d.heating + d.optional;
      el("submitted-summary").textContent =
        `Essential: ${d.essential} · Heating: ${d.heating} · Optional: ${d.optional} (Total ${sum})`;
    } else {
      form.hidden = false;
      submittedBox.hidden = true;
      initAllocationSliders(state, me);
    }
  }

  // Neighbourhood player list
  const list = el("game-players");
  list.innerHTML = "";
  state.players.forEach((player) => {
    const isYou = session && player.player_id === session.playerId;
    const card = node("div", `player-card${isYou ? " you" : ""}`);
    const left = node("div");
    left.appendChild(node("strong", "", isYou ? `${player.name} (You)` : player.name));
    left.appendChild(node("small", "", `${player.building_name} · ${Number(player.score).toFixed(1)} pts`));
    const badge = node(
      "span",
      `badge ${player.submitted ? "submitted" : "waiting"}`,
      player.submitted ? "SUBMITTED" : "DECIDING"
    );
    card.appendChild(left);
    card.appendChild(badge);
    list.appendChild(card);
  });

  renderLatestRoundResult(state.last_result);
}

function renderLatestRoundResult(result) {
  const card = el("round-result-card");
  if (!result) {
    card.hidden = true;
    return;
  }
  card.hidden = false;
  el("result-heading").textContent = `Round ${result.round} — ${result.event.name}`;
  const pill = el("result-overload-pill");
  if (result.overload > 0) {
    pill.textContent = `● OVERLOAD: +${result.overload} UNITS`;
    pill.className = "live-tag danger";
  } else {
    pill.textContent = "● GRID STABLE";
    pill.className = "live-tag ok";
  }

  el("res-stability").textContent = `${result.grid_stability}%`;
  el("res-comfort").textContent = `${result.average_comfort}%`;
  el("res-critical").textContent = `${result.critical_needs_score}%`;
  el("res-fairness").textContent = `${result.fairness_score}%`;
  el("res-overall").textContent = `${result.neighbourhood_score}`;
  el("result-demand-line").textContent =
    `Total demand ${result.total_demand} vs capacity ${result.capacity} units at ${result.temperature_c}°C.`;

  const tbody = el("result-buildings-body");
  tbody.innerHTML = "";
  Object.entries(result.buildings).forEach(([pid, br]) => {
    const isYou = session && pid === session.playerId;
    const tr = node("tr", isYou ? "you-row" : "");
    const alloc = br.allocation;
    tr.appendChild(node("td", "", isYou ? `${br.building_name} (You)` : br.building_name));
    tr.appendChild(node("td", "mono", `${alloc.essential} / ${alloc.heating} / ${alloc.optional}`));
    tr.appendChild(node("td", "mono", String(br.round_need)));
    tr.appendChild(node("td", "mono", `${br.comfort}%`));
    tr.appendChild(node("td", "", br.critical_needs_met ? "Met" : `Short (${br.critical_score}%)`));
    tr.appendChild(node("td", "mono", `${br.efficiency}%`));

    const objCell = node("td");
    if (isYou && typeof br.objective_met === "boolean") {
      const badge = node(
        "span",
        `badge ${br.objective_met ? "met" : "waiting"}`,
        br.objective_met ? `MET (+${Number(br.objective_bonus).toFixed(0)})` : "MISSED"
      );
      objCell.appendChild(badge);
    } else {
      objCell.appendChild(node("span", "muted-note", "Private"));
    }
    tr.appendChild(objCell);
    tbody.appendChild(tr);
  });
}

function renderResults(state) {
  showView("view-results");
  setStatusPill("SIMULATION COMPLETE");

  const history = state.history || [];
  const avg = (key) => {
    if (!history.length) return "—";
    const total = history.reduce((acc, r) => acc + Number(r[key] || 0), 0);
    return (total / history.length).toFixed(1);
  };

  const avgGrid = el("final-averages");
  avgGrid.innerHTML = "";
  [
    ["AVG STABILITY", `${avg("grid_stability")}%`, false],
    ["AVG COMFORT", `${avg("average_comfort")}%`, false],
    ["AVG CRITICAL", `${avg("critical_needs_score")}%`, false],
    ["AVG FAIRNESS", `${avg("fairness_score")}%`, false],
    ["NEIGHBOURHOOD", avg("neighbourhood_score"), true],
  ].forEach(([label, value, highlight]) => {
    const stat = node("div", `grid-stat${highlight ? " highlight" : ""}`);
    stat.appendChild(node("small", "", label));
    stat.appendChild(node("strong", "", value));
    avgGrid.appendChild(stat);
  });

  const sorted = [...state.players].sort((a, b) => Number(b.score) - Number(a.score));
  const standings = el("final-standings");
  standings.innerHTML = "";
  sorted.forEach((player, idx) => {
    const isYou = session && player.player_id === session.playerId;
    const row = node("div", `standing-row${idx === 0 ? " rank-1" : ""}${isYou ? " you" : ""}`);
    const left = node("div", "standing-left");
    left.appendChild(node("span", "rank-num", `#${idx + 1}`));
    const info = node("div");
    info.appendChild(node("strong", "", isYou ? `${player.name} (You)` : player.name));
    const sub = isYou
      ? `${player.building_name} · Objective met ${player.objective_met_rounds || 0}/6 (+${Number(player.objective_bonus_total || 0).toFixed(1)} bonus)`
      : player.building_name;
    info.appendChild(node("small", "muted-note", sub));
    left.appendChild(info);
    row.appendChild(left);
    row.appendChild(node("span", "standing-score", `${Number(player.score).toFixed(1)} pts`));
    standings.appendChild(row);
  });

  const historyBody = el("history-body");
  historyBody.innerHTML = "";
  history.forEach((r) => {
    const tr = node("tr");
    tr.appendChild(node("td", "mono", String(r.round)));
    tr.appendChild(node("td", "", r.event.name));
    tr.appendChild(node("td", "mono", `${r.temperature_c}°C`));
    tr.appendChild(node("td", "mono", `${r.total_demand} / ${r.capacity}`));
    tr.appendChild(node("td", "mono", `${r.grid_stability}%`));
    tr.appendChild(node("td", "mono", `${r.average_comfort}%`));
    tr.appendChild(node("td", "mono", `${r.critical_needs_score}%`));
    tr.appendChild(node("td", "mono", `${r.fairness_score}%`));
    tr.appendChild(node("td", "mono", String(r.neighbourhood_score)));
    historyBody.appendChild(tr);
  });
}

// --- Event handlers ---
async function handleCreateRoom() {
  const name = el("player-name").value.trim();
  if (!name) {
    showMessage("Enter your name before creating a neighbourhood.", "error");
    el("player-name").focus();
    return;
  }
  isBusy = true;
  el("create-room").disabled = true;
  try {
    const data = await api("/rooms", {
      method: "POST",
      skipAuth: true,
      body: JSON.stringify({ name }),
    });
    saveSession({
      roomCode: data.room_code,
      playerId: data.player_id,
      playerToken: data.player_token,
    });
    lastInitializedRound = null;
    currentState = data.state;
    showMessage(`Room ${data.room_code} created. Share the code with 3 other players!`, "success");
    renderState(currentState);
    startPolling();
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    isBusy = false;
    el("create-room").disabled = false;
  }
}

async function handleJoinRoom() {
  const name = el("player-name").value.trim();
  const code = el("room-code").value.trim().toUpperCase();
  if (!name) {
    showMessage("Enter your name before joining a room.", "error");
    el("player-name").focus();
    return;
  }
  if (!code) {
    showMessage("Enter a room code first.", "error");
    el("room-code").focus();
    return;
  }
  isBusy = true;
  el("join-room").disabled = true;
  try {
    const data = await api(`/rooms/${encodeURIComponent(code)}/join`, {
      method: "POST",
      skipAuth: true,
      body: JSON.stringify({ name }),
    });
    saveSession({
      roomCode: data.room_code,
      playerId: data.player_id,
      playerToken: data.player_token,
    });
    lastInitializedRound = null;
    currentState = data.state;
    showMessage(`Joined room ${data.room_code}!`, "success");
    renderState(currentState);
    startPolling();
  } catch (error) {
    showMessage(error.message, "error");
  } finally {
    isBusy = false;
    el("join-room").disabled = false;
  }
}

async function handleToggleReady() {
  if (!session || !currentState) return;
  const me = getMe(currentState);
  const nextReady = !(me && me.ready);
  isBusy = true;
  el("toggle-ready").disabled = true;
  try {
    const data = await api(`/rooms/${encodeURIComponent(session.roomCode)}/ready`, {
      method: "POST",
      body: JSON.stringify({ ready: nextReady }),
    });
    currentState = data.state;
    showMessage(nextReady ? "You are marked ready." : "Readiness cleared.", "info");
    renderState(currentState);
  } catch (error) {
    if (error.status === 409) {
      showMessage("Room updated by another player — refreshed. Please try again.", "info");
      await refreshRoomState({ silent: true });
    } else {
      showMessage(error.message, "error");
    }
  } finally {
    isBusy = false;
    el("toggle-ready").disabled = false;
  }
}

async function handleStartGame() {
  if (!session) return;
  isBusy = true;
  el("start-game").disabled = true;
  try {
    const data = await api(`/rooms/${encodeURIComponent(session.roomCode)}/start`, {
      method: "POST",
      body: JSON.stringify({}),
    });
    lastInitializedRound = null;
    currentState = data.state;
    showMessage("Game started! Allocate power for Round 1.", "success");
    renderState(currentState);
  } catch (error) {
    if (error.status === 409) {
      showMessage("Room updated by another player — refreshed. Please try again.", "info");
      await refreshRoomState({ silent: true });
    } else {
      showMessage(error.message, "error");
    }
  } finally {
    isBusy = false;
  }
}

async function handleSubmitDecision(event) {
  event.preventDefault();
  if (!session || !currentState) return;
  const payload = {
    essential: Number(el("input-essential").value),
    heating: Number(el("input-heating").value),
    optional: Number(el("input-optional").value),
  };
  isBusy = true;
  el("submit-decision").disabled = true;
  try {
    const data = await api(`/rooms/${encodeURIComponent(session.roomCode)}/decision`, {
      method: "POST",
      body: JSON.stringify(payload),
    });
    currentState = data.state;
    if (data.round_resolved) {
      lastInitializedRound = null;
      showMessage("All four players submitted — round resolved!", "success");
    } else {
      showMessage(`Allocation submitted (${data.submitted_count}/${MAX_PLAYERS} players done).`, "success");
    }
    renderState(currentState);
    if (currentState.status === "COMPLETED") {
      stopPolling();
    }
  } catch (error) {
    if (error.status === 409) {
      showMessage("Another player submitted at the same moment — refreshed. Please submit again.", "info");
      await refreshRoomState({ silent: true });
    } else {
      showMessage(error.message, "error");
    }
  } finally {
    isBusy = false;
    updateAllocationUI();
  }
}

// --- Wiring ---
el("create-room").addEventListener("click", handleCreateRoom);
el("join-room").addEventListener("click", handleJoinRoom);
el("toggle-ready").addEventListener("click", handleToggleReady);
el("start-game").addEventListener("click", handleStartGame);
el("allocation-form").addEventListener("submit", handleSubmitDecision);
el("leave-room").addEventListener("click", () => leaveRoom("Left the room."));
el("play-again").addEventListener("click", () => leaveRoom(""));

el("copy-code").addEventListener("click", async () => {
  if (!session) return;
  try {
    await navigator.clipboard.writeText(session.roomCode);
    showMessage(`Copied room code ${session.roomCode}.`, "success");
  } catch (_) {
    showMessage(`Room code: ${session.roomCode}`, "info");
  }
});

["input-essential", "input-heating", "input-optional"].forEach((id) => {
  el(id).addEventListener("input", updateAllocationUI);
});

el("room-code").addEventListener("keydown", (e) => {
  if (e.key === "Enter") handleJoinRoom();
});

// Initialize on load
(function init() {
  if (API_BASE_URL) {
    el("landing-hint").textContent = "API configured. Enter your name to create or join a room.";
    setStatusPill("API READY");
  }
  if (session && API_BASE_URL) {
    refreshRoomState().then(() => {
      if (session && currentState && currentState.status !== "COMPLETED") {
        startPolling();
      }
    });
  } else if (session && !API_BASE_URL) {
    saveSession(null);
  }
})();
