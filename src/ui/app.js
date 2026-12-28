/* J.A.R.V.I.S. — Mark VII.2 Realistic Volumetric HUD Controller */
(() => {
  "use strict";

  const STATE_META = {
    standby:     { badge: "STANDBY",     label: "ONLINE",     sub: "AWAITING DIRECTIVE",      phase: "IDLE" },
    calibrating: { badge: "CALIBRATING", label: "AUDIO",      sub: "CALIBRATING MICROPHONE",  phase: "MIC CAL" },
    listening:   { badge: "LISTENING",   label: "LISTENING",  sub: "VOICE CHANNEL OPEN",      phase: "CAPTURE" },
    transcribing:{ badge: "DECODING",    label: "DECODING",   sub: "PROCESSING SPEECH",       phase: "STT" },
    thinking:    { badge: "PROCESSING",  label: "ANALYZING",  sub: "NEURAL COMPUTATION",      phase: "EXECUTE" },
    responding:  { badge: "RESPONDING",  label: "TRANSMIT",   sub: "STREAMING OUTPUT",        phase: "STREAM" },
    speaking:    { badge: "SPEAKING",    label: "VOCALIZING", sub: "VOICE SYNTHESIS ACTIVE",  phase: "VOCAL" },
    confirm:     { badge: "AUTH REQ",    label: "HOLD",       sub: "DESTRUCTIVE GUARDRAIL",   phase: "GUARD" },
    error:       { badge: "ALERT",       label: "ALERT",      sub: "FAULT DETECTED",          phase: "FAULT" },
  };

  let currentState = "standby";
  let turnCount = 0;
  let activeAssistantEl = null;
  let activeThinkingEl = null;
  let activeTextEl = null;
  let pendingConfirmId = null;
  let busy = false;
  let cpuHistory = new Array(40).fill(0);
  let netHistory = new Array(40).fill(0);

  // DOM refs
  const body = document.body;
  const statusBadge = document.getElementById("statusBadge");
  const coreStateLabel = document.getElementById("coreStateLabel");
  const coreStateSub = document.getElementById("coreStateSub");
  const activityPhase = document.getElementById("activityPhase");
  const activityDetail = document.getElementById("activityDetail");
  const clockReadout = document.getElementById("clockReadout");
  const dateReadout = document.getElementById("dateReadout");
  const turnCounter = document.getElementById("turnCounter");
  const chatFeed = document.getElementById("chatFeed");
  const welcomeCard = document.getElementById("welcomeCard");
  const statusToast = document.getElementById("statusToast");
  const commandInput = document.getElementById("commandInput");
  const sendBtn = document.getElementById("sendBtn");
  const stopBtn = document.getElementById("stopBtn");
  const micBtn = document.getElementById("micBtn");
  const autoToggleBtn = document.getElementById("autoToggleBtn");
  const autoToggleLabel = document.getElementById("autoToggleLabel");
  const providerToggleBtn = document.getElementById("providerToggleBtn");
  const providerToggleLabel = document.getElementById("providerToggleLabel");
  const secModeCorner = document.getElementById("secModeCorner");
  const voiceToggleBtn = document.getElementById("voiceToggleBtn");
  const voiceToggleLabel = document.getElementById("voiceToggleLabel");
  const clearBtn = document.getElementById("clearBtn");
  const minBtn = document.getElementById("minBtn");
  const closeBtn = document.getElementById("closeBtn");
  const modelLabel = document.getElementById("modelLabel");

  // Auth modal
  const authOverlay = document.getElementById("authOverlay");
  const authTitle = document.getElementById("authTitle");
  const authSubtitle = document.getElementById("authSubtitle");
  const authDetail = document.getElementById("authDetail");
  const authAllowBtn = document.getElementById("authAllowBtn");
  const authDenyBtn = document.getElementById("authDenyBtn");

  // Telemetry gauges
  const cpuArc = document.getElementById("cpuArc");
  const ramArc = document.getElementById("ramArc");
  const diskArc = document.getElementById("diskArc");
  const batArc = document.getElementById("batArc");
  const cpuVal = document.getElementById("cpuVal");
  const ramVal = document.getElementById("ramVal");
  const diskVal = document.getElementById("diskVal");
  const batVal = document.getElementById("batVal");
  const batLabel = document.getElementById("batLabel");
  const batTimeCorner = document.getElementById("batTimeCorner");
  const ramDetail = document.getElementById("ramDetail");
  const diskDetail = document.getElementById("diskDetail");
  const targetWindowVal = document.getElementById("targetWindowVal");
  const netDownVal = document.getElementById("netDownVal");
  const netUpVal = document.getElementById("netUpVal");
  const uptimeVal = document.getElementById("uptimeVal");
  const cpuCoresLabel = document.getElementById("cpuCoresLabel");

  // ------------------------------------------------------------------
  // Compass ticks in outer SVG dial
  // ------------------------------------------------------------------
  function buildCompassTicks() {
    const group = document.getElementById("compassTicks");
    if (!group) return;
    const ns = "http://www.w3.org/2000/svg";
    const cx = 250, cy = 250;
    for (let i = 0; i < 72; i++) {
      const angle = (i * 5) * Math.PI / 180;
      const major = i % 9 === 0;
      const mid = i % 3 === 0;
      const r1 = major ? 216 : mid ? 221 : 224;
      const r2 = 230;
      const line = document.createElementNS(ns, "line");
      line.setAttribute("x1", (cx + r1 * Math.cos(angle)).toFixed(1));
      line.setAttribute("y1", (cy + r1 * Math.sin(angle)).toFixed(1));
      line.setAttribute("x2", (cx + r2 * Math.cos(angle)).toFixed(1));
      line.setAttribute("y2", (cy + r2 * Math.sin(angle)).toFixed(1));
      line.setAttribute("class", major ? "compass-tick major" : "compass-tick");
      group.appendChild(line);
    }
  }
  buildCompassTicks();

  // ------------------------------------------------------------------
  // Live clock
  // ------------------------------------------------------------------
  function updateClock() {
    const now = new Date();
    clockReadout.textContent = now.toTimeString().slice(0, 8);
    const y = now.getFullYear();
    const m = String(now.getMonth() + 1).padStart(2, "0");
    const d = String(now.getDate()).padStart(2, "0");
    dateReadout.textContent = `${y}.${m}.${d}`;
  }
  updateClock();
  setInterval(updateClock, 1000);

  // ------------------------------------------------------------------
  // Subtle 3D holographic mouse parallax on the reactor
  // ------------------------------------------------------------------
  const reactorWrapper = document.getElementById("reactorWrapper");
  let targetTiltX = 0, targetTiltY = 0, curTiltX = 0, curTiltY = 0;
  window.addEventListener("mousemove", (e) => {
    const nx = (e.clientX / Math.max(1, window.innerWidth)) * 2 - 1;
    const ny = (e.clientY / Math.max(1, window.innerHeight)) * 2 - 1;
    targetTiltY = nx * 8;
    targetTiltX = -ny * 7;
  });

  // ------------------------------------------------------------------
  // High-DPI Volumetric 3D J.A.R.V.I.S. Neural Core
  // ------------------------------------------------------------------
  const coreCanvas = document.getElementById("jarvisCoreCanvas");
  const cctx = coreCanvas.getContext("2d");
  let canvasSize = 460;

  function resizeCoreCanvas() {
    const rect = reactorWrapper.getBoundingClientRect();
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    const size = Math.max(300, Math.round(Math.min(rect.width || 440, rect.height || 440)));
    canvasSize = size;
    coreCanvas.width = size * dpr;
    coreCanvas.height = size * dpr;
    cctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  }
  resizeCoreCanvas();
  window.addEventListener("resize", resizeCoreCanvas);
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(resizeCoreCanvas).observe(reactorWrapper);
  }

  // Fibonacci neural lattice nodes
  const NODE_COUNT = 92;
  const nodes = [];
  const goldenAngle = Math.PI * (3 - Math.sqrt(5));
  for (let i = 0; i < NODE_COUNT; i++) {
    const y = 1 - (i / (NODE_COUNT - 1)) * 2;
    const radius = Math.sqrt(Math.max(0, 1 - y * y));
    const theta = goldenAngle * i;
    nodes.push({
      x: Math.cos(theta) * radius,
      y,
      z: Math.sin(theta) * radius,
      phase: Math.random() * Math.PI * 2,
    });
  }

  const edges = [];
  for (let i = 0; i < NODE_COUNT; i++) {
    for (let j = i + 1; j < NODE_COUNT; j++) {
      const dx = nodes[i].x - nodes[j].x;
      const dy = nodes[i].y - nodes[j].y;
      const dz = nodes[i].z - nodes[j].z;
      if (Math.sqrt(dx * dx + dy * dy + dz * dz) < 0.54) edges.push([i, j]);
    }
  }

  // Orbiting micro-particles for volumetric realism
  const particles = Array.from({ length: 34 }, (_, i) => ({
    angle: (i / 34) * Math.PI * 2,
    dist: 0.28 + Math.random() * 0.16,
    speed: (Math.random() * 0.008 + 0.003) * (i % 2 === 0 ? 1 : -1),
    size: 0.9 + Math.random() * 1.6,
    tilt: (Math.random() - 0.5) * 0.7,
    phase: Math.random() * Math.PI * 2,
  }));

  let rotY = 0;
  let rotX = 0.28;
  let animTime = 0;

  function stateColors() {
    switch (currentState) {
      case "thinking":
      case "responding":
      case "speaking":
        return { main: "255, 191, 71", sec: "56, 226, 255", hot: "255, 240, 190", speed: 2.0, wave: 1.08 };
      case "listening":
      case "calibrating":
        return { main: "61, 255, 181", sec: "56, 226, 255", hot: "215, 255, 238", speed: 1.45, wave: 1.32 };
      case "confirm":
        return { main: "255, 148, 41", sec: "255, 92, 98", hot: "255, 220, 175", speed: 1.25, wave: 0.75 };
      case "error":
        return { main: "255, 92, 98", sec: "255, 191, 71", hot: "255, 200, 200", speed: 0.95, wave: 0.55 };
      default:
        return { main: "56, 226, 255", sec: "255, 191, 71", hot: "210, 248, 255", speed: 0.62, wave: 0.34 };
    }
  }

  function drawTiltedGyroRing(cx, cy, rx, ry, tiltAngle, colorStr, alpha, dashOffset, phase) {
    cctx.save();
    cctx.translate(cx, cy);
    cctx.rotate(tiltAngle);
    cctx.beginPath();
    cctx.ellipse(0, 0, rx, ry, 0, 0, Math.PI * 2);
    cctx.strokeStyle = `rgba(${colorStr}, ${alpha})`;
    cctx.lineWidth = 1.2;
    cctx.setLineDash([28, 12, 8, 12]);
    cctx.lineDashOffset = dashOffset;
    cctx.stroke();

    // Orbiting bright plasma node along the gyro ellipse
    const ex = Math.cos(phase) * rx;
    const ey = Math.sin(phase) * ry;
    cctx.setLineDash([]);
    cctx.fillStyle = `rgba(${colorStr}, 0.95)`;
    cctx.beginPath();
    cctx.arc(ex, ey, 2.5, 0, Math.PI * 2);
    cctx.fill();
    cctx.restore();
  }

  function renderCore() {
    // Ease parallax tilt
    curTiltX += (targetTiltX - curTiltX) * 0.06;
    curTiltY += (targetTiltY - curTiltY) * 0.06;
    reactorWrapper.style.transform = `rotateX(${curTiltX.toFixed(2)}deg) rotateY(${curTiltY.toFixed(2)}deg)`;

    const s = canvasSize;
    const cx = s * 0.5;
    const cy = s * 0.5;
    cctx.clearRect(0, 0, s, s);

    const cfg = stateColors();
    animTime += 0.025;
    rotY += 0.0085 * cfg.speed;
    rotX = 0.28 + Math.sin(animTime * 0.42) * 0.16;

    const breathe = 1 + Math.sin(animTime * (cfg.speed * 1.45 + 0.8)) * (0.03 + 0.022 * cfg.wave);
    const sphereR = s * 0.195 * breathe;

    // 1) Additive volumetric nebula glow behind the sphere
    cctx.save();
    cctx.globalCompositeOperation = "lighter";
    const glow = cctx.createRadialGradient(cx, cy, s * 0.01, cx, cy, s * 0.31 * breathe);
    glow.addColorStop(0, `rgba(${cfg.hot}, 0.26)`);
    glow.addColorStop(0.28, `rgba(${cfg.main}, 0.22)`);
    glow.addColorStop(0.62, `rgba(${cfg.sec}, 0.08)`);
    glow.addColorStop(1, "rgba(0,0,0,0)");
    cctx.fillStyle = glow;
    cctx.beginPath();
    cctx.arc(cx, cy, s * 0.31 * breathe, 0, Math.PI * 2);
    cctx.fill();

    // 2) Inner swirling golden/cyan solar plasma ribbons (movie J.A.R.V.I.S. core)
    for (let r = 0; r < 3; r++) {
      cctx.beginPath();
      const baseAngle = animTime * (0.9 + r * 0.35) * (r % 2 === 0 ? 1 : -1);
      for (let t = 0; t <= 48; t++) {
        const theta = (t / 48) * Math.PI * 2;
        const wobble = Math.sin(theta * (3 + r) + animTime * 2.5 + r) * (0.016 * s * cfg.wave);
        const rad = s * (0.082 + r * 0.022) * breathe + wobble;
        const px = cx + Math.cos(theta + baseAngle) * rad;
        const py = cy + Math.sin(theta + baseAngle) * rad * (0.72 + r * 0.12);
        if (t === 0) cctx.moveTo(px, py);
        else cctx.lineTo(px, py);
      }
      cctx.closePath();
      cctx.strokeStyle = `rgba(${r === 1 ? cfg.main : cfg.sec}, ${0.22 + 0.14 * cfg.wave})`;
      cctx.lineWidth = r === 0 ? 1.8 : 1.1;
      cctx.stroke();
    }

    // 3) Dual tilted 3D gyroscope rings
    drawTiltedGyroRing(cx, cy, s * 0.275, s * 0.095, 0.42 + Math.sin(animTime * 0.3) * 0.12, cfg.main, 0.48, -animTime * 18, animTime * 1.4);
    drawTiltedGyroRing(cx, cy, s * 0.265, s * 0.105, -0.58 + Math.cos(animTime * 0.28) * 0.12, cfg.sec, 0.42, animTime * 22, -animTime * 1.15);

    // 4) 64-bar tapered reactive radial audio waveform
    const bars = 64;
    const baseR = s * 0.252;
    for (let i = 0; i < bars; i++) {
      const a = (i / bars) * Math.PI * 2 + animTime * 0.1;
      const n =
        Math.abs(Math.sin(animTime * (2.8 * cfg.speed) + i * 0.42)) * 0.6 +
        Math.abs(Math.cos(animTime * 3.4 - i * 0.7)) * 0.4;
      const len = (2.5 + n * 18 * cfg.wave) * (s / 440);
      const x1 = cx + Math.cos(a) * baseR;
      const y1 = cy + Math.sin(a) * baseR;
      const x2 = cx + Math.cos(a) * (baseR + len);
      const y2 = cy + Math.sin(a) * (baseR + len);
      cctx.beginPath();
      cctx.moveTo(x1, y1);
      cctx.lineTo(x2, y2);
      cctx.strokeStyle = `rgba(${i % 2 === 0 ? cfg.main : cfg.sec}, ${0.26 + n * 0.55})`;
      cctx.lineWidth = i % 4 === 0 ? 2.1 : 1.3;
      cctx.stroke();
    }

    // 5) 3D Fibonacci neural geodesic sphere
    const cosY = Math.cos(rotY), sinY = Math.sin(rotY);
    const cosX = Math.cos(rotX), sinX = Math.sin(rotX);
    const projected = new Array(NODE_COUNT);

    for (let i = 0; i < NODE_COUNT; i++) {
      const n = nodes[i];
      const wobble = 1 + Math.sin(animTime * 2.2 + n.phase) * 0.032 * cfg.wave;
      const x1 = n.x * cosY - n.z * sinY;
      const z1 = n.x * sinY + n.z * cosY;
      const y2 = n.y * cosX - z1 * sinX;
      const z2 = n.y * sinX + z1 * cosX;
      const scale = 2.7 / (2.7 - z2 * 0.74);
      projected[i] = {
        x: cx + x1 * sphereR * wobble * scale,
        y: cy + y2 * sphereR * wobble * scale,
        z: z2,
      };
    }

    cctx.lineWidth = 0.8;
    for (let k = 0; k < edges.length; k++) {
      const [i, j] = edges[k];
      const p1 = projected[i];
      const p2 = projected[j];
      const depth = (p1.z + p2.z) * 0.5;
      const alpha = Math.max(0.05, Math.min(0.46, 0.22 + depth * 0.24));
      cctx.strokeStyle = `rgba(${k % 5 === 0 ? cfg.sec : cfg.main}, ${alpha.toFixed(3)})`;
      cctx.beginPath();
      cctx.moveTo(p1.x, p1.y);
      cctx.lineTo(p2.x, p2.y);
      cctx.stroke();
    }

    for (let i = 0; i < NODE_COUNT; i++) {
      const p = projected[i];
      const alpha = Math.max(0.22, Math.min(1, 0.52 + p.z * 0.48));
      const r = Math.max(0.9, 1.9 + p.z * 1.25);
      cctx.fillStyle = `rgba(${i % 6 === 0 ? cfg.hot : i % 3 === 0 ? cfg.sec : cfg.main}, ${alpha.toFixed(3)})`;
      cctx.beginPath();
      cctx.arc(p.x, p.y, r, 0, Math.PI * 2);
      cctx.fill();
    }

    // 6) Orbiting ambient micro-particles
    for (const pt of particles) {
      pt.angle += pt.speed * cfg.speed;
      const pr = s * pt.dist * (1 + Math.sin(animTime + pt.phase) * 0.04);
      const px = cx + Math.cos(pt.angle) * pr;
      const py = cy + Math.sin(pt.angle) * pr * (0.85 + pt.tilt * 0.25);
      const a = 0.28 + 0.42 * (0.5 + 0.5 * Math.sin(animTime * 2 + pt.phase));
      cctx.fillStyle = `rgba(${pt.size > 1.7 ? cfg.sec : cfg.hot}, ${a.toFixed(2)})`;
      cctx.beginPath();
      cctx.arc(px, py, pt.size, 0, Math.PI * 2);
      cctx.fill();
    }
    cctx.restore();

    requestAnimationFrame(renderCore);
  }
  requestAnimationFrame(renderCore);

  // ------------------------------------------------------------------
  // Dual Sparkline (CPU cyan + NET RX gold)
  // ------------------------------------------------------------------
  const sparkCanvas = document.getElementById("cpuSparkCanvas");
  const sctx = sparkCanvas.getContext("2d");

  function drawSparkline() {
    const w = sparkCanvas.width;
    const h = sparkCanvas.height;
    sctx.clearRect(0, 0, w, h);

    sctx.strokeStyle = "rgba(56, 226, 255, 0.1)";
    sctx.lineWidth = 1;
    sctx.beginPath();
    sctx.moveTo(0, h * 0.5);
    sctx.lineTo(w, h * 0.5);
    sctx.stroke();

    const step = w / (cpuHistory.length - 1);

    // NET RX gold overlay (auto-scaled)
    const maxNet = Math.max(50, ...netHistory);
    sctx.beginPath();
    netHistory.forEach((v, i) => {
      const x = i * step;
      const y = h - 4 - (Math.min(maxNet, Math.max(0, v)) / maxNet) * (h - 14);
      if (i === 0) sctx.moveTo(x, y);
      else sctx.lineTo(x, y);
    });
    sctx.strokeStyle = "rgba(255, 191, 71, 0.72)";
    sctx.lineWidth = 1.1;
    sctx.stroke();

    // CPU cyan main line + fill
    sctx.beginPath();
    cpuHistory.forEach((val, i) => {
      const x = i * step;
      const y = h - 4 - (Math.min(100, Math.max(0, val)) / 100) * (h - 10);
      if (i === 0) sctx.moveTo(x, y);
      else sctx.lineTo(x, y);
    });
    sctx.strokeStyle = "#38e2ff";
    sctx.lineWidth = 1.6;
    sctx.stroke();

    sctx.lineTo(w, h);
    sctx.lineTo(0, h);
    sctx.closePath();
    const grad = sctx.createLinearGradient(0, 0, 0, h);
    grad.addColorStop(0, "rgba(56, 226, 255, 0.24)");
    grad.addColorStop(1, "rgba(56, 226, 255, 0)");
    sctx.fillStyle = grad;
    sctx.fill();
  }
  drawSparkline();

  function setGauge(arcEl, pct) {
    const c = 219.9;
    const clamped = Math.max(0, Math.min(100, pct || 0));
    arcEl.style.strokeDashoffset = (c - (c * clamped) / 100).toFixed(1);
  }

  function formatRate(kbps) {
    if (kbps >= 1024) return `${(kbps / 1024).toFixed(2)} MB/s`;
    return `${kbps.toFixed(1)} KB/s`;
  }

  // ------------------------------------------------------------------
  // Chat feed helpers
  // ------------------------------------------------------------------
  function scrollFeed() {
    chatFeed.scrollTop = chatFeed.scrollHeight;
  }

  function hideWelcome() {
    if (welcomeCard) welcomeCard.style.display = "none";
  }

  function ensureAssistantCard() {
    hideWelcome();
    if (!activeAssistantEl) {
      activeAssistantEl = document.createElement("div");
      activeAssistantEl.className = "msg assistant";
      const role = document.createElement("div");
      role.className = "msg-role";
      role.textContent = "J.A.R.V.I.S.";
      activeAssistantEl.appendChild(role);
      activeThinkingEl = null;
      activeTextEl = document.createElement("div");
      activeAssistantEl.appendChild(activeTextEl);
      chatFeed.appendChild(activeAssistantEl);
    }
    return activeAssistantEl;
  }

  function setBusy(isBusy) {
    busy = isBusy;
    sendBtn.disabled = isBusy;
    sendBtn.classList.toggle("hidden", isBusy);
    stopBtn.classList.toggle("hidden", !isBusy);
    micBtn.disabled = isBusy;
  }

  function applyProviderBadge(provider, modelText) {
    const isLocal = provider === "ollama";
    providerToggleBtn.classList.toggle("local", isLocal);
    providerToggleBtn.classList.toggle("cloud", !isLocal);
    providerToggleLabel.textContent = isLocal ? "OLLAMA" : "GEMINI";
    if (modelText) modelLabel.textContent = String(modelText).toUpperCase();
  }

  function applyAutoBadge(enabled) {
    autoToggleBtn.classList.toggle("active", enabled);
    autoToggleLabel.textContent = enabled ? "AUTO: ON" : "SAFE: Y/N";
    secModeCorner.textContent = enabled ? "AUTO · DIRECT" : "SAFE · CONFIRM";
    secModeCorner.style.color = enabled ? "#3dffb5" : "#ffbf47";
  }

  // ------------------------------------------------------------------
  // Public API invoked safely from Python
  // ------------------------------------------------------------------
  window.JarvisUI = {
    setInitInfo(info) {
      if (info && info.provider) applyProviderBadge(info.provider, info.model);
      else if (info && info.model) modelLabel.textContent = info.model.toUpperCase();
      if (info && typeof info.voiceEnabled === "boolean") {
        voiceToggleBtn.classList.toggle("active", info.voiceEnabled);
        voiceToggleLabel.textContent = info.voiceEnabled ? "VOICE ON" : "VOICE OFF";
      }
      if (info && typeof info.autoMode === "boolean") {
        applyAutoBadge(info.autoMode);
      }
    },

    setState(state, customSub) {
      currentState = STATE_META[state] ? state : "standby";
      body.setAttribute("data-state", currentState);
      const meta = STATE_META[currentState];
      statusBadge.textContent = meta.badge;
      coreStateLabel.textContent = meta.label;
      coreStateSub.textContent = customSub ? String(customSub).toUpperCase() : meta.sub;
      activityPhase.textContent = meta.phase;
      if (customSub) activityDetail.textContent = String(customSub);
      else if (currentState === "standby") activityDetail.textContent = "All protocols nominal. Ready for autonomous execution.";
      micBtn.classList.toggle("listening", currentState === "listening" || currentState === "calibrating");
    },

    setBusy(flag) { setBusy(Boolean(flag)); },

    setToast(message) {
      statusToast.textContent = message || "";
      if (message) activityDetail.textContent = message;
    },

    addUserMessage(text, viaVoice) {
      hideWelcome();
      turnCount += 1;
      turnCounter.textContent = String(turnCount).padStart(2, "0");
      const el = document.createElement("div");
      el.className = "msg user";
      const role = document.createElement("div");
      role.className = "msg-role";
      role.textContent = viaVoice ? "YOU · VOICE" : "YOU";
      const bodyEl = document.createElement("div");
      bodyEl.textContent = text;
      el.appendChild(role);
      el.appendChild(bodyEl);
      chatFeed.appendChild(el);
      scrollFeed();
    },

    appendThinking(delta) {
      ensureAssistantCard();
      if (!activeThinkingEl) {
        activeThinkingEl = document.createElement("div");
        activeThinkingEl.className = "msg-thinking";
        activeAssistantEl.insertBefore(activeThinkingEl, activeTextEl);
      }
      activeThinkingEl.textContent += delta;
      activeThinkingEl.scrollTop = activeThinkingEl.scrollHeight;
      scrollFeed();
    },

    appendAssistant(delta) {
      ensureAssistantCard();
      activeTextEl.textContent += delta;
      scrollFeed();
    },

    finishAssistant() {
      activeAssistantEl = null;
      activeThinkingEl = null;
      activeTextEl = null;
      scrollFeed();
    },

    addInfoCard(text, kind) {
      hideWelcome();
      const card = document.createElement("div");
      card.className = "tool-card" + (kind ? ` ${kind}` : "");
      card.textContent = text;
      chatFeed.appendChild(card);
      scrollFeed();
    },

    setToolActive(toolName, isActive) {
      const chip = document.querySelector(`.proto-chip[data-tool="${toolName}"]`);
      if (chip) chip.classList.toggle("active", Boolean(isActive));
      if (isActive) {
        window.JarvisUI.addInfoCard(`▸ EXECUTING: ${toolName.toUpperCase()}`, "");
        activityDetail.textContent = `Running ${toolName}...`;
      }
    },

    clearChat() {
      activeAssistantEl = null;
      activeThinkingEl = null;
      activeTextEl = null;
      turnCount = 0;
      turnCounter.textContent = "00";
      chatFeed.innerHTML = "";
      if (welcomeCard) {
        welcomeCard.style.display = "";
        chatFeed.appendChild(welcomeCard);
      }
      statusToast.textContent = "Conversation memory cleared.";
      activityDetail.textContent = "Memory cleared. Standing by.";
    },

    updateTelemetry(data) {
      if (!data) return;
      if (typeof data.cpu === "number") {
        setGauge(cpuArc, data.cpu);
        cpuVal.textContent = `${Math.round(data.cpu)}%`;
        cpuHistory.push(data.cpu);
        if (cpuHistory.length > 40) cpuHistory.shift();
      }
      if (typeof data.netDown === "number") {
        netDownVal.textContent = `↓ ${formatRate(data.netDown)}`;
        netHistory.push(data.netDown);
        if (netHistory.length > 40) netHistory.shift();
      }
      if (typeof data.netUp === "number") {
        netUpVal.textContent = `↑ ${formatRate(data.netUp)}`;
      }
      drawSparkline();

      if (typeof data.ram === "number") {
        setGauge(ramArc, data.ram);
        ramVal.textContent = `${Math.round(data.ram)}%`;
      }
      if (typeof data.disk === "number") {
        setGauge(diskArc, data.disk);
        diskVal.textContent = `${Math.round(data.disk)}%`;
      }
      if (typeof data.battery === "number") {
        setGauge(batArc, data.battery);
        batVal.textContent = `${Math.round(data.battery)}%`;
        batLabel.textContent = data.plugged ? "AC" : "BAT";
        batTimeCorner.textContent = data.plugged ? "POWER · AC LINE" : (data.batTime || "POWER · BATTERY").toUpperCase();
      } else {
        setGauge(batArc, 100);
        batVal.textContent = "AC";
        batLabel.textContent = "PWR";
        batTimeCorner.textContent = "POWER · AC LINE";
      }
      if (data.ramDetail) ramDetail.textContent = data.ramDetail;
      if (data.diskDetail) diskDetail.textContent = data.diskDetail;
      if (data.activeWindow) targetWindowVal.textContent = data.activeWindow.toUpperCase();
      if (data.uptime) uptimeVal.textContent = data.uptime;
      if (data.cores) cpuCoresLabel.textContent = `${data.cores} CORES`;
    },

    showConfirm(req) {
      pendingConfirmId = req.id;
      authTitle.textContent = req.title || "AUTHORIZATION REQUIRED";
      authSubtitle.textContent = req.question || "High-risk action requires confirmation:";
      authDetail.textContent = req.detail || "";
      authOverlay.classList.remove("hidden");
      window.JarvisUI.setState("confirm", "USER APPROVAL REQUIRED");
    },

    hideConfirm() {
      pendingConfirmId = null;
      authOverlay.classList.add("hidden");
    },
  };

  // ------------------------------------------------------------------
  // User controls -> pywebview.api
  // ------------------------------------------------------------------
  function getApi() {
    return window.pywebview && window.pywebview.api ? window.pywebview.api : null;
  }

  function submitText(text) {
    const cleaned = (text || "").trim();
    if (!cleaned || busy) return;
    const api = getApi();
    if (!api) return;
    commandInput.value = "";
    api.send_message(cleaned);
  }

  sendBtn.addEventListener("click", () => submitText(commandInput.value));
  stopBtn.addEventListener("click", () => {
    const api = getApi();
    if (api) api.stop_turn();
  });
  commandInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      submitText(commandInput.value);
    } else if (e.key === "Escape") {
      commandInput.blur();
    }
  });

  micBtn.addEventListener("click", () => {
    if (busy) return;
    const api = getApi();
    if (api) api.trigger_voice();
  });

  providerToggleBtn.addEventListener("click", async () => {
    if (busy) return;
    const api = getApi();
    if (!api) return;
    const res = await api.switch_provider();
    if (res && res.provider) applyProviderBadge(res.provider, res.model);
  });

  autoToggleBtn.addEventListener("click", async () => {
    const api = getApi();
    if (!api) return;
    const enabled = await api.toggle_auto_mode();
    applyAutoBadge(enabled);
  });

  voiceToggleBtn.addEventListener("click", async () => {
    const api = getApi();
    if (!api) return;
    const enabled = await api.toggle_voice_output();
    voiceToggleBtn.classList.toggle("active", enabled);
    voiceToggleLabel.textContent = enabled ? "VOICE ON" : "VOICE OFF";
  });

  clearBtn.addEventListener("click", () => {
    const api = getApi();
    if (api && !busy) api.clear_conversation();
  });

  minBtn.addEventListener("click", () => {
    const api = getApi();
    if (api) api.minimize_window();
  });

  closeBtn.addEventListener("click", () => {
    const api = getApi();
    if (api) api.close_window();
  });

  document.querySelectorAll(".quick-chip").forEach((chip) => {
    chip.addEventListener("click", () => {
      if (busy) return;
      submitText(chip.getAttribute("data-prompt"));
    });
  });

  function resolveConfirm(allowed) {
    if (pendingConfirmId === null) return;
    const id = pendingConfirmId;
    const api = getApi();
    window.JarvisUI.hideConfirm();
    if (api) api.respond_confirm(id, Boolean(allowed));
  }

  authAllowBtn.addEventListener("click", () => resolveConfirm(true));
  authDenyBtn.addEventListener("click", () => resolveConfirm(false));

  window.addEventListener("keydown", (e) => {
    if (pendingConfirmId !== null) {
      if (e.key.toLowerCase() === "y") {
        e.preventDefault();
        resolveConfirm(true);
      } else if (e.key.toLowerCase() === "n" || e.key === "Escape") {
        e.preventDefault();
        resolveConfirm(false);
      }
      return;
    }
    if (e.key === "Escape" && busy) {
      e.preventDefault();
      const api = getApi();
      if (api) api.stop_turn();
      return;
    }
    if (e.ctrlKey && e.code === "Space") {
      e.preventDefault();
      if (!busy) {
        const api = getApi();
        if (api) api.trigger_voice();
      }
    }
  });

  window.addEventListener("pywebviewready", () => {
    const api = getApi();
    if (api) api.ui_ready();
  });
})();
