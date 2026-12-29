/* ============================================================
   SQUADX · 1v1 IPL DRAFT — Multiplayer Draft & H2H Match Client
   ============================================================ */

const NAME_KEY = "ipldraft_player_name_v1";
const ROOM_SESSION_KEY = "squadx_active_room_v1";

const state = {
  meta: null,
  mode: null,          // "online" | "local"
  roomCode: null,
  myNum: 1,            // 1 or 2 (in online mode)
  myToken: null,
  room: null,          // latest server room snapshot
  pollTimer: null,
  selectedPlayerId: null,
  mobileXiTab: 1,
  draftViewMode: "list", // "list" | "field"
  fieldSide: 1,
  soundOn: true,
  // Local Pass & Play state
  local: null,
  // Simulation playback
  simMatch: null,
  simTimer: null,
  simBreakTimer: null,
  simCountdownTimer: null,
  simSpeed: 1,
  simInningNum: 1,
  resultInnTab: 1,
  lastCoinFlipKey: null,
  tossRevealTimer: null,
  draftTossAnimating: false,
  lastDraftToastKey: null,
};

const $ = (s) => document.querySelector(s);
const $$ = (s) => Array.from(document.querySelectorAll(s));

/* ---------- Synthesized Web Audio Cricket SFX ---------- */
let _audioCtx = null;
function getAudioCtx() {
  if (!state.soundOn) return null;
  if (!_audioCtx) {
    const AC = window.AudioContext || window.webkitAudioContext;
    if (AC) _audioCtx = new AC();
  }
  if (_audioCtx && _audioCtx.state === "suspended") _audioCtx.resume().catch(() => {});
  return _audioCtx;
}
function playTone(freq, dur, type = "triangle", vol = 0.08, slideTo = null) {
  const ctx = getAudioCtx();
  if (!ctx) return;
  const osc = ctx.createOscillator();
  const gain = ctx.createGain();
  osc.type = type;
  osc.frequency.setValueAtTime(freq, ctx.currentTime);
  if (slideTo) osc.frequency.exponentialRampToValueAtTime(slideTo, ctx.currentTime + dur);
  gain.gain.setValueAtTime(vol, ctx.currentTime);
  gain.gain.exponentialRampToValueAtTime(0.001, ctx.currentTime + dur);
  osc.connect(gain);
  gain.connect(ctx.destination);
  osc.start();
  osc.stop(ctx.currentTime + dur);
}
const sfx = {
  tick: () => playTone(620, 0.04, "square", 0.03),
  bat: () => { playTone(210, 0.09, "triangle", 0.14, 90); playTone(520, 0.04, "sine", 0.06); },
  coin: () => { playTone(1250, 0.18, "sine", 0.09, 1720); setTimeout(() => playTone(1580, 0.22, "sine", 0.06), 110); },
  four: () => { playTone(240, 0.08, "triangle", 0.12, 110); setTimeout(() => playTone(523, 0.18, "sine", 0.07), 80); },
  six: () => { playTone(190, 0.1, "triangle", 0.16, 80); setTimeout(() => playTone(587, 0.22, "sine", 0.09), 70); setTimeout(() => playTone(880, 0.3, "sine", 0.07), 160); },
  wicket: () => { playTone(440, 0.14, "sawtooth", 0.08, 120); setTimeout(() => playTone(180, 0.2, "square", 0.07, 65), 90); },
};

function roleIcon(roleBadge, isWk) {
  if (isWk) return "🧤";
  return { BAT: "🏏", PWR: "⚡", AR: "⚔", BWL: "🔴" }[roleBadge] || "🏏";
}

const FIELD_COORDS = [
  [50, 12],  // 1 WK behind stumps
  [27, 25],  // 2 Slip / Gully
  [73, 25],  // 3 Third man / Fine
  [14, 48],  // 4 Point
  [86, 48],  // 5 Cover
  [26, 68],  // 6 Mid-wicket
  [74, 68],  // 7 Mid-off
  [38, 86],  // 8 Long-on
  [62, 86],  // 9 Long-off
  [50, 32],  // 10 Bowler/Mid-on
  [50, 68],  // 11 Straight boundary
];

function ratingTierClass(val) {
  if (val >= 90) return "t-elite";
  if (val >= 85) return "t-strong";
  if (val >= 80) return "t-solid";
  return "t-low";
}

function showToast(msg) {
  const el = $("#toast");
  el.textContent = msg;
  el.classList.remove("hidden");
  clearTimeout(showToast._t);
  showToast._t = setTimeout(() => el.classList.add("hidden"), 2500);
}

function switchView(name) {
  $$(".view").forEach((v) => v.classList.remove("active"));
  $(`#view-${name}`).classList.add("active");
  window.scrollTo({ top: 0, behavior: "smooth" });
  if (typeof sendAnalyticsPing === "function") sendAnalyticsPing(name, false);
}

function stopPolling() {
  clearInterval(state.pollTimer);
  state.pollTimer = null;
}

function getMyName() {
  const val = ($("#input-player-name").value || "").trim().toUpperCase();
  if (val) {
    localStorage.setItem(NAME_KEY, val);
    return val;
  }
  return "PLAYER 1";
}

/* ---------- Init ---------- */
async function init() {
  const saved = localStorage.getItem(NAME_KEY);
  if (saved) $("#input-player-name").value = saved;

  bindEvents();
  startAnalyticsHeartbeat();
  try {
    const res = await fetch("/api/squad-meta");
    if (!res.ok) throw new Error("API error");
    state.meta = await res.json();
    $("#odometer-count").textContent = Number(state.meta.total_players).toLocaleString();
    $("#meta-matches").textContent = Number(state.meta.total_matches).toLocaleString();

    const btn = $("#btn-find-random");
    btn.disabled = false;
    btn.innerHTML = '<span class="btn-ico">&#9889;</span> FIND RANDOM OPPONENT';

    // Auto-reconnect on accidental refresh OR auto-fill invite code from URL (?room=ABCDE)
    const savedRaw = sessionStorage.getItem(ROOM_SESSION_KEY);
    let reconnected = false;
    if (savedRaw) {
      try {
        const s = JSON.parse(savedRaw);
        if (s?.code && s?.player_token) {
          const rr = await fetch(`/api/rooms/${s.code}?token=${encodeURIComponent(s.player_token)}`);
          if (rr.ok) {
            const room = await rr.json();
            if (room.status !== "completed") {
              enterOnlineRoom({ code: s.code, player_num: s.player_num, player_token: s.player_token, room });
              showToast(`Reconnected to room ${s.code}!`);
              reconnected = true;
            } else {
              sessionStorage.removeItem(ROOM_SESSION_KEY);
            }
          } else {
            sessionStorage.removeItem(ROOM_SESSION_KEY);
          }
        }
      } catch {
        sessionStorage.removeItem(ROOM_SESSION_KEY);
      }
    }
    if (!reconnected) {
      const urlCode = new URLSearchParams(window.location.search).get("room");
      if (urlCode) {
        $("#input-join-code").value = urlCode.toUpperCase().slice(0, 5);
        showToast(`Room code ${urlCode.toUpperCase()} ready — click JOIN!`);
      }
    }
  } catch (err) {
    console.error(err);
    $("#btn-find-random").textContent = "SERVER OFFLINE";
    showToast("Could not connect to backend");
  }
}

/* ---------- Bind UI Events ---------- */
function bindEvents() {
  $("#btn-wordmark").onclick = leaveToHome;
  $("#btn-top-play").onclick = () => {
    if (state.mode) return;
    $("#input-player-name").focus();
  };
  $("#btn-theme").onclick = () => {
    const html = document.documentElement;
    html.setAttribute("data-theme", html.getAttribute("data-theme") === "night" ? "day" : "night");
  };
  $("#btn-sound").onclick = () => {
    state.soundOn = !state.soundOn;
    $("#icon-sound").textContent = state.soundOn ? "🔊" : "🔇";
    if (state.soundOn) sfx.tick();
  };

  // Home CTAs
  $("#btn-find-random").onclick = findRandomMatch;
  $("#btn-create-room").onclick = () => createOnlineRoom("private");
  $("#btn-play-bot").onclick = () => createOnlineRoom("bot");
  $("#btn-join-room").onclick = joinOnlineRoom;
  $("#btn-local-2p").onclick = startLocal2P;

  $("#input-join-code").onkeydown = (e) => {
    if (e.key === "Enter") joinOnlineRoom();
  };

  // Lobby CTAs
  $("#btn-copy-code").onclick = () => copyText(state.roomCode, `Copied room code: ${state.roomCode}`);
  $("#btn-copy-link").onclick = () => {
    const url = `${window.location.origin}/?room=${state.roomCode}`;
    copyText(url, "Invite link copied!");
  };
  $("#btn-lobby-bot").onclick = addBotToRoom;
  $("#btn-lobby-leave").onclick = leaveToHome;

  // Draft CTAs
  $("#btn-spin").onclick = handleSpinClick;
  $("#btn-reroll").onclick = handleRerollClick;
  $("#btn-local-autofill").onclick = localAutoFillBoth;
  $("#btn-draft-leave").onclick = leaveToHome;

  $$(".xi-mobile-tabs .tab-btn").forEach((b) => {
    b.onclick = () => {
      state.mobileXiTab = Number(b.dataset.xi);
      updateMobileXiTabs();
    };
  });

  $$(".vm-btn").forEach((b) => {
    b.onclick = () => {
      state.draftViewMode = b.dataset.vm;
      $$(".vm-btn").forEach((x) => x.classList.toggle("active", x.dataset.vm === state.draftViewMode));
      const isField = state.draftViewMode === "field";
      $("#field-preview").classList.toggle("hidden", !isField);
      $(".dual-boards").classList.toggle("hidden", isField);
      const activeR = state.mode === "local" ? state.local : state.room;
      if (isField && activeR) renderFieldXI(activeR);
    };
  });
  $$("[data-fside]").forEach((b) => {
    b.onclick = () => {
      state.fieldSide = Number(b.dataset.fside);
      $$("[data-fside]").forEach((x) => x.classList.toggle("active", Number(x.dataset.fside) === state.fieldSide));
      const activeR = state.mode === "local" ? state.local : state.room;
      if (activeR) renderFieldXI(activeR);
    };
  });

  // Sim CTAs
  $("#btn-sim-skip").onclick = finishSimImmediately;

  // Coin Toss CTAs (Pre-Draft & Match Toss)
  $("#btn-call-heads").onclick = () => handleTossCall("heads");
  $("#btn-call-tails").onclick = () => handleTossCall("tails");
  $("#btn-choose-first").onclick = () => handleTossChoose("first");
  $("#btn-choose-second").onclick = () => handleTossChoose("second");
  $("#btn-choose-bat").onclick = () => handleTossChoose("bat");
  $("#btn-choose-bowl").onclick = () => handleTossChoose("bowl");
  $("#btn-takeover-bot").onclick = takeoverAbandonedOpponent;

  // Result CTAs
  $("#tab-inn-1").onclick = () => { state.resultInnTab = 1; renderScorecards(); };
  $("#tab-inn-2").onclick = () => { state.resultInnTab = 2; renderScorecards(); };
  $("#btn-res-share").onclick = shareResult;
  $("#btn-res-rematch").onclick = handleRematch;
  $("#btn-res-home").onclick = leaveToHome;

  // Modals & Drawer
  $("#btn-open-honours").onclick = openHonoursModal;
  $("#btn-open-explorer").onclick = openExplorerModal;
  $("#btn-open-howto").onclick = () => {
    leaveToHome();
    setTimeout(() => $("#sec-howto").scrollIntoView({ behavior: "smooth" }), 60);
  };
  $("#btn-menu").onclick = () => {
    $("#drawer-backdrop").classList.remove("hidden");
    $("#drawer").classList.remove("hidden");
  };
  const closeDrawer = () => {
    $("#drawer-backdrop").classList.add("hidden");
    $("#drawer").classList.add("hidden");
  };
  $("#btn-drawer-close").onclick = closeDrawer;
  $("#drawer-backdrop").onclick = closeDrawer;
  $$(".drawer-nav button").forEach((b) => {
    b.onclick = () => {
      closeDrawer();
      const t = b.dataset.nav;
      if (t === "home") leaveToHome();
      else if (t === "honours") openHonoursModal();
      else if (t === "explorer") openExplorerModal();
      else if (t === "stats") window.location.href = "/stats";
      else {
        leaveToHome();
        setTimeout(() => $(`#sec-${t}`).scrollIntoView({ behavior: "smooth" }), 60);
      }
    };
  });
  $("#btn-modal-close").onclick = () => $("#modal-backdrop").classList.add("hidden");
  $("#modal-backdrop").onclick = (e) => {
    if (e.target === $("#modal-backdrop")) $("#modal-backdrop").classList.add("hidden");
  };
}

async function copyText(text, msg) {
  try {
    await navigator.clipboard.writeText(text);
    showToast(msg);
  } catch {
    showToast(text);
  }
}

function leaveToHome() {
  if (state.mode === "online" && state.roomCode && state.myToken) {
    fetch(`/api/rooms/${state.roomCode}/leave`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ player_token: state.myToken }),
    }).catch(() => {});
  }
  try { sessionStorage.removeItem(ROOM_SESSION_KEY); } catch {}
  const awayEl = $("#opp-away-banner");
  if (awayEl) awayEl.classList.add("hidden");
  stopPolling();
  clearSimTimers();
  clearTimeout(state.tossRevealTimer);
  state.lastCoinFlipKey = null;
  state.draftTossAnimating = false;
  state.lastDraftToastKey = null;
  state.mode = null;
  state.roomCode = null;
  state.myToken = null;
  state.room = null;
  state.local = null;
  state.selectedPlayerId = null;
  state.simMatch = null;
  window.history.replaceState({}, "", "/");
  switchView("home");
}

/* ---------- Online Room & Matchmaking ---------- */
async function createOnlineRoom(mode) {
  const player_name = getMyName();
  try {
    const res = await fetch("/api/rooms/create", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ player_name, mode }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Failed to create room");
    enterOnlineRoom(data);
  } catch (err) {
    showToast(err.message);
  }
}

async function findRandomMatch() {
  const player_name = getMyName();
  const btn = $("#btn-find-random");
  if (btn.disabled) return;
  btn.disabled = true;
  try {
    const res = await fetch("/api/rooms/matchmake", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ player_name, sid: getAnalyticsSid() }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Matchmaking failed");
    enterOnlineRoom(data);
    if (data.matched) {
      showToast("Opponent found! Toss to see who spins first!");
    }
  } catch (err) {
    showToast(err.message);
  } finally {
    btn.disabled = false;
  }
}

async function joinOnlineRoom() {
  const code = ($("#input-join-code").value || "").trim().toUpperCase();
  if (!code) {
    showToast("Enter a 5-letter room code");
    return;
  }
  const player_name = getMyName();
  try {
    const res = await fetch("/api/rooms/join", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ code, player_name }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "Could not join room");
    enterOnlineRoom(data);
  } catch (err) {
    showToast(err.message);
  }
}

function enterOnlineRoom(data) {
  state.mode = "online";
  state.roomCode = data.code;
  state.myNum = data.player_num;
  state.myToken = data.player_token;
  state.selectedPlayerId = null;
  state.simMatch = null;
  state.room = data.room;
  try {
    sessionStorage.setItem(ROOM_SESSION_KEY, JSON.stringify({
      code: data.code,
      player_num: data.player_num,
      player_token: data.player_token,
    }));
  } catch {}
  window.history.replaceState({}, "", `/?room=${data.code}`);
  syncOnlineView();
  startPolling();
}

function updateOpponentAwayBanner(room) {
  const el = $("#opp-away-banner");
  if (!el) return;
  if (state.mode !== "online" || !room || !["draft_toss", "drafting", "toss"].includes(room.status)) {
    el.classList.add("hidden");
    return;
  }
  const oppNum = state.myNum === 1 ? 2 : 1;
  const opp = room[`p${oppNum}`];
  if (!opp || opp.is_bot || (opp.idle_sec || 0) < 20) {
    el.classList.add("hidden");
    return;
  }
  $("#opp-away-text").textContent = `${opp.name} looks offline (${opp.idle_sec}s)`;
  el.classList.remove("hidden");
}

async function takeoverAbandonedOpponent() {
  if (!state.roomCode || !state.myToken) return;
  try {
    await roomAction("takeover-bot");
    $("#opp-away-banner").classList.add("hidden");
    showToast("AI Bot took over — match continues!");
    syncOnlineView();
  } catch (err) {
    showToast(err.message);
  }
}

function startPolling() {
  stopPolling();
  state.pollTimer = setInterval(async () => {
    if (state.mode !== "online" || !state.roomCode) return;
    try {
      const tokQs = state.myToken ? `?token=${encodeURIComponent(state.myToken)}` : "";
      const res = await fetch(`/api/rooms/${state.roomCode}${tokQs}`);
      if (res.status === 404) {
        try { sessionStorage.removeItem(ROOM_SESSION_KEY); } catch {}
        stopPolling();
        return;
      }
      if (!res.ok) return;
      const room = await res.json();
      const prevStatus = state.room?.status;
      const prevTurn = state.room?.turn;
      const prevSquadKey = state.room?.current_squad?.squad_key;
      const prevTossKey = `${state.room?.toss?.call}|${state.room?.toss?.coin}|${state.room?.toss?.winner}|${state.room?.toss?.choice}`;
      const nextTossKey = `${room.toss?.call}|${room.toss?.coin}|${room.toss?.winner}|${room.toss?.choice}`;
      state.room = room;
      updateOpponentAwayBanner(room);
      if (prevTurn !== room.turn || prevSquadKey !== room.current_squad?.squad_key) {
        state.selectedPlayerId = null;
      }
      if (prevStatus !== room.status || room.status === "drafting" || ((room.status === "toss" || room.status === "draft_toss") && prevTossKey !== nextTossKey)) {
        syncOnlineView();
      }
    } catch {
      /* ignore transient poll hiccups */
    }
  }, 1100);
}

function syncOnlineView() {
  const room = state.room;
  if (!room) return;

  if (room.status === "waiting") {
    const isRandom = room.mode === "random";
    $("#lobby-code").textContent = room.code;
    $("#lobby-kicker").textContent = isRandom ? "SEARCHING FOR RANDOM OPPONENT" : "PRIVATE ROOM LOBBY";
    $("#lobby-status").textContent =
      isRandom ? "Waiting for a 2nd real player to join..." : "Waiting for your friend to join...";
    $("#lobby-hint").textContent =
      isRandom
        ? "Match starts automatically the instant another player joins — share the code if you want a friend in faster!"
        : "Share this room code or link with your friend to start your SquadX 1v1 Battle!";
    const botBtn = $("#btn-lobby-bot");
    if (botBtn) botBtn.classList.toggle("hidden", isRandom);
    switchView("lobby");
    return;
  }

  if (room.status === "draft_toss" && room.toss) {
    if (!$("#view-toss").classList.contains("active")) {
      switchView("toss");
      resetCoinVisual();
    }
    renderOnlineToss(room, "draft");
    return;
  }

  if (room.status === "drafting") {
    if (state.draftTossAnimating) return;
    // If bot just auto-resolved the pre-draft toss, play the coin reveal before opening the draft board!
    const dt = room.draft_toss;
    const draftFlipKey = dt?.coin ? `${room.code}|draft|${dt.coin}|${dt.winner}` : null;
    if (draftFlipKey && state.lastCoinFlipKey !== draftFlipKey) {
      state.draftTossAnimating = true;
      state.lastCoinFlipKey = draftFlipKey;
      switchView("toss");
      $("#toss-badge").textContent = "PRE-DRAFT TOSS · WHO SPINS FIRST?";
      animateCoin(dt.coin);
      const wName = room[`p${dt.winner}`]?.name || "OPPONENT";
      $("#toss-call-btns").classList.add("hidden");
      $("#toss-draft-choice-btns").classList.add("hidden");
      $("#toss-choice-btns").classList.add("hidden");
      $("#toss-result-pill").classList.add("hidden");
      $("#toss-title").textContent = "FLIPPING COIN...";
      $("#toss-sub").textContent = `Call was ${(dt.call || "").toUpperCase()}...`;
      clearTimeout(state.tossRevealTimer);
      state.tossRevealTimer = setTimeout(() => {
        $("#toss-result-pill").textContent = room.draft_toss_text || `${wName} won the draft toss!`;
        $("#toss-result-pill").classList.remove("hidden");
        $("#toss-title").textContent = `${wName} WON THE TOSS!`;
        $("#toss-sub").textContent = `Elected to spin ${(dt.choice || "first").toUpperCase()} — starting draft!`;
        setTimeout(() => {
          state.draftTossAnimating = false;
          if (!state.room || state.room.status !== "drafting") return;
          switchView("draft");
          if (state.room.draft_toss_text && state.lastDraftToastKey !== draftFlipKey) {
            state.lastDraftToastKey = draftFlipKey;
            showToast(state.room.draft_toss_text);
          }
          renderDraftFromRoom(state.room);
        }, 1250);
      }, 1450);
      return;
    }

    if (!$("#view-draft").classList.contains("active")) {
      switchView("draft");
      if (room.draft_toss_text && draftFlipKey && state.lastDraftToastKey !== draftFlipKey) {
        state.lastDraftToastKey = draftFlipKey;
        showToast(room.draft_toss_text);
      }
    }
    renderDraftFromRoom(room);
    return;
  }

  if (room.status === "toss" && room.toss) {
    if (!$("#view-toss").classList.contains("active")) {
      switchView("toss");
      resetCoinVisual();
    }
    renderOnlineToss(room, "match");
    return;
  }

  if (room.status === "completed" && room.match_result && !state.simMatch) {
    stopPolling();
    // If bot just auto-resolved the toss, let the coin finish flipping cleanly before starting match!
    const matchFlipKey = room.toss?.coin ? `${room.code}|match|${room.toss.coin}|${room.toss.winner}` : null;
    if (matchFlipKey && state.lastCoinFlipKey !== matchFlipKey) {
      switchView("toss");
      $("#toss-badge").textContent = "CENTER PITCH · MATCH TOSS";
      state.lastCoinFlipKey = matchFlipKey;
      animateCoin(room.toss.coin);
      const wName = room[`p${room.toss.winner}`]?.name || "OPPONENT";
      $("#toss-call-btns").classList.add("hidden");
      $("#toss-draft-choice-btns").classList.add("hidden");
      $("#toss-choice-btns").classList.add("hidden");
      clearTimeout(state.tossRevealTimer);
      state.tossRevealTimer = setTimeout(() => {
        $("#toss-result-pill").textContent = `${room.match_result.toss_text}`;
        $("#toss-result-pill").classList.remove("hidden");
        $("#toss-title").textContent = `${wName} WON THE TOSS!`;
        $("#toss-sub").textContent = `Elected to ${room.toss.choice.toUpperCase()} first — starting match!`;
        setTimeout(() => startMatchPlayback(room.match_result), 1100);
      }, 1450);
      return;
    }
    startMatchPlayback(room.match_result);
  }
}

async function addBotToRoom() {
  if (!state.roomCode || !state.myToken) return;
  try {
    const res = await fetch(`/api/rooms/${state.roomCode}/add-bot`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ player_token: state.myToken }),
    });
    const data = await res.json();
    if (!res.ok) {
      showToast(data.error || "Could not add bot");
      return;
    }
    state.room = data;
    syncOnlineView();
  } catch (err) {
    showToast("Could not add bot");
  }
}

async function roomAction(action, extra = {}) {
  const res = await fetch(`/api/rooms/${state.roomCode}/${action}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ player_token: state.myToken, ...extra }),
  });
  const data = await res.json();
  if (!res.ok) throw new Error(data.error || "Action failed");
  state.room = data;
  return data;
}

/* ---------- Local Pass & Play Mode ---------- */
function startLocal2P() {
  stopPolling();
  clearTimeout(state.tossRevealTimer);
  state.lastCoinFlipKey = null;
  state.draftTossAnimating = false;
  state.lastDraftToastKey = null;
  state.mode = "local";
  state.simMatch = null;
  state.selectedPlayerId = null;
  const p1Name = getMyName();
  state.local = {
    code: "LOCAL 2P",
    mode: "local",
    status: "draft_toss",
    turn: 1,
    first_turn: 1,
    usedSquadKeys: new Set(),
    current_squad: null,
    last_pick: null,
    toss: null,
    draft_toss_text: null,
    p1: { name: p1Name, slots: new Array(11).fill(null), captain_id: null, rerolls_left: 1 },
    p2: { name: p1Name === "PLAYER 2" ? "PLAYER 1" : "PLAYER 2", slots: new Array(11).fill(null), captain_id: null, rerolls_left: 1 },
  };
  startLocalDraftToss();
}

/* ---------- Shared Draft Board Rendering ---------- */
function updateMobileXiTabs() {
  const t = state.mobileXiTab;
  $("#tab-xi-1").classList.toggle("active", t === 1);
  $("#tab-xi-2").classList.toggle("active", t === 2);
  $("#xi-panel-1").classList.toggle("active", t === 1);
  $("#xi-panel-2").classList.toggle("active", t === 2);
}

function renderDraftFromRoom(r) {
  const p1 = r.p1;
  const p2 = r.p2 || { name: "WAITING...", slots: new Array(11).fill(null), captain_id: null, rerolls_left: 1 };
  const p1Fill = p1.slots.filter(Boolean).length;
  const p2Fill = p2.slots.filter(Boolean).length;
  const activeTurn = r.turn;
  const isMyTurn = state.mode === "local" || activeTurn === state.myNum;

  $("#vs-p1-name").textContent = p1.name + (state.mode === "online" && state.myNum === 1 ? " (YOU)" : "");
  $("#vs-p2-name").textContent = p2.name + (state.mode === "online" && state.myNum === 2 ? " (YOU)" : "");
  $("#vs-p1-count").textContent = `${p1Fill}/11`;
  $("#vs-p2-count").textContent = `${p2Fill}/11`;
  $("#vs-room-badge").textContent = state.mode === "local" ? "PASS & PLAY" : `ROOM ${r.code}`;

  // Live Team Strength Tug-of-War Bar
  const avgOvr = (arr) => {
    const filled = arr.filter(Boolean);
    return filled.length ? filled.reduce((s, x) => s + x.ratings.overall, 0) / filled.length : 50;
  };
  const o1 = avgOvr(p1.slots);
  const o2 = avgOvr(p2.slots);
  const pct1 = Math.max(15, Math.min(85, (o1 / (o1 + o2)) * 100));
  const pb = $("#vs-pb-p1");
  if (pb) pb.style.width = `${pct1.toFixed(1)}%`;

  $("#tab-xi-1").textContent = `${p1.name} (${p1Fill})`;
  $("#tab-xi-2").textContent = `${p2.name} (${p2Fill})`;
  $("#xi-title-1").textContent = p1.name;
  $("#xi-title-2").textContent = p2.name;

  $("#xi-panel-1").classList.toggle("is-turn", activeTurn === 1);
  $("#xi-panel-2").classList.toggle("is-turn", activeTurn === 2);

  const turnPill = $("#turn-pill");
  if (state.mode === "local") {
    turnPill.textContent = `${activeTurn === 1 ? p1.name : p2.name}'S TURN`;
    turnPill.classList.remove("waiting");
    state.mobileXiTab = activeTurn;
  } else if (isMyTurn) {
    turnPill.textContent = "YOUR TURN!";
    turnPill.classList.remove("waiting");
  } else {
    turnPill.textContent = `${activeTurn === 1 ? p1.name : p2.name}'S TURN`;
    turnPill.classList.add("waiting");
  }
  updateMobileXiTabs();

  // Last pick banner
  const lp = r.last_pick;
  const lpEl = $("#last-pick-banner");
  if (lp) {
    lpEl.textContent = `${lp.by_name} drafted ${lp.player_name} → Slot #${lp.slot} (${lp.team_code} ${lp.season})`;
    lpEl.classList.remove("hidden");
  } else {
    lpEl.classList.add("hidden");
  }

  renderSingleXi(1, p1);
  renderSingleXi(2, p2);
  if (state.draftViewMode === "field") renderFieldXI(r);

  // Update Sticky Mobile Draft Mini-Bar (your own XI online, active turn XI locally)
  const msbEl = $("#mobile-sticky-bar");
  if (msbEl) {
    const focusNum = state.mode === "online" ? state.myNum : activeTurn;
    const focusData = focusNum === 1 ? p1 : p2;
    const fFilled = focusData.slots.filter(Boolean).length;
    const fOs = focusData.slots.filter((x) => x && x.is_overseas).length;
    const fWk = focusData.slots.some((x) => x && x.is_wicketkeeper);
    const fCap = Boolean(focusData.captain_id && focusData.slots.some((x) => x && x.id === focusData.captain_id));
    $("#msb-team").textContent = state.mode === "online" ? "YOU" : focusData.name;
    $("#msb-slots").textContent = `${fFilled}/11`;
    const osEl = $("#msb-os");
    osEl.textContent = `✈ ${fOs}/4`;
    osEl.classList.toggle("full", fOs >= 4);
    const wkEl = $("#msb-wk");
    wkEl.textContent = fWk ? "WK ✓" : "WK";
    wkEl.classList.toggle("done", fWk);
    wkEl.classList.toggle("warn", !fWk && fFilled >= 8);
    const capEl = $("#msb-cap");
    capEl.textContent = fCap ? "C ✓" : "C";
    capEl.classList.toggle("done", fCap);
    const mtEl = $("#msb-turn");
    mtEl.textContent = isMyTurn ? "TURN" : "WAIT";
    mtEl.classList.toggle("waiting", !isMyTurn);
  }

  // Squad panel (only show interactively if it's my turn, or show preview read-only for opponent!)
  const sq = r.current_squad;
  const activeSideForBanner = r[`p${r.turn}`];
  const emptyNow = activeSideForBanner.slots.filter((x) => !x).length;
  const hasWkNow = activeSideForBanner.slots.some((x) => x && x.is_wicketkeeper);
  if (isMyTurn && !hasWkNow && emptyNow <= 2) {
    lpEl.textContent = `🧤 ${activeSideForBanner.name}: WICKETKEEPER (WK) REQUIRED — only ${emptyNow} slot${emptyNow === 1 ? "" : "s"} left!`;
    lpEl.classList.remove("hidden");
    lpEl.classList.add("wk-alert");
  } else {
    lpEl.classList.remove("wk-alert");
  }
  if (sq) {
    renderSquadPanel(sq, r, isMyTurn);
  } else {
    $("#squad-panel").classList.add("hidden");
  }

  // Main bottom button
  const spinBtn = $("#btn-spin");
  $("#btn-local-autofill").classList.toggle("hidden", state.mode !== "local");

  if (!isMyTurn) {
    spinBtn.disabled = true;
    spinBtn.textContent = `WAITING FOR ${activeTurn === 1 ? p1.name : p2.name}...`;
  } else if (sq) {
    spinBtn.disabled = true;
    spinBtn.textContent = "SELECT A PLAYER FROM THE SQUAD ABOVE";
  } else {
    spinBtn.disabled = false;
    spinBtn.textContent = "SPIN IPL SQUAD";
  }
}

function renderSingleXi(num, pdata) {
  const canEditCap = state.mode === "local" || state.myNum === num;
  const hasWk = pdata.slots.some((p) => p && p.is_wicketkeeper);
  const osCount = pdata.slots.filter((p) => p && p.is_overseas).length;
  $(`#wk-${num}`).classList.toggle("done", hasWk);
  $(`#cap-${num}`).classList.toggle("done", Boolean(pdata.captain_id));
  const osEl = $(`#os-${num}`);
  if (osEl) {
    osEl.textContent = `✈ ${osCount}/4`;
    osEl.classList.toggle("full", osCount >= 4);
    osEl.title = `${osCount} of max 4 overseas (foreign) players`;
  }

  $(`#slots-board-${num}`).innerHTML = pdata.slots
    .map((p, i) => {
      if (!p) {
        return `<div class="slot-row"><div class="slot-left"><span class="slot-num">${i + 1}</span><span class="slot-empty-label">EMPTY</span></div></div>`;
      }
      const isCap = pdata.captain_id === p.id;
      return `
      <div class="slot-row filled">
        <span class="slot-stripe" style="background:${p.squad_team_color || p.team_color}"></span>
        <div class="slot-left">
          <span class="slot-num">${i + 1}</span>
          <div class="slot-player-info">
            <span class="slot-name">${p.name}</span>
            <span class="slot-meta">${p.squad_team_code || p.team_code} ${p.squad_season || p.last_season}${p.is_overseas ? ` · ✈ ${p.country_code || "OS"}` : ""}</span>
          </div>
        </div>
        <div class="slot-right">
          ${p.is_overseas ? `<span class="badge OS" title="Overseas (${p.country || p.country_code})">✈</span>` : ""}
          <span class="badge ${p.role_badge}">${p.role_badge}</span>
          ${p.is_wicketkeeper ? '<span class="badge WK">WK</span>' : ""}
          <button class="cap-btn ${isCap ? "active" : ""}" data-cap-side="${num}" data-cap-id="${p.id}" ${canEditCap ? "" : "disabled"}>C</button>
          <span class="slot-ratings-mini">
            <span class="${ratingTierClass(p.ratings.batting)}">${p.ratings.batting}</span>
            <span class="${ratingTierClass(p.ratings.power)}">${p.ratings.power}</span>
            <span class="${ratingTierClass(p.ratings.bowling)}">${p.ratings.bowling}</span>
          </span>
        </div>
      </div>`;
    })
    .join("");

  $$(`[data-cap-side="${num}"]`).forEach((btn) => {
    btn.onclick = async () => {
      const cid = btn.dataset.capId;
      if (state.mode === "local") {
        state.local[`p${num}`].captain_id = cid;
        renderDraftFromRoom(state.local);
        showToast("Captain updated!");
      } else if (state.myNum === num) {
        try {
          await roomAction("captain", { captain_id: cid });
          renderDraftFromRoom(state.room);
          showToast("Captain updated!");
        } catch (err) {
          showToast(err.message);
        }
      }
    };
  });
}

function getAllDraftedIds(r) {
  const s = new Set();
  for (const side of [r.p1, r.p2]) {
    if (!side) continue;
    for (const p of side.slots) {
      if (p) s.add(p.id);
    }
  }
  return s;
}

function getEmptySlots(sideSlots) {
  const empty = [];
  for (let i = 0; i < 11; i++) if (!sideSlots[i]) empty.push(i + 1);
  return empty;
}

function getIdealSlotSet(player) {
  return new Set(player.positions || []);
}

function renderSquadPanel(sq, r, isMyTurn) {
  const activeSide = r[`p${r.turn}`];
  const draftedIds = getAllDraftedIds(r);

  $("#squad-panel").classList.remove("hidden");
  $("#squad-panel").classList.toggle("champ-aura", Boolean(sq.is_champion));
  $("#sq-color-bar").style.background = sq.team_color;
  $("#sq-team").innerHTML = `${sq.team.toUpperCase()} ${sq.is_champion ? '<span title="IPL Champion">&#127942;</span>' : ""}`;
  $("#sq-sub").textContent = isMyTurn
    ? `${activeSide.name}: pick ANY player into ANY empty slot (1–11) · gold = ideal spot`
    : `${activeSide.name} is picking from this squad...`;
  $("#sq-year").textContent = sq.season;
  $("#sq-year").classList.toggle("champ", sq.is_champion);
  $("#reroll-left").textContent = activeSide.rerolls_left;
  $("#btn-reroll").disabled = !isMyTurn || activeSide.rerolls_left <= 0;

  const selecting = isMyTurn ? state.selectedPlayerId : null;
  const osCountNow = activeSide.slots.filter((x) => x && x.is_overseas).length;
  const osFull = osCountNow >= 4;

  $("#squad-grid").innerHTML = sq.players
    .map((p) => {
      const taken = p.already_drafted || draftedIds.has(p.id);
      const osBlocked = !taken && osFull && Boolean(p.is_overseas);
      const emptySlots = getEmptySlots(activeSide.slots);
      const idealSet = getIdealSlotSet(p);
      const disabled = !isMyTurn || taken || osBlocked || emptySlots.length === 0 || (selecting && selecting !== p.id);
      const isSelecting = selecting === p.id;

      const bottomHtml = isSelecting
        ? `<div class="pc-slot-picker">
            <span class="slot-pick-hint">Pick any batting # (gold = ideal)</span>
            ${emptySlots
              .map((s) => `<button class="slot-pick-btn ${idealSet.has(s) ? "ideal" : "alt"}" data-place="${p.id}" data-slot="${s}" title="${idealSet.has(s) ? "Recommended position" : "Custom position"}">${s}</button>`)
              .join("")}
            <button class="slot-pick-btn cancel" data-cancel="1" title="Cancel">&times;</button>
          </div>`
        : `<div class="pc-stats">
            <div class="pc-stat"><span>BAT</span><strong class="${ratingTierClass(p.ratings.batting)}">${p.ratings.batting}</strong></div>
            <div class="pc-stat"><span>PWR</span><strong class="${ratingTierClass(p.ratings.power)}">${p.ratings.power}</strong></div>
            <div class="pc-stat"><span>BWL</span><strong class="${ratingTierClass(p.ratings.bowling)}">${p.ratings.bowling}</strong></div>
          </div>`;

      const isLegendary = !taken && !osBlocked && p.ratings.overall >= 90;
      return `
      <div class="p-card ${isLegendary ? "legendary" : ""} ${disabled ? "disabled" : ""} ${isSelecting ? "selecting" : ""}" data-pid="${p.id}">
        <div class="pc-top">
          <div>
            <div class="pc-name"><span class="role-ico">${roleIcon(p.role_badge, p.is_wicketkeeper)}</span>${p.name}</div>
            <div class="pc-pos">Ideal ${p.positions_label} &middot; ${p.is_overseas ? `✈ ${p.country_code || "OS"}` : "IND"} &middot; ${p.season_stats.runs}r/${p.season_stats.wickets}w</div>
          </div>
          <div class="pc-badges">
            ${taken ? '<span class="badge TAKEN">TAKEN</span>' : osBlocked ? '<span class="badge MAXOS">MAX 4 OS</span>' : `<span class="badge ${p.role_badge}">${p.role_badge}</span>`}
            ${p.is_overseas && !taken && !osBlocked ? `<span class="badge OS" title="Overseas player">✈</span>` : ""}
            ${p.is_wicketkeeper && !taken && !osBlocked ? '<span class="badge WK">WK</span>' : ""}
            <button class="pc-info-btn" data-info-pid="${p.id}" title="View Career Stats">i</button>
          </div>
        </div>
        ${bottomHtml}
      </div>`;
    })
    .join("");

  $$("[data-info-pid]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      openPlayerProfile(btn.dataset.infoPid);
    };
  });

  if (!isMyTurn) return;

  $$("#squad-grid .p-card").forEach((card) => {
    card.onclick = (e) => {
      if (e.target.closest(".slot-pick-btn")) return;
      const pid = card.dataset.pid;
      if (draftedIds.has(pid)) return;
      state.selectedPlayerId = pid;
      renderSquadPanel(sq, r, isMyTurn);
    };
  });

  $$("[data-cancel]").forEach((btn) => {
    btn.onclick = (e) => {
      e.stopPropagation();
      state.selectedPlayerId = null;
      renderSquadPanel(sq, r, isMyTurn);
    };
  });

  $$("[data-place]").forEach((btn) => {
    btn.onclick = async (e) => {
      e.stopPropagation();
      const pid = btn.dataset.place;
      const slot = Number(btn.dataset.slot);
      await handlePickPlayer(pid, slot, sq);
    };
  });
}

async function handleSpinClick() {
  sfx.tick();
  if (state.mode === "online") {
    try {
      $("#btn-spin").disabled = true;
      await roomAction("spin");
      sfx.tick();
      syncOnlineView();
    } catch (err) {
      showToast(err.message);
      $("#btn-spin").disabled = false;
    }
    return;
  }
  await localSpinSquad();
}

async function handleRerollClick() {
  if (state.mode === "online") {
    try {
      state.selectedPlayerId = null;
      await roomAction("reroll");
      syncOnlineView();
    } catch (err) {
      showToast(err.message);
    }
    return;
  }
  const active = state.local[`p${state.local.turn}`];
  if (active.rerolls_left <= 0) return;
  active.rerolls_left -= 1;
  state.selectedPlayerId = null;
  await localSpinSquad();
}

async function localSpinSquad() {
  const r = state.local;
  const active = r[`p${r.turn}`];
  const emptyCnt = active.slots.filter((x) => !x).length;
  const hasWk = active.slots.some((x) => x && x.is_wicketkeeper);
  const osCnt = active.slots.filter((x) => x && x.is_overseas).length;
  const needWk = !hasWk && emptyCnt <= 3;
  const needIndian = osCnt >= 4;
  const drafted = Array.from(getAllDraftedIds(r));

  const res = await fetch(
    `/api/spin-squad?need_wk=${needWk}&need_indian=${needIndian}&exclude_ids=${drafted.join(",")}&exclude_squads=${Array.from(r.usedSquadKeys).join(",")}`
  );
  const sq = await res.json();
  r.usedSquadKeys.add(sq.squad_key);
  r.current_squad = sq;
  state.selectedPlayerId = null;
  renderDraftFromRoom(r);
}

async function handlePickPlayer(pid, slot, sq) {
  // Mandatory WK check on final slot (both online & local!)
  const activeRoom = state.mode === "online" ? state.room : state.local;
  const activeSide = activeRoom[`p${activeRoom.turn}`];
  const draftedNow = getAllDraftedIds(activeRoom);
  const emptyBefore = activeSide.slots.filter((x) => !x).length;
  const osBefore = activeSide.slots.filter((x) => x && x.is_overseas).length;
  const hasWkBefore = activeSide.slots.some((x) => x && x.is_wicketkeeper);
  const pickedLocal = sq.players.find((p) => p.id === pid);
  if (pickedLocal && pickedLocal.is_overseas && osBefore >= 4) {
    showToast("✈ Max 4 overseas (foreign) players allowed per XI!");
    return;
  }
  const sqHasWk = sq.players.some((p) => p.is_wicketkeeper && !p.already_drafted && !draftedNow.has(p.id) && (!p.is_overseas || osBefore < 4));
  if (emptyBefore === 1 && !hasWkBefore && sqHasWk && pickedLocal && !pickedLocal.is_wicketkeeper) {
    showToast("🧤 You MUST pick a Wicketkeeper (WK) for your final slot!");
    return;
  }

  sfx.bat();
  if (state.mode === "online") {
    try {
      state.selectedPlayerId = null;
      await roomAction("pick", { player_id: pid, slot });
      syncOnlineView();
    } catch (err) {
      showToast(err.message);
    }
    return;
  }

  // Local mode
  const r = state.local;
  const pnum = r.turn;
  const active = r[`p${pnum}`];
  const picked = sq.players.find((p) => p.id === pid);
  if (!picked) return;
  active.slots[slot - 1] = picked;
  if (!active.captain_id && (picked.role !== "Bowler" || active.slots.filter(Boolean).length >= 9)) {
    active.captain_id = picked.id;
  }
  r.last_pick = {
    by: pnum,
    by_name: active.name,
    player_name: picked.name,
    slot,
    team_code: picked.squad_team_code,
    season: picked.squad_season,
  };
  r.current_squad = null;
  state.selectedPlayerId = null;

  const p1Full = r.p1.slots.every(Boolean);
  const p2Full = r.p2.slots.every(Boolean);
  if (p1Full && p2Full) {
    startLocalToss();
    return;
  }
  const other = pnum === 1 ? 2 : 1;
  if (r[`p${other}`].slots.some((x) => !x)) r.turn = other;
  renderDraftFromRoom(r);
}

async function localAutoFillBoth() {
  const r = state.local;
  const used = getAllDraftedIds(r);
  const needTotal = r.p1.slots.filter((x) => !x).length + r.p2.slots.filter((x) => !x).length;
  if (!needTotal) return;

  const res = await fetch(`/api/random?count=${needTotal + 16}&min_matches=12&exclude=${Array.from(used).join(",")}`);
  const data = await res.json();
  const pool = data.players || [];

  const fillSideWithLimits = async (side) => {
    const empties = side.slots.map((x, i) => (x ? -1 : i)).filter((i) => i >= 0);
    if (!empties.length) return;
    let osNow = side.slots.filter((x) => x && x.is_overseas).length;
    let hasWk = side.slots.some((x) => x && x.is_wicketkeeper);
    const chosen = [];

    if (!hasWk) {
      const wi = pool.findIndex((p) => p.is_wicketkeeper && !used.has(p.id) && (!p.is_overseas || osNow < 4));
      let wk = wi >= 0 ? pool.splice(wi, 1)[0] : null;
      if (!wk) {
        const wr = await fetch(`/api/random?count=1&is_wicketkeeper=true&is_overseas=false&min_matches=10&exclude=${Array.from(used).join(",")}`);
        const wd = await wr.json();
        wk = wd.players?.[0] || null;
      }
      if (wk) {
        used.add(wk.id);
        if (wk.is_overseas) osNow += 1;
        hasWk = true;
        chosen.push(wk);
      }
    }

    // Fill remaining obeying max 4 overseas players!
    for (let i = 0; i < pool.length && chosen.length < empties.length; i++) {
      const cand = pool[i];
      if (used.has(cand.id)) continue;
      if (cand.is_overseas && osNow >= 4) continue;
      used.add(cand.id);
      if (cand.is_overseas) osNow += 1;
      chosen.push(cand);
    }

    // If pool ran short of Indian players, fetch Indian backups directly
    if (chosen.length < empties.length) {
      const ir = await fetch(`/api/random?count=${empties.length - chosen.length}&is_overseas=false&min_matches=10&exclude=${Array.from(used).join(",")}`);
      const idata = await ir.json();
      for (const cand of (idata.players || [])) {
        if (chosen.length >= empties.length) break;
        used.add(cand.id);
        chosen.push(cand);
      }
    }

    chosen.sort((a, b) => (Math.max(b.ratings.batting, b.ratings.power) - b.ratings.bowling * 0.4) - (Math.max(a.ratings.batting, a.ratings.power) - a.ratings.bowling * 0.4));
    empties.forEach((slotIdx, idx) => {
      if (!chosen[idx]) return;
      side.slots[slotIdx] = { ...chosen[idx], squad_team_code: chosen[idx].team_code, squad_team_color: chosen[idx].team_color, squad_season: chosen[idx].last_season };
    });
    if (!side.captain_id && side.slots[0]) side.captain_id = side.slots[0].id;
  };
  await fillSideWithLimits(r.p1);
  await fillSideWithLimits(r.p2);
  startLocalToss();
}

/* ---------- Interactive 3D Coin Toss (Draft Order & Match Bat/Bowl) ---------- */
function resetCoinVisual() {
  clearTimeout(state.tossRevealTimer);
  state.lastCoinFlipKey = null;
  const coin = $("#toss-coin");
  coin.classList.remove("flip-heads", "flip-tails");
  void coin.offsetWidth;
  $("#toss-result-pill").classList.add("hidden");
  $("#toss-choice-btns").classList.add("hidden");
  $("#toss-draft-choice-btns").classList.add("hidden");
  $("#toss-call-btns").classList.add("hidden");
  $("#btn-call-heads").disabled = false;
  $("#btn-call-tails").disabled = false;
  $("#btn-choose-first").disabled = false;
  $("#btn-choose-second").disabled = false;
  $("#btn-choose-bat").disabled = false;
  $("#btn-choose-bowl").disabled = false;
}

function animateCoin(side) {
  sfx.coin();
  const coin = $("#toss-coin");
  coin.classList.remove("flip-heads", "flip-tails");
  void coin.offsetWidth;
  coin.classList.add(side === "heads" ? "flip-heads" : "flip-tails");
}

function renderVenuePitch(venue) {
  const card = $("#toss-venue-card");
  if (!card) return;
  if (!venue) {
    card.classList.add("hidden");
    return;
  }
  $("#vp-name").textContent = `🏟️ ${venue.name}`;
  const tagEl = $("#vp-tag");
  tagEl.textContent = venue.tag;
  tagEl.className = `vp-tag ${venue.tag_kind || "balanced"}`;
  $("#vp-note").textContent = venue.note;
  card.classList.remove("hidden");
}

function startLocalDraftToss() {
  state.local.status = "draft_toss";
  state.local.venue = null;
  state.local.toss = { phase: "draft", caller: 1, call: null, coin: null, winner: null, choice: null };
  resetCoinVisual();
  renderVenuePitch(null);
  $("#toss-badge").textContent = "PRE-DRAFT TOSS · WHO SPINS FIRST?";
  $("#toss-title").textContent = `${state.local.p1.name}, CALL THE COIN!`;
  $("#toss-sub").textContent = "Heads or Tails to decide who spins and picks the 1st player!";
  $("#toss-call-btns").classList.remove("hidden");
  switchView("toss");
}

async function startLocalToss() {
  state.local.status = "toss";
  state.local.toss = { phase: "match", caller: 1, call: null, coin: null, winner: null, choice: null };
  resetCoinVisual();
  let venue = null;
  try {
    const vr = await fetch("/api/venues");
    if (vr.ok) {
      const vd = await vr.json();
      if (vd.venues && vd.venues.length) {
        venue = vd.venues[Math.floor(Math.random() * vd.venues.length)];
      }
    }
  } catch { /* fallback seamlessly */ }
  state.local.venue = venue;
  renderVenuePitch(venue);
  $("#toss-badge").textContent = "CENTER PITCH · MATCH TOSS";
  $("#toss-title").textContent = `${state.local.p1.name}, CALL THE COIN!`;
  $("#toss-sub").textContent = "Both XIs are locked. Check the pitch report and call Heads or Tails!";
  $("#toss-call-btns").classList.remove("hidden");
  switchView("toss");
}

function renderOnlineToss(room, fallbackPhase = "match") {
  const t = room.toss;
  const phase = t.phase || fallbackPhase;
  const isDraftToss = phase === "draft";
  const callerName = room[`p${t.caller}`]?.name || "PLAYER 1";
  const myTurnToCall = state.myNum === t.caller && !t.winner;
  const myTurnToChoose = state.myNum === t.winner && !t.choice;

  $("#toss-badge").textContent = isDraftToss
    ? "PRE-DRAFT TOSS · WHO SPINS FIRST?"
    : "CENTER PITCH · MATCH TOSS";
  renderVenuePitch(isDraftToss ? null : (t.venue || room.venue || null));

  if (!t.winner) {
    $("#toss-title").textContent = myTurnToCall ? "CALL THE COIN!" : `${callerName} IS CALLING...`;
    $("#toss-sub").textContent = myTurnToCall
      ? (isDraftToss
          ? "Heads or Tails decides who spins and picks the 1st player!"
          : "Heads or Tails decides who chooses to Bat or Bowl first!")
      : `Waiting for ${callerName} to call Heads or Tails...`;
    $("#toss-call-btns").classList.toggle("hidden", !myTurnToCall);
    $("#toss-draft-choice-btns").classList.add("hidden");
    $("#toss-choice-btns").classList.add("hidden");
    $("#toss-result-pill").classList.add("hidden");
    return;
  }

  const wName = room[`p${t.winner}`]?.name || "WINNER";
  const flipKey = `${room.code}|${phase}|${t.coin}|${t.winner}`;
  const revealResult = () => {
    $("#toss-result-pill").textContent = `IT'S ${t.coin.toUpperCase()}! ${wName} WON THE TOSS`;
    $("#toss-result-pill").classList.remove("hidden");
    $("#toss-title").textContent = myTurnToChoose ? "YOU WON THE TOSS!" : `${wName} WON THE TOSS`;
    $("#toss-sub").textContent = myTurnToChoose
      ? (isDraftToss
          ? "Choose whether to Spin & Pick First or let your opponent go first!"
          : "Choose whether to Bat First or Bowl First!")
      : (isDraftToss
          ? `Waiting for ${wName} to choose Spin First or Spin Second...`
          : `Waiting for ${wName} to choose Bat or Bowl...`);
    $("#toss-draft-choice-btns").classList.toggle("hidden", !(myTurnToChoose && isDraftToss));
    $("#toss-choice-btns").classList.toggle("hidden", !(myTurnToChoose && !isDraftToss));
    $("#btn-choose-first").disabled = false;
    $("#btn-choose-second").disabled = false;
    $("#btn-choose-bat").disabled = false;
    $("#btn-choose-bowl").disabled = false;
  };

  $("#toss-call-btns").classList.add("hidden");
  if (state.lastCoinFlipKey !== flipKey) {
    state.lastCoinFlipKey = flipKey;
    animateCoin(t.coin);
    $("#toss-title").textContent = "FLIPPING COIN...";
    $("#toss-sub").textContent = `${callerName} called ${t.call?.toUpperCase() || ""}...`;
    $("#toss-draft-choice-btns").classList.add("hidden");
    $("#toss-choice-btns").classList.add("hidden");
    $("#toss-result-pill").classList.add("hidden");
    clearTimeout(state.tossRevealTimer);
    state.tossRevealTimer = setTimeout(revealResult, 1450);
  } else {
    revealResult();
  }
}

async function handleTossCall(callVal) {
  if (state.mode === "local") {
    const t = state.local.toss;
    if (t.winner) return;
    const isDraftToss = t.phase === "draft";
    const coin = Math.random() < 0.5 ? "heads" : "tails";
    const winner = coin === callVal ? 1 : 2;
    t.call = callVal;
    t.coin = coin;
    t.winner = winner;
    $("#toss-call-btns").classList.add("hidden");
    animateCoin(coin);
    $("#toss-title").textContent = "FLIPPING COIN...";
    $("#toss-sub").textContent = `Call was ${callVal.toUpperCase()}...`;
    clearTimeout(state.tossRevealTimer);
    state.tossRevealTimer = setTimeout(() => {
      const wName = state.local[`p${winner}`].name;
      $("#toss-result-pill").textContent = `IT'S ${coin.toUpperCase()}! ${wName} WON THE TOSS`;
      $("#toss-result-pill").classList.remove("hidden");
      if (isDraftToss) {
        $("#toss-title").textContent = `${wName}, SPIN FIRST OR SECOND?`;
        $("#toss-sub").textContent = `Call was ${callVal.toUpperCase()} — decide who spins & picks the 1st player!`;
        $("#toss-draft-choice-btns").classList.remove("hidden");
      } else {
        $("#toss-title").textContent = `${wName}, BAT OR BOWL?`;
        $("#toss-sub").textContent = `Call was ${callVal.toUpperCase()} — pick your strategy for the 20-over battle!`;
        $("#toss-choice-btns").classList.remove("hidden");
      }
    }, 1450);
    return;
  }

  try {
    $("#btn-call-heads").disabled = true;
    $("#btn-call-tails").disabled = true;
    await roomAction("toss-call", { call: callVal });
    syncOnlineView();
  } catch (err) {
    $("#btn-call-heads").disabled = false;
    $("#btn-call-tails").disabled = false;
    showToast(err.message);
  }
}

async function handleTossChoose(choice) {
  if (state.mode === "local") {
    const t = state.local.toss;
    const wName = state.local[`p${t.winner}`].name;
    const other = t.winner === 1 ? 2 : 1;
    if (t.phase === "draft") {
      const firstTurn = choice === "first" ? t.winner : other;
      const firstName = state.local[`p${firstTurn}`].name;
      state.local.first_turn = firstTurn;
      state.local.turn = firstTurn;
      state.local.status = "drafting";
      state.local.draft_toss_text = `${wName} won the draft toss (${t.coin.toUpperCase()}) and elected to spin ${choice} (${firstName} drafts #1)`;
      state.local.toss = null;
      switchView("draft");
      showToast(state.local.draft_toss_text);
      renderDraftFromRoom(state.local);
      return;
    }
    const batFirst = choice === "bat" ? t.winner : other;
    const tossText = `${wName} won the toss (${t.coin.toUpperCase()}) and elected to ${choice} first`;
    await runLocalH2H(batFirst, tossText);
    return;
  }

  try {
    $("#btn-choose-first").disabled = true;
    $("#btn-choose-second").disabled = true;
    $("#btn-choose-bat").disabled = true;
    $("#btn-choose-bowl").disabled = true;
    await roomAction("toss-choose", { choice });
    syncOnlineView();
  } catch (err) {
    $("#btn-choose-first").disabled = false;
    $("#btn-choose-second").disabled = false;
    $("#btn-choose-bat").disabled = false;
    $("#btn-choose-bowl").disabled = false;
    showToast(err.message);
  }
}

async function runLocalH2H(batFirst = null, tossText = null) {
  const r = state.local;
  try {
    const res = await fetch("/api/simulate-h2h", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        p1_name: r.p1.name,
        p1_xi: r.p1.slots,
        p1_captain_id: r.p1.captain_id,
        p2_name: r.p2.name,
        p2_xi: r.p2.slots,
        p2_captain_id: r.p2.captain_id,
        overs: 20,
        bat_first: batFirst,
        toss_text: tossText,
        venue_id: r.venue ? r.venue.id : null,
      }),
    });
    const match = await res.json();
    if (!res.ok) throw new Error(match.error || "Simulation failed");
    startMatchPlayback(match);
  } catch (err) {
    showToast(err.message);
  }
}

/* ---------- Live 2-Innings Ball-by-Ball Playback ---------- */
function clearSimTimers() {
  clearInterval(state.simTimer);
  clearTimeout(state.simBreakTimer);
  clearInterval(state.simCountdownTimer);
  state.simTimer = null;
  state.simBreakTimer = null;
  state.simCountdownTimer = null;
}

function startMatchPlayback(match) {
  clearSimTimers();
  state.simMatch = match;
  state.simInningNum = 1;
  const vEl = $("#sim-venue-line");
  if (vEl) {
    if (match.venue) {
      vEl.textContent = `🏟️ ${match.venue.name} · ${match.venue.tag}`;
      vEl.classList.remove("hidden");
    } else {
      vEl.classList.add("hidden");
    }
  }
  switchView("sim");
  playInning(match.innings1, 1);
}

function startInningsBreakCountdown(inn1, inn2, opts = {}) {
  clearSimTimers();
  let secsLeft = 2;
  const breakEl = $("#innings-break-banner");
  const titleEl = $("#ib-title");
  const subEl = $("#ib-sub");
  const timerEl = $("#ib-timer");
  const commEl = $("#sim-commentary");
  const nextInnNum = opts.nextInnNum || 2;
  const pillText = opts.pillText || `INNINGS BREAK · TARGET ${inn2.target}`;
  const titlePrefix = opts.titlePrefix || "INNINGS BREAK · 2ND INNINGS IN";
  const subText = opts.subText || `${inn2.batting_team} need ${inn2.target} runs in 20.0 overs`;
  const commText = opts.commText || `${inn1.batting_team} finish at ${inn1.score}/${inn1.wickets} (${inn1.overs} ov). ${inn2.batting_team} need ${inn2.target} runs!`;

  const pillEl = $("#sim-inning-pill");
  pillEl.textContent = pillText;
  pillEl.classList.toggle("super-over", Boolean(opts.isSuperOver));
  if (commEl) commEl.textContent = commText;
  if (breakEl && titleEl && subEl && timerEl) {
    titleEl.textContent = `${titlePrefix} ${secsLeft}S`;
    subEl.textContent = subText;
    timerEl.textContent = String(secsLeft);
    breakEl.classList.remove("hidden");
  }

  state.simCountdownTimer = setInterval(() => {
    secsLeft -= 1;
    if (secsLeft > 0) {
      if (titleEl) titleEl.textContent = `${titlePrefix} ${secsLeft}S`;
      if (timerEl) timerEl.textContent = String(secsLeft);
    } else {
      clearInterval(state.simCountdownTimer);
      state.simCountdownTimer = null;
    }
  }, 1000);

  state.simBreakTimer = setTimeout(() => {
    clearSimTimers();
    if (breakEl) breakEl.classList.add("hidden");
    if (state.simMatch && $("#view-sim").classList.contains("active")) {
      playInning(inn2, nextInnNum);
    }
  }, 2000);
}

function playInning(inn, innNum) {
  clearSimTimers();
  state.simInningNum = innNum;
  const isSO = innNum === 3 || innNum === 4;
  const maxBalls = isSO ? 6 : 120;
  const breakEl = $("#innings-break-banner");
  if (breakEl) breakEl.classList.add("hidden");

  const pillEl = $("#sim-inning-pill");
  pillEl.classList.toggle("super-over", isSO);
  pillEl.textContent =
    innNum === 1 ? "1ST INNINGS · LIVE"
      : innNum === 2 ? `2ND INNINGS · TARGET ${inn.target}`
      : innNum === 3 ? "⚡ SUPER OVER · 1ST INNINGS"
      : `⚡ SUPER OVER · TARGET ${inn.target}`;
  $("#sim-team-label").textContent = `${inn.batting_team} BATTING`;
  $("#sim-target-label").textContent = (innNum === 1 || innNum === 3) ? (isSO ? "1 OVER · 2 WKT MAX" : "SETTING TOTAL") : `NEED ${inn.target}`;
  $("#sim-score").textContent = "0/0";
  $("#sim-overs").textContent = "0.0 OV";
  $("#sim-rr").textContent = "RR 0.00";
  $("#sim-bowler").textContent = inn.over_summary[0] ? `Over 1: ${inn.over_summary[0].bowler}` : "—";
  $("#sim-feed").innerHTML = "";
  $("#sim-progress-fill").style.width = "0%";
  const stripEl = $("#over-balls-strip");
  if (stripEl) stripEl.innerHTML = "";
  renderManhattanSvg("#sim-manhattan", []);

  const overs = inn.over_summary || [];
  let ovIdx = 0;
  let ballIdx = 0;
  let runScore = 0;
  let runWkts = 0;
  let legalBalls = 0;
  let evIdx = 0;
  const shown = new Set();

  const evToBallNum = (ovStr) => {
    const parts = String(ovStr || "0.0").split(".");
    return (parseInt(parts[0], 10) || 0) * 6 + (parseInt(parts[1], 10) || 0);
  };

  const finishCurrentInnings = () => {
    clearInterval(state.simTimer);
    state.simTimer = null;
    const so = state.simMatch?.super_over;
    if (innNum === 1 && state.simMatch?.innings2) {
      startInningsBreakCountdown(inn, state.simMatch.innings2, { nextInnNum: 2 });
    } else if (innNum === 2 && so?.innings1) {
      startInningsBreakCountdown(inn, so.innings1, {
        nextInnNum: 3,
        isSuperOver: true,
        pillText: "⚡ MATCH TIED · SUPER OVER!",
        titlePrefix: "SUPER OVER STARTS IN",
        subText: `Scores level at ${inn.score}! ${so.innings1.batting_team} bat first (1 over · 2 wkts)`,
        commText: `WHAT A FINISH! Scores tied at ${inn.score} — heading straight into a 1-over SUPER OVER!`,
      });
    } else if (innNum === 3 && so?.innings2) {
      startInningsBreakCountdown(inn, so.innings2, {
        nextInnNum: 4,
        isSuperOver: true,
        pillText: `⚡ SUPER OVER · TARGET ${so.innings2.target}`,
        titlePrefix: "SUPER OVER CHASE IN",
        subText: `${so.innings2.batting_team} need ${so.innings2.target} runs in 6 balls!`,
        commText: `${so.innings1.batting_team} post ${so.innings1.score}/${so.innings1.wickets}! ${so.innings2.batting_team} need ${so.innings2.target} in 1 over!`,
      });
    } else if (state.simMatch) {
      const commEl = $("#sim-commentary");
      if (commEl) commEl.textContent = isSO ? "SUPER OVER complete! Loading final scorecard..." : "Match complete! Loading final scorecard...";
      state.simBreakTimer = setTimeout(() => {
        if (state.simMatch && $("#view-sim").classList.contains("active")) {
          showResult(state.simMatch);
        }
      }, 1100);
    }
  };

  if (!overs.length) {
    finishCurrentInnings();
    return;
  }

  const stepBall = () => {
    if (ovIdx >= overs.length) {
      finishCurrentInnings();
      return;
    }

    const ov = overs[ovIdx];
    const events = ov.events && ov.events.length ? ov.events : ["0"];
    const evt = events[ballIdx];
    const isLastBallOfOver = ballIdx === events.length - 1;
    const isLastBallOfInnings = ovIdx === overs.length - 1 && isLastBallOfOver;

    legalBalls += 1;
    if (evt === "W") {
      runWkts += 1;
    } else {
      runScore += parseInt(evt, 10) || 0;
    }
    if (isLastBallOfOver) {
      runScore = ov.score_after;
      runWkts = ov.wickets_after;
    }

    const ovStr = isLastBallOfInnings ? inn.overs : `${Math.floor(legalBalls / 6)}.${legalBalls % 6}`;
    const rr = legalBalls ? (runScore / (legalBalls / 6)).toFixed(2) : "0.00";
    const pct = inn.target ? (runScore / inn.target) * 100 : (legalBalls / maxBalls) * 100;

    $("#sim-score").textContent = `${runScore}/${runWkts}`;
    $("#sim-overs").textContent = `${ovStr} OV`;
    $("#sim-rr").textContent = `RR ${rr}`;
    $("#sim-bowler").textContent = `Over ${ov.over}: ${ov.bowler}`;
    $("#sim-progress-fill").style.width = `${Math.min(100, pct)}%`;

    const dot = $("#sim-ball-dot");
    dot.textContent = evt === "0" ? "•" : evt;
    dot.className = `sim-ball-dot ${evt === "W" ? "wkt" : evt === "6" ? "six" : evt === "4" ? "four" : ""}`;

    if (stripEl) {
      stripEl.innerHTML = events
        .slice(0, ballIdx + 1)
        .map((ev, idx) => `<span class="ball-chip ${ev === "W" ? "wkt" : ev === "6" ? "six" : ev === "4" ? "four" : ""} ${idx === ballIdx ? "latest" : ""}">${ev === "0" ? "•" : ev}</span>`)
        .join("");
    }

    // Live Ball-by-Ball Broadcast Commentary & Impact Flash
    const commEl = $("#sim-commentary");
    if (evt === "W") {
      sfx.wicket();
      flashImpact("WICKET!", "wicket");
      if (commEl) commEl.textContent = `Timber! ${ov.bowler} strikes on ${ovStr}!`;
    } else if (evt === "6") {
      sfx.six();
      flashImpact("SIX!", "six");
      if (commEl) commEl.textContent = `Huge SIX off ${ov.bowler}! Into the stands on ${ovStr}!`;
    } else if (evt === "4") {
      sfx.four();
      flashImpact("FOUR!", "four");
      if (commEl) commEl.textContent = `FOUR! Pierced the gap off ${ov.bowler} (${ovStr}).`;
    } else if (commEl) {
      if (isLastBallOfOver) {
        commEl.textContent = `End of Over ${ov.over}: ${ov.runs} run${ov.runs === 1 ? "" : "s"}, ${ov.wickets} wkt (${ov.bowler}).`;
      } else {
        commEl.textContent = evt === "0"
          ? `Dot ball from ${ov.bowler} (${ovStr}).`
          : `${evt} run${evt === "1" ? "" : "s"} taken off ${ov.bowler} (${ovStr}).`;
      }
    }

    // Update Manhattan chart live on each completed over (or partial live over)
    if (isLastBallOfOver) {
      renderManhattanSvg("#sim-manhattan", overs.slice(0, ovIdx + 1));
    }

    // Show milestone / wicket feed cards right on the exact ball!
    while (evIdx < inn.events.length) {
      const ev = inn.events[evIdx];
      if (evToBallNum(ev.over) <= legalBalls || isLastBallOfInnings) {
        if (!shown.has(evIdx)) {
          shown.add(evIdx);
          const card = document.createElement("div");
          card.className = `event-card ${ev.type}`;
          card.innerHTML = `<div class="ev-left"><span class="ev-badge">${ev.badge}</span><div><div class="ev-title">${ev.title}</div><div class="ev-sub">${ev.subtitle}</div></div></div><div class="ev-right"><div class="ev-score">${ev.score}</div><div class="ev-over">${ev.over} OV</div></div>`;
          $("#sim-feed").prepend(card);
        }
        evIdx += 1;
      } else break;
    }

    if (isLastBallOfOver) {
      ovIdx += 1;
      ballIdx = 0;
    } else {
      ballIdx += 1;
    }

    if (ovIdx >= overs.length) {
      finishCurrentInnings();
    }
  };

  stepBall();
  const schedule = () => {
    clearInterval(state.simTimer);
    if (ovIdx >= overs.length) return;
    const delay = isSO
      ? (state.simSpeed === 6 ? 120 : state.simSpeed === 3 ? 220 : 420)
      : (state.simSpeed === 6 ? 25 : state.simSpeed === 3 ? 65 : 180);
    state.simTimer = setInterval(stepBall, delay);
  };
  schedule();
  $("#btn-sim-speed").onclick = () => {
    state.simSpeed = state.simSpeed === 1 ? 3 : state.simSpeed === 3 ? 6 : 1;
    $("#btn-sim-speed").textContent = `SPEED: ${state.simSpeed}×`;
    schedule();
  };
}

function finishSimImmediately() {
  clearSimTimers();
  const breakEl = $("#innings-break-banner");
  if (breakEl) breakEl.classList.add("hidden");
  if (state.simMatch) showResult(state.simMatch);
}

/* ---------- Final Result & Scorecards ---------- */
function showResult(m) {
  $("#res-toss").textContent = m.venue ? `${m.venue.name} (${m.venue.tag}) · ${m.toss_text}` : m.toss_text;
  $("#res-winner").textContent = m.winner_slot === 0 ? "MATCH TIED!" : `${m.winner_name} WINS!`;
  $("#res-ticker").textContent = m.result_text;

  const p1Inn = m.bat_first === 1 ? m.innings1 : m.innings2;
  const p2Inn = m.bat_first === 2 ? m.innings1 : m.innings2;

  $("#rds-1-name").textContent = m.p1_name;
  $("#rds-1-score").textContent = `${p1Inn.score}/${p1Inn.wickets}`;
  $("#rds-1-ov").textContent = `${p1Inn.overs} ov · RR ${p1Inn.run_rate}`;
  $("#rds-1").classList.toggle("winner", m.winner_slot === 1);

  $("#rds-2-name").textContent = m.p2_name;
  $("#rds-2-score").textContent = `${p2Inn.score}/${p2Inn.wickets}`;
  $("#rds-2-ov").textContent = `${p2Inn.overs} ov · RR ${p2Inn.run_rate}`;
  $("#rds-2").classList.toggle("winner", m.winner_slot === 2);

  const soBadge = $("#res-so-badge");
  if (soBadge) {
    if (m.super_over) {
      const s1 = m.super_over.innings1;
      const s2 = m.super_over.innings2;
      soBadge.textContent = `⚡ SUPER OVER: ${s1.batting_team} ${s1.score}/${s1.wickets} (${s1.overs}) vs ${s2.batting_team} ${s2.score}/${s2.wickets} (${s2.overs})`;
      soBadge.classList.remove("hidden");
    } else {
      soBadge.classList.add("hidden");
    }
  }

  const potm = m.potm;
  $("#res-potm").innerHTML = potm
    ? `<div class="potm-kicker">PLAYER OF THE MATCH</div><div class="potm-name">&#127942; ${potm.name}</div><div class="potm-line">${potm.team} &middot; ${potm.line}</div>`
    : "";

  const r1 = m.p1_ratings;
  const r2 = m.p2_ratings;
  const bal1 = r1.balance_score ?? r1.overall;
  const bal2 = r2.balance_score ?? r2.overall;
  $("#res-comp").innerHTML = [
    ["BALANCE", bal1, bal2],
    ["BATTING", r1.batting, r2.batting],
    ["POWER", r1.power, r2.power],
    ["BOWLING", r1.bowling, r2.bowling],
    ["OVERALL", r1.overall, r2.overall],
  ]
    .map(([lbl, a, b]) => {
      const pct = Math.max(15, Math.min(85, (a / (a + b)) * 100));
      return `<div class="comp-row ${lbl === "BALANCE" ? "bal-highlight" : ""}"><span class="cn">${a}</span><div class="comp-mid"><span class="cl">${lbl}</span><div class="comp-bar"><div class="comp-bar-fill" style="width:${pct.toFixed(1)}%"></div></div></div><span class="cn">${b}</span></div>`;
    })
    .join("") +
    `<div class="balance-tags">
      <span class="bt-pill ${r1.has_wk ? "ok" : "warn"}">${m.p1_name}: ${r1.has_wk ? "WK ✓" : "NO WK ✕"} &middot; ✈ ${r1.overseas_count ?? 0}/4 &middot; ${r1.genuine_bowlers ?? 5} BWL</span>
      <span class="bt-pill ${r2.has_wk ? "ok" : "warn"}">${m.p2_name}: ${r2.has_wk ? "WK ✓" : "NO WK ✕"} &middot; ✈ ${r2.overseas_count ?? 0}/4 &middot; ${r2.genuine_bowlers ?? 5} BWL</span>
    </div>`;

  $("#tab-inn-1").textContent = `1ST: ${m.innings1.batting_team}`;
  $("#tab-inn-2").textContent = `2ND: ${m.innings2.batting_team}`;
  state.resultInnTab = 1;
  renderScorecards();
  switchView("result");
  launchConfetti();
}

function launchConfetti() {
  const colors = ["#E9B949", "#F8D888", "#34D399", "#EFE9D6", "#E04652"];
  for (let i = 0; i < 36; i++) {
    const p = document.createElement("div");
    p.className = "confetti-piece";
    p.style.left = `${Math.random() * 100}vw`;
    p.style.background = colors[i % colors.length];
    p.style.animationDuration = `${2.2 + Math.random() * 1.8}s`;
    p.style.animationDelay = `${Math.random() * 0.45}s`;
    document.body.appendChild(p);
    setTimeout(() => p.remove(), 4600);
  }
}

function renderScorecards() {
  const m = state.simMatch;
  if (!m) return;
  const inn = state.resultInnTab === 1 ? m.innings1 : m.innings2;
  $("#tab-inn-1").classList.toggle("active", state.resultInnTab === 1);
  $("#tab-inn-2").classList.toggle("active", state.resultInnTab === 2);
  $("#sc-bat-head").textContent = `${inn.batting_team} BATTING (${inn.score}/${inn.wickets} in ${inn.overs} ov)`;
  $("#sc-bwl-head").textContent = `${inn.bowling_team} BOWLING (TOP 5)`;
  $("#res-mh-title").textContent = `${inn.batting_team.toUpperCase()} — RUNS PER OVER`;
  renderManhattanSvg("#res-manhattan", inn.over_summary);

  $("#res-bat-card").innerHTML = inn.batting_card
    .map(
      (b, idx) => `
      <div class="sc-row">
        <span class="sc-stripe" style="background:${b.team_color}"></span>
        <span class="sc-num">${idx + 1}</span>
        <span class="sc-name">${b.name}<small>${b.batted ? (b.out ? b.dismissal : "not out") : "DNB"}</small></span>
        <span class="sc-yr">${b.year}</span>
        <span class="r sc-runs ${b.runs >= 50 ? "fifty" : ""}">${b.batted ? `${b.runs}${b.out ? "" : "*"}` : "-"}</span>
        <span class="r">${b.batted ? b.balls : "-"}</span>
      </div>`
    )
    .join("");
  $("#res-fow").textContent = inn.fow.length ? `FOW: ${inn.fow.join(" · ")}` : "NO WICKETS LOST";

  $("#res-bwl-card").innerHTML = inn.bowling_card
    .map(
      (w) => `
      <div class="sc-row bwl">
        <span class="sc-name">${w.name}</span>
        <span class="r">${w.overs}</span>
        <span class="r">${w.runs}</span>
        <span class="r sc-runs ${w.wickets >= 3 ? "fifty" : ""}">${w.wickets}</span>
        <span class="r">${w.economy.toFixed(1)}</span>
      </div>`
    )
    .join("");
}

async function handleRematch() {
  clearSimTimers();
  if (state.mode === "online") {
    try {
      clearTimeout(state.tossRevealTimer);
      state.lastCoinFlipKey = null;
      state.draftTossAnimating = false;
      state.lastDraftToastKey = null;
      state.simMatch = null;
      await roomAction("rematch");
      startPolling();
      syncOnlineView();
    } catch (err) {
      showToast(err.message);
    }
    return;
  }
  startLocal2P();
}

function shareResult() {
  const m = state.simMatch;
  if (!m) return;
  const lines = [
    `SQUADX · 1v1 IPL DRAFT`,
    `${m.p1_name} vs ${m.p2_name}`,
    `1st Inn: ${m.innings1.batting_team} ${m.innings1.score}/${m.innings1.wickets} (${m.innings1.overs})`,
    `2nd Inn: ${m.innings2.batting_team} ${m.innings2.score}/${m.innings2.wickets} (${m.innings2.overs})`,
  ];
  if (m.super_over) {
    const s1 = m.super_over.innings1;
    const s2 = m.super_over.innings2;
    lines.push(`Super Over: ${s1.batting_team} ${s1.score}/${s1.wickets} (${s1.overs}) vs ${s2.batting_team} ${s2.score}/${s2.wickets} (${s2.overs})`);
  }
  lines.push(`Result: ${m.result_text}`);
  lines.push(`POTM: ${m.potm?.name} (${m.potm?.line})`);
  const text = lines.join("\n");
  copyText(text, "Match result copied!");
}

/* ---------- Honours Board & Explorer Modals ---------- */
function openModal(title, html) {
  $("#modal-title").textContent = title;
  $("#modal-body").innerHTML = html;
  $("#modal-backdrop").classList.remove("hidden");
}

async function openHonoursModal() {
  openModal("HONOURS BOARD · IPL 2008–2026", `<div class="tab-row" id="lb-tabs">
    <button class="tab-btn active" data-stat="overall">OVERALL</button>
    <button class="tab-btn" data-stat="batting">BATTING</button>
    <button class="tab-btn" data-stat="power">POWER</button>
    <button class="tab-btn" data-stat="bowling">BOWLING</button>
  </div><div id="lb-content">Loading...</div>`);

  const loadTab = async (stat) => {
    const res = await fetch(`/api/leaderboard?stat=${stat}&limit=20&min_matches=10`);
    const data = await res.json();
    $("#lb-content").innerHTML = `<table class="lb-table">
      <thead><tr><th>#</th><th>PLAYER</th><th>TEAM</th><th>BAT</th><th>PWR</th><th>BWL</th><th style="text-align:right">OVR</th></tr></thead>
      <tbody>${data.players.map((p, i) => `<tr><td>${i + 1}</td><td><strong>${p.name}</strong></td><td>${p.team_code}</td><td class="num ${ratingTierClass(p.ratings.batting)}">${p.ratings.batting}</td><td class="num ${ratingTierClass(p.ratings.power)}">${p.ratings.power}</td><td class="num ${ratingTierClass(p.ratings.bowling)}">${p.ratings.bowling}</td><td class="num gold-num">${p.ratings.overall}</td></tr>`).join("")}</tbody>
    </table>`;
  };
  $$("#lb-tabs .tab-btn").forEach((b) => {
    b.onclick = () => {
      $$("#lb-tabs .tab-btn").forEach((x) => x.classList.remove("active"));
      b.classList.add("active");
      loadTab(b.dataset.stat);
    };
  });
  loadTab("overall");
}

async function openExplorerModal() {
  openModal("ALL 809 IPL PLAYERS (2008–2026)", `<input type="search" class="search-input" id="exp-search" placeholder="Search player or team (e.g. Kohli, Bumrah, Russell, CSK)..." /><div id="exp-results">Loading...</div>`);
  const load = async (q = "") => {
    const res = await fetch(`/api/players?search=${encodeURIComponent(q)}&limit=40&sort=overall&order=desc`);
    const data = await res.json();
    $("#exp-results").innerHTML = `<p style="font-size:12px;color:var(--soft);margin-bottom:8px">Showing ${data.count} of ${data.total} players</p><table class="lb-table">
      <thead><tr><th>PLAYER</th><th>SPAN</th><th>ROLE</th><th style="text-align:right">BAT</th><th style="text-align:right">PWR</th><th style="text-align:right">BWL</th></tr></thead>
      <tbody>${data.players.map((p) => `<tr><td><strong>${p.name}</strong><div style="font-size:10.5px;color:var(--soft)">${p.last_team}</div></td><td>${p.first_season}-${String(p.last_season).slice(-2)}</td><td><span class="badge ${p.role_badge}">${p.role_badge}</span>${p.is_wicketkeeper ? ' <span class="badge WK">WK</span>' : ""}</td><td class="num ${ratingTierClass(p.ratings.batting)}">${p.ratings.batting}</td><td class="num ${ratingTierClass(p.ratings.power)}">${p.ratings.power}</td><td class="num ${ratingTierClass(p.ratings.bowling)}">${p.ratings.bowling}</td></tr>`).join("")}</tbody>
    </table>`;
  };
  let t;
  $("#exp-search").oninput = (e) => { clearTimeout(t); t = setTimeout(() => load(e.target.value.trim()), 180); };
  load();
}

/* ---------- Lightweight Anonymous Real-Time Presence Heartbeat ---------- */
const SID_KEY = "squadx_sid_v1";
let _analyticsSid = null;
let _analyticsView = "home";
let _analyticsTimer = null;

function getAnalyticsSid() {
  if (_analyticsSid) return _analyticsSid;
  try {
    let sid = sessionStorage.getItem(SID_KEY);
    if (!sid) {
      sid = (window.crypto && crypto.randomUUID)
        ? crypto.randomUUID().replace(/-/g, "").slice(0, 20)
        : `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 10)}`;
      sessionStorage.setItem(SID_KEY, sid);
    }
    _analyticsSid = sid;
  } catch {
    _analyticsSid = `s${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
  }
  return _analyticsSid;
}

function sendAnalyticsPing(viewName = null, isFirst = false) {
  if (viewName) _analyticsView = viewName;
  if (document.hidden && !isFirst) return;
  const device = window.innerWidth <= 780 ? "mobile" : "desktop";
  fetch("/api/ping", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      sid: getAnalyticsSid(),
      view: _analyticsView,
      device,
      first: Boolean(isFirst),
    }),
  })
    .then((r) => (r.ok ? r.json() : null))
    .then((d) => {
      if (!d) return;
      const el = $("#topbar-online");
      if (el && typeof d.online_now === "number") {
        el.textContent = `${d.online_now} LIVE`;
      }
    })
    .catch(() => {});
}

function startAnalyticsHeartbeat() {
  sendAnalyticsPing("home", true);
  clearInterval(_analyticsTimer);
  _analyticsTimer = setInterval(() => sendAnalyticsPing(null, false), 20000);
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) sendAnalyticsPing(null, false);
  });
}

init();

/* ---------- Interactive Cricket Field XI, Manhattan Chart & Player Card ---------- */
function renderFieldXI(r) {
  const sideNum = state.fieldSide;
  const pdata = r[`p${sideNum}`] || r.p1;
  $("#field-title").textContent = `${pdata.name} — FIELDING XI (${pdata.slots.filter(Boolean).length}/11)`;
  $$("[data-fside]").forEach((b) => b.classList.toggle("active", Number(b.dataset.fside) === sideNum));

  // Put WK first if drafted, otherwise keep slot order around the oval
  const ordered = [...pdata.slots];
  const wkIdx = ordered.findIndex((p) => p && p.is_wicketkeeper);
  if (wkIdx > 0) {
    const tmp = ordered[0];
    ordered[0] = ordered[wkIdx];
    ordered[wkIdx] = tmp;
  }

  $("#oval-players").innerHTML = FIELD_COORDS.map(([x, y], i) => {
    const p = ordered[i];
    if (!p) {
      return `<div class="oval-player" style="left:${x}%;top:${y}%"><div class="op-dot empty">${i + 1}</div><span class="op-tag">Empty</span></div>`;
    }
    const lastWord = p.name.split(" ").pop();
    const borderCol = p.squad_team_color || p.team_color || "#E9B949";
    return `<button class="oval-player" data-field-pid="${p.id}" style="left:${x}%;top:${y}%" title="Click to view ${p.name} career stats">
      <div class="op-dot" style="border-color:${borderCol}">${roleIcon(p.role_badge, p.is_wicketkeeper)}</div>
      <span class="op-tag">${lastWord} ${p.ratings.overall}</span>
    </button>`;
  }).join("");

  $$("[data-field-pid]").forEach((btn) => {
    btn.onclick = () => openPlayerProfile(btn.dataset.fieldPid);
  });
}

function flashImpact(text, cls) {
  const el = $("#impact-banner");
  if (!el) return;
  el.textContent = text;
  el.className = `impact-banner ${cls}`;
  clearTimeout(flashImpact._t);
  flashImpact._t = setTimeout(() => el.classList.add("hidden"), 560);
}

function renderManhattanSvg(selector, overs) {
  const svg = $(selector);
  if (!svg || !overs.length) return;
  const w = 400;
  const h = 88;
  const maxR = Math.max(16, ...overs.map((o) => o.runs));
  const slotW = w / 20;
  const barW = slotW - 4;
  let content = `<line x1="0" y1="${h - 14}" x2="${w}" y2="${h - 14}" stroke="rgba(233,185,73,0.28)" stroke-width="1"/>`;
  overs.forEach((ov, i) => {
    const x = i * slotW + 2;
    const barH = Math.max(3, (ov.runs / maxR) * (h - 32));
    const y = h - 14 - barH;
    const fill = ov.runs >= 16 ? "#F8D888" : ov.runs >= 10 ? "#E9B949" : "#34D399";
    content += `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${barW.toFixed(1)}" height="${barH.toFixed(1)}" rx="2" fill="${fill}"><title>Over ${ov.over}: ${ov.runs} runs, ${ov.wickets} wkt (${ov.bowler})</title></rect>`;
    if (ov.wickets > 0) {
      for (let k = 0; k < ov.wickets; k++) {
        content += `<circle cx="${(x + barW / 2).toFixed(1)}" cy="${Math.max(5, y - 6 - k * 8).toFixed(1)}" r="3.2" fill="#E04652" stroke="#050A07" stroke-width="1"/>`;
      }
    }
    if ((i + 1) % 5 === 0 || i === 0) {
      content += `<text x="${(x + barW / 2).toFixed(1)}" y="${h - 3}" text-anchor="middle" fill="#8FAE96" font-size="8" font-family="Inter,sans-serif">${ov.over}</text>`;
    }
  });
  svg.innerHTML = content;
}

async function openPlayerProfile(pid) {
  openModal("PLAYER STATS (2008–2026)", `<p style="color:var(--soft);text-align:center;padding:20px 0">Loading career stats...</p>`);
  try {
    const res = await fetch(`/api/players/${pid}`);
    if (!res.ok) throw new Error("Player not found");
    const p = await res.json();
    const b = p.batting_stats;
    const w = p.bowling_stats;
    const seasons = (p.season_breakdown || []).slice(-6).reverse();
    openModal(
      `${roleIcon(p.role_badge, p.is_wicketkeeper)} ${p.name} · ${p.is_overseas ? `✈ ${p.country_code}` : "IND"} · ${p.team_code}`,
      `<p style="color:var(--soft);font-size:12.5px;margin-bottom:8px">${p.country || "India"} ${p.is_overseas ? "(Overseas)" : "(Indian)"} &middot; ${p.role} &middot; ${p.matches} IPL matches (${p.first_season}&ndash;${p.last_season}) &middot; ${p.player_of_match} POTM</p>
       <div class="prof-grid">
         <div class="prof-stat"><span>BATTING</span><strong class="${ratingTierClass(p.ratings.batting)}">${p.ratings.batting}</strong></div>
         <div class="prof-stat"><span>POWER</span><strong class="${ratingTierClass(p.ratings.power)}">${p.ratings.power}</strong></div>
         <div class="prof-stat"><span>BOWLING</span><strong class="${ratingTierClass(p.ratings.bowling)}">${p.ratings.bowling}</strong></div>
       </div>
       <div class="prof-mini-stats">
         <div class="pm-box"><span>RUNS</span><strong>${b.runs}</strong></div>
         <div class="pm-box"><span>AVG</span><strong>${b.average}</strong></div>
         <div class="pm-box"><span>SR</span><strong>${b.strike_rate}</strong></div>
         <div class="pm-box"><span>6s / 4s</span><strong>${b.sixes} / ${b.fours}</strong></div>
         <div class="pm-box"><span>DEATH SR</span><strong>${b.death_sr}</strong></div>
         <div class="pm-box"><span>WKTS</span><strong>${w.wickets}</strong></div>
         <div class="pm-box"><span>ECON</span><strong>${w.economy}</strong></div>
         <div class="pm-box"><span>BEST</span><strong>${w.best_bowling}</strong></div>
       </div>
       <div class="sc-subhead">RECENT IPL SEASONS</div>
       <table class="lb-table">
         <thead><tr><th>YR</th><th>TEAM</th><th style="text-align:right">R</th><th style="text-align:right">SR</th><th style="text-align:right">W</th><th style="text-align:right">EC</th></tr></thead>
         <tbody>${seasons.map((s) => `<tr><td>${s.season}</td><td>${s.teams.split(",")[0]}</td><td class="num">${s.runs}</td><td class="num">${s.strike_rate}</td><td class="num">${s.wickets}</td><td class="num">${s.economy}</td></tr>`).join("")}</tbody>
       </table>`
    );
  } catch (err) {
    openModal("PLAYER STATS", `<p style="color:var(--red)">Could not load player details.</p>`);
  }
}
