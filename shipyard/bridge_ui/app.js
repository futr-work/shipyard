// Shipyard Bridge — Interactive projection.v1 Prototype
import { initRefractionShader } from './shader.js';

const shader = initRefractionShader(document.getElementById('refraction-shader'));

const IOR_PRESETS = [
  { n: 1.52, label: 'IOR 1.52 Crown' },
  { n: 1.62, label: 'IOR 1.62 Flint' },
  { n: 1.333, label: 'IOR 1.33 Water' }
];
let iorIdx = 0;

document.getElementById('btn-ior').addEventListener('click', () => {
  iorIdx = (iorIdx + 1) % IOR_PRESETS.length;
  const preset = IOR_PRESETS[iorIdx];
  shader.setIor(preset.n);
  document.getElementById('ior-label').textContent = preset.label;
});

const GATES = [
  {
    id: 'g1',
    num: '01',
    name: 'Material Readiness',
    desc: 'Schema, WIP cap, distinct family check',
    status: 'pass',
    progress: 100,
    cmd: 'sy check --packet order.toml --json',
    contract: 'order.v1 + wip.cap <= 4 + builder.family != verifier.family'
  },
  {
    id: 'g2',
    num: '02',
    name: 'Builder Berth',
    desc: 'Isolated WorktreeBerth execution',
    status: 'pass',
    progress: 100,
    cmd: 'sy berth exec --kind worktree --adapter openai-codex',
    contract: 'clean worktree + zero secret leaks + atomic commit SHA'
  },
  {
    id: 'g3',
    num: '03',
    name: 'Pre-Outfit Checks',
    desc: 'Lint, unit tests, conformance suite',
    status: 'pass',
    progress: 100,
    cmd: 'python3 conformance/run_conformance.py --strict',
    contract: '11 JSON schemas valid + exit code 0 + hygiene clean'
  },
  {
    id: 'g4',
    num: '04',
    name: 'Cross-Family Verifier',
    desc: 'Independent model family review',
    status: 'pass',
    progress: 100,
    cmd: 'sy verify --different-family-from openai-codex',
    contract: 'OPERATOR_VERDICT: ACCEPT + REVIEWED_COMMIT == BUILDER_COMMIT'
  },
  {
    id: 'g5',
    num: '05',
    name: 'Dock & Logbook',
    desc: 'Immutable receipt & ready-for-review',
    status: 'pass',
    progress: 100,
    cmd: 'sy dock --target local --write-projection',
    contract: 'SQLite Logbook append + projection.v1 emitted'
  }
];

const BERTHS = [
  {
    id: 'berth-birthverse-29',
    name: 'hdiesel323/birthverse.com#29',
    kind: 'WorktreeBerth · hetzner-orca-runner',
    verdict: 'ACCEPT',
    verdictClass: 'accept',
    builderFamily: 'openai-codex',
    verifierFamily: 'z-ai/glm-5.3-flash',
    ticks: 20,
    sha: '9a2a389300c6',
    elapsed: '3m 42s',
    confidence: 0.97,
    receiptId: 'rcpt_8c6288b407f72bc5',
    notes: 'Added .factory/verify.json + unit test; npm run lint and vitest passed; cross-family auditor returned ACCEPT.'
  },
  {
    id: 'berth-factory-hub-164',
    name: 'hdiesel323/factory-hub#164',
    kind: 'ContainerBerth · orca-agent-dev-hel1',
    verdict: 'VERIFYING',
    verdictClass: 'verifying',
    builderFamily: 'openai-codex',
    verifierFamily: 'anthropic/claude',
    ticks: 15,
    sha: 'dbdc33f81a04',
    elapsed: '2m 19s',
    confidence: null,
    receiptId: 'rcpt_pending_164',
    notes: 'Pre-Outfit checks passed (258/258). Cross-family verifier currently auditing D1 intake idempotency index.'
  },
  {
    id: 'berth-tugboat-01',
    name: 'futr-work/tugboat-pr-babysitter',
    kind: 'WorktreeBerth · local-byob',
    verdict: 'BUILDING',
    verdictClass: 'building',
    builderFamily: 'google/gemini',
    verifierFamily: 'openai-codex',
    ticks: 9,
    sha: '4f81c2e90b12',
    elapsed: '1m 08s',
    confidence: null,
    receiptId: 'rcpt_pending_tugboat',
    notes: 'Sea Trials dry-run passed. Builder implementing stale-check auto-nudge with bounded retry budget.'
  },
  {
    id: 'berth-worldview-12',
    name: 'hdiesel323/worldview#12',
    kind: 'WorktreeBerth · orca-agent-dev-hel1',
    verdict: 'HOLD',
    verdictClass: 'hold',
    builderFamily: 'deepseek',
    verifierFamily: 'anthropic/claude',
    ticks: 14,
    sha: 'c04e711d3a90',
    elapsed: '5m 04s',
    confidence: 0.61,
    receiptId: 'rcpt_hold_wv12',
    notes: 'Fail-closed at Gate 04: verifier flagged missing read-only guard on spatial atlas export route.'
  }
];

const RECEIPTS = [
  { sha: '9a2a3893', msg: 'birthverse.com#29 — verify.json + vitest suite', fam: 'codex -> glm-5.3', verdict: 'ACCEPT', cls: 'accept' },
  { sha: 'dbdc33f8', msg: 'factory-hub#163 — NIM cross-family auditor rollout', fam: 'codex -> kimi-k3.1', verdict: 'ACCEPT', cls: 'accept' },
  { sha: 'c04e711d', msg: 'worldview#12 — missing read-only route guard', fam: 'deepseek -> claude', verdict: 'HOLD', cls: 'hold' },
  { sha: '8a317119', msg: 'agent-workspace#434 — live root fast-forward', fam: 'gemini -> codex', verdict: 'ACCEPT', cls: 'accept' }
];

const SIGNALS = [
  { tag: 'CONFORMANCE', cls: 'ok', time: '12s ago', text: '11/11 JSON schemas validated strictly (0 drift).' },
  { tag: 'FAMILY ISOLATION', cls: 'ok', time: '1m ago', text: 'Zero same-family builder/verifier collisions in 24h.' },
  { tag: 'GATE 04 HOLD', cls: 'warn', time: '8m ago', text: 'worldview#12 halted fail-closed awaiting route guard fix.' }
];

let selectedGateId = 'g4';
let dryRunRunning = false;

// ── Clock ──────────────────────────────────────────────────────────────────
function updateClock() {
  const el = document.getElementById('harbor-clock');
  const now = new Date();
  el.textContent = now.toISOString().slice(11, 19) + ' UTC';
}
updateClock();
setInterval(updateClock, 1000);

// ── Ground Switcher ────────────────────────────────────────────────────────
document.querySelectorAll('[data-set-ground]').forEach(btn => {
  btn.addEventListener('click', () => {
    const g = btn.dataset.setGround;
    document.documentElement.setAttribute('data-ground', g);
    document.querySelectorAll('[data-set-ground]').forEach(b => b.classList.toggle('active', b === btn));
    shader.setGround(g);
  });
});

// ── View Filter Pills ──────────────────────────────────────────────────────
document.querySelectorAll('.nav-pill').forEach(pill => {
  pill.addEventListener('click', () => {
    const view = pill.dataset.view;
    document.querySelectorAll('.nav-pill').forEach(p => p.classList.toggle('active', p === pill));

    const hero = document.querySelector('[data-section="hero"]');
    const gates = document.querySelector('[data-section="gates"]');
    const berths = document.querySelector('[data-section="berths"]');
    const bottom = document.querySelector('[data-section="bottom"]');
    const logbook = document.querySelector('[data-section="logbook"]');
    const radar = document.querySelector('[data-section="radar"]');

    [hero, gates, berths, bottom, logbook, radar].forEach(el => el.classList.remove('hidden-section'));

    if (view === 'berths') {
      hero.classList.add('hidden-section');
      bottom.classList.add('hidden-section');
    } else if (view === 'logbook') {
      hero.classList.add('hidden-section');
      gates.classList.add('hidden-section');
      berths.classList.add('hidden-section');
      radar.classList.add('hidden-section');
    } else if (view === 'radar') {
      hero.classList.add('hidden-section');
      gates.classList.add('hidden-section');
      berths.classList.add('hidden-section');
      logbook.classList.add('hidden-section');
    }
    requestAnimationFrame(() => shader.updateDecks());
  });
});

// ── Render Gates ───────────────────────────────────────────────────────────
function renderGates() {
  const rail = document.getElementById('gates-rail');
  rail.innerHTML = GATES.map(g => {
    const pillCls = g.status === 'pass' ? 'pass' : g.status === 'active' ? 'active' : 'idle';
    const pillTxt = g.status === 'pass' ? 'PASS' : g.status === 'active' ? 'RUNNING' : 'ARMED';
    const cardCls = [
      'gate-card',
      g.id === selectedGateId ? 'selected' : '',
      g.status === 'active' ? 'running' : '',
      g.status === 'pass' ? 'passed' : ''
    ].filter(Boolean).join(' ');
    const barColor = g.status === 'active' ? 'var(--accent-verify)' : 'var(--accent-accept)';

    return `
      <button class="${cardCls}" data-gate="${g.id}">
        <div class="gate-top">
          <span>GATE ${g.num}</span>
          <span class="gate-status-pill ${pillCls}">${pillTxt}</span>
        </div>
        <div class="gate-name">${g.name}</div>
        <div class="gate-desc">${g.desc}</div>
        <div class="gate-bar">
          <div class="gate-bar-fill" style="width:${g.progress}%;background:${barColor}"></div>
        </div>
      </button>
    `;
  }).join('');

  rail.querySelectorAll('[data-gate]').forEach(btn => {
    btn.addEventListener('click', () => {
      selectedGateId = btn.dataset.gate;
      renderGates();
    });
  });

  const active = GATES.find(g => g.id === selectedGateId) || GATES[0];
  document.getElementById('gate-detail-strip').innerHTML = `
    <div><strong>Gate ${active.num} · ${active.name}:</strong> <span style="color:var(--ink-secondary)">${active.contract}</span></div>
    <code class="gate-detail-code">$ ${active.cmd}</code>
  `;
}

// ── Render Berths ──────────────────────────────────────────────────────────
function renderBerths() {
  const grid = document.getElementById('berths-grid');
  grid.innerHTML = BERTHS.map(b => {
    const ticksHtml = Array.from({ length: 20 }, (_, i) =>
      `<span class="tick ${i < b.ticks ? `filled ${b.verdictClass}` : ''}"></span>`
    ).join('');

    return `
      <button class="berth-card" data-berth="${b.id}">
        <div class="berth-header">
          <div>
            <div class="berth-name">${b.name}</div>
            <div class="berth-kind">${b.kind}</div>
          </div>
          <span class="verdict-badge ${b.verdictClass}">${b.verdict}</span>
        </div>
        <div class="family-pair">
          <span class="family-chip">builder: ${b.builderFamily}</span>
          <span class="family-sep">-></span>
          <span class="family-chip">verifier: ${b.verifierFamily}</span>
        </div>
        <div class="tick-strip" aria-label="Progress ${b.ticks} of 20">${ticksHtml}</div>
        <div class="berth-foot">
          <span>commit ${b.sha}</span>
          <span>${b.elapsed}${b.confidence ? ` · conf ${b.confidence}` : ''}</span>
        </div>
      </button>
    `;
  }).join('');

  grid.querySelectorAll('[data-berth]').forEach(btn => {
    btn.addEventListener('click', () => {
      const berth = BERTHS.find(b => b.id === btn.dataset.berth);
      if (berth) openDrawer(berth);
    });
  });
}

// ── Render Logbook & Radar Signals ─────────────────────────────────────────
function renderActivityGrid() {
  const grid = document.getElementById('activity-grid');
  // Deterministic cadence pattern (4 rows x 24 cols = 96 cells)
  const levels = [
    0,1,2,1,0,1,2,3,2,1,2,2,1,0,2,3,3,2,1,2,3,2,3,3,
    1,2,1,0,1,2,2,3,1,2,3,2,1,1,2,2,3,3,2,1,2,3,2,3,
    0,1,1,2,1,0,1,2,2,1,2,3,2,1,1,2,2,3,2,2,3,3,2,3,
    1,0,2,2,1,1,2,2,3,2,1,2,2,2,3,2,1,2,3,2,2,3,3,3
  ];
  grid.innerHTML = levels.map(l => `<div class="activity-cell ${l ? 'l' + l : ''}"></div>`).join('');
}

function renderReceipts() {
  const list = document.getElementById('receipt-list');
  list.innerHTML = RECEIPTS.slice(0, 5).map(r => `
    <div class="receipt-row">
      <span class="receipt-sha">${r.sha}</span>
      <span class="receipt-msg">${r.msg}</span>
      <span class="receipt-fam">${r.fam}</span>
      <span class="verdict-badge ${r.cls}">${r.verdict}</span>
    </div>
  `).join('');
}

function renderSignals() {
  const list = document.getElementById('signal-list');
  list.innerHTML = SIGNALS.map(s => `
    <div class="signal-item">
      <div class="signal-head">
        <span class="signal-tag ${s.cls}">${s.tag}</span>
        <span style="color:var(--ink-muted)">${s.time}</span>
      </div>
      <div class="signal-text">${s.text}</div>
    </div>
  `).join('');
}

// ── Spring Inspection Drawer ───────────────────────────────────────────────
const scrim = document.getElementById('drawer-scrim');
const panel = document.getElementById('drawer-panel');

function openDrawer(berth) {
  document.getElementById('drawer-kicker').textContent = `PROJECTION.V1 · ${berth.receiptId}`;
  document.getElementById('drawer-title').textContent = berth.name;
  document.getElementById('drawer-summary').innerHTML = `
    <div style="display:flex;align-items:center;justify-content:space-between;gap:12px;margin-bottom:10px">
      <span style="font-family:var(--font-mono);font-size:11.5px;color:var(--ink-muted)">${berth.kind}</span>
      <span class="verdict-badge ${berth.verdictClass}">${berth.verdict}</span>
    </div>
    <p style="font-size:13px;color:var(--ink-secondary)">${berth.notes}</p>
  `;

  const payload = {
    schema: 'shipyard.projection.v1',
    berth_id: berth.id,
    target: berth.name,
    lineage: {
      builder_family: berth.builderFamily,
      verifier_family: berth.verifierFamily,
      distinct_family_verified: berth.builderFamily !== berth.verifierFamily
    },
    commit: {
      builder_commit: berth.sha,
      reviewed_commit: berth.verdict === 'ACCEPT' ? berth.sha : null
    },
    gate_verdict: berth.verdict,
    confidence: berth.confidence,
    receipt_id: berth.receiptId,
    read_only: true
  };
  document.getElementById('drawer-json').textContent = JSON.stringify(payload, null, 2);

  scrim.classList.add('open');
  panel.classList.add('open');
}

function closeDrawer() {
  scrim.classList.remove('open');
  panel.classList.remove('open');
}

scrim.addEventListener('click', closeDrawer);
document.getElementById('drawer-close').addEventListener('click', closeDrawer);
document.addEventListener('keydown', e => { if (e.key === 'Escape') closeDrawer(); });

// ── Live Dry-Run Order Simulation ──────────────────────────────────────────
document.getElementById('btn-dry-run').addEventListener('click', async () => {
  if (dryRunRunning) return;
  dryRunRunning = true;

  const btn = document.getElementById('btn-dry-run');
  const orb = document.getElementById('bridge-orb');
  const kicker = document.getElementById('orb-kicker');
  const title = document.getElementById('orb-title');
  const orderLabel = document.getElementById('active-order-label');

  btn.disabled = true;
  btn.querySelector('span').textContent = 'Running Formula...';
  const orderId = 'pkt_' + Math.random().toString(16).slice(2, 10);
  orderLabel.textContent = `Order: ${orderId} · dock=local · DRY-RUN`;

  // Reset gates
  GATES.forEach(g => { g.status = 'idle'; g.progress = 0; });
  orb.style.setProperty('--orb-hue', '258deg');
  kicker.textContent = 'FORMULA IN FLIGHT · CROSS-FAMILY ARMED';
  title.textContent = 'Executing closed-loop dry-run';
  renderGates();

  for (let i = 0; i < GATES.length; i++) {
    const g = GATES[i];
    selectedGateId = g.id;
    g.status = 'active';
    g.progress = 55;
    renderGates();
    await new Promise(r => setTimeout(r, 620));
    g.status = 'pass';
    g.progress = 100;
    renderGates();
    await new Promise(r => setTimeout(r, 200));
  }

  // Append receipt
  const newSha = Math.random().toString(16).slice(2, 10);
  RECEIPTS.unshift({
    sha: newSha,
    msg: `${orderId} — dry-run formula verified across 5 gates`,
    fam: 'codex -> claude',
    verdict: 'ACCEPT',
    cls: 'accept'
  });
  renderReceipts();

  const verdictsEl = document.getElementById('kpi-verdicts');
  verdictsEl.textContent = String(Number(verdictsEl.textContent) + 1);

  orb.style.setProperty('--orb-hue', '160deg');
  kicker.textContent = 'DRY-RUN ACCEPTED · LOGBOOK UPDATED';
  title.textContent = 'All 5 fail-closed gates passed';
  btn.disabled = false;
  btn.querySelector('span').textContent = 'Sling Dry-Run';
  dryRunRunning = false;

  setTimeout(() => {
    orb.style.setProperty('--orb-hue', '192deg');
    kicker.textContent = 'HARBOR NOMINAL · 5 GATES ARMED';
    title.textContent = 'Closed-loop voyage steady';
  }, 3200);
});

// ── Airgapped Radar Canvas ─────────────────────────────────────────────────
function startRadar() {
  const canvas = document.getElementById('radar-canvas');
  const ctx = canvas.getContext('2d');
  const cx = canvas.width / 2;
  const cy = canvas.height / 2;
  const r = cx - 18;
  let angle = 0;

  const blips = [
    { a: 0.7, d: 0.58, color: '#34d399' },
    { a: 2.3, d: 0.72, color: '#38bdf8' },
    { a: 4.1, d: 0.42, color: '#a78bfa' },
    { a: 5.4, d: 0.80, color: '#fbbf24' }
  ];

  function draw() {
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    const isLight = document.documentElement.getAttribute('data-ground') === 'porcelain';
    const ringStroke = isLight ? 'rgba(17,20,26,0.12)' : 'rgba(215,225,242,0.12)';
    const sweepColor = isLight ? 'rgba(2,132,199,0.22)' : 'rgba(56,189,248,0.22)';

    // Concentric rings
    [0.33, 0.66, 1].forEach(f => {
      ctx.beginPath();
      ctx.arc(cx, cy, r * f, 0, Math.PI * 2);
      ctx.strokeStyle = ringStroke;
      ctx.lineWidth = 1.5;
      ctx.stroke();
    });

    // Crosshairs
    ctx.beginPath();
    ctx.moveTo(cx - r, cy); ctx.lineTo(cx + r, cy);
    ctx.moveTo(cx, cy - r); ctx.lineTo(cx, cy + r);
    ctx.strokeStyle = ringStroke;
    ctx.stroke();

    // Sweep wedge
    ctx.save();
    ctx.translate(cx, cy);
    ctx.rotate(angle);
    const grad = ctx.createRadialGradient(0, 0, 8, 0, 0, r);
    grad.addColorStop(0, 'rgba(56,189,248,0.02)');
    grad.addColorStop(1, sweepColor);
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.arc(0, 0, r, -0.55, 0);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Leading edge line
    ctx.beginPath();
    ctx.moveTo(0, 0);
    ctx.lineTo(r, 0);
    ctx.strokeStyle = isLight ? 'rgba(2,132,199,0.65)' : 'rgba(56,189,248,0.75)';
    ctx.lineWidth = 2;
    ctx.stroke();
    ctx.restore();

    // Blips
    blips.forEach(b => {
      const bx = cx + Math.cos(b.a) * r * b.d;
      const by = cy + Math.sin(b.a) * r * b.d;
      let diff = (angle - b.a) % (Math.PI * 2);
      if (diff < 0) diff += Math.PI * 2;
      const glow = Math.max(0.25, 1 - diff / 2.2);

      ctx.beginPath();
      ctx.arc(bx, by, 4.5, 0, Math.PI * 2);
      ctx.fillStyle = b.color;
      ctx.globalAlpha = glow;
      ctx.fill();
      ctx.globalAlpha = 1;
    });

    angle = (angle + 0.016) % (Math.PI * 2);
    requestAnimationFrame(draw);
  }

  requestAnimationFrame(draw);
}

// ── Pointer-Tracking Optical Rim Refraction ────────────────────────────────
document.querySelectorAll('.glass-deck').forEach(deck => {
  deck.addEventListener('pointermove', e => {
    const rect = deck.getBoundingClientRect();
    const x = ((e.clientX - rect.left) / rect.width) * 100;
    const y = ((e.clientY - rect.top) / rect.height) * 100;
    deck.style.setProperty('--mx', `${x.toFixed(1)}%`);
    deck.style.setProperty('--my', `${y.toFixed(1)}%`);
  });
  deck.addEventListener('pointerleave', () => {
    deck.style.setProperty('--mx', '50%');
    deck.style.setProperty('--my', '0%');
  });
});

// ── Live /api/bridge Projection Hydration ──────────────────────────────────
async function syncLiveBridge() {
  try {
    const res = await fetch('/api/bridge', { cache: 'no-store' });
    if (!res.ok) return;
    const data = await res.json();
    if (!data || !data.ok) return;

    const maxWip = data.max_wip || 4;
    const wipActive = data.wip_active || 0;
    document.getElementById('kpi-berths').textContent = `${wipActive} / ${maxWip}`;

    const runs = Array.isArray(data.runs) ? data.runs : [];
    const radar = Array.isArray(data.radar) ? data.radar : [];

    if (runs.length > 0) {
      const accepted = runs.filter(r => ['accepted', 'dry_run'].includes(r.status)).length;
      const failed = runs.filter(r => ['failed', 'rejected', 'error', 'aborted'].includes(r.status)).length;
      const passRate = ((accepted / runs.length) * 100).toFixed(1);
      document.getElementById('kpi-pass').textContent = `${passRate}%`;
      document.getElementById('kpi-verdicts').textContent = String(runs.length);
      document.getElementById('orb-kicker').textContent = `LIVE PROJECTION.V1 · ${runs.length} LOGBOOK RUNS`;

      BERTHS.length = 0;
      runs.slice(0, 6).forEach(r => {
        const st = String(r.status || 'running').toLowerCase();
        const cls = ['accepted', 'dry_run'].includes(st) ? 'accept'
          : st === 'verifying' ? 'verifying'
          : ['failed', 'rejected', 'error', 'aborted'].includes(st) ? 'hold'
          : 'building';
        const ticks = cls === 'accept' ? 20 : cls === 'verifying' ? 15 : cls === 'hold' ? 14 : 9;
        BERTHS.push({
          id: r.run_id,
          name: r.task_id || r.run_id,
          kind: `WorktreeBerth · ${r.branch || 'main'}`,
          verdict: st.toUpperCase(),
          verdictClass: cls,
          builderFamily: (data.families && data.families.builder) || 'openai-codex',
          verifierFamily: (data.families && data.families.verifier) || 'anthropic',
          ticks,
          sha: String(r.run_id || '').slice(0, 12),
          elapsed: (r.updated_at || '').slice(11, 19) || 'live',
          confidence: null,
          receiptId: r.run_id,
          notes: r.packet_path ? `Packet: ${r.packet_path}` : 'Recorded in SQLite Logbook.',
          rawProjection: data.projection
        });
      });

      RECEIPTS.length = 0;
      runs.slice(0, 6).forEach(r => {
        const st = String(r.status || 'running').toLowerCase();
        const cls = ['accepted', 'dry_run'].includes(st) ? 'accept'
          : ['failed', 'rejected', 'error', 'aborted'].includes(st) ? 'hold'
          : 'verifying';
        RECEIPTS.push({
          sha: String(r.run_id || '').slice(0, 8),
          msg: `${r.task_id || r.run_id} (${r.branch || 'main'})`,
          fam: `${(data.families && data.families.builder) || 'builder'} -> ${(data.families && data.families.verifier) || 'verifier'}`,
          verdict: st.toUpperCase(),
          cls
        });
      });

      renderBerths();
      renderReceipts();
    } else {
      document.getElementById('orb-kicker').textContent = `LIVE PROJECTION.V1 · 0 RUNS (PREVIEW)`;
    }

    if (radar.length > 0) {
      SIGNALS.length = 0;
      radar.slice(0, 4).forEach(sig => {
        SIGNALS.push({
          tag: String(sig.source_kind || 'RADAR').toUpperCase(),
          cls: sig.severity === 'critical' || sig.severity === 'warning' ? 'warn' : 'ok',
          time: String(sig.observed_at || '').slice(11, 19) || 'live',
          text: sig.summary || sig.signal_id
        });
      });
      renderSignals();
    }
    requestAnimationFrame(() => shader.updateDecks());
  } catch {
    // Offline static fallback
  }
}

// ── Open Ocean Nautical Chart Renderer (#17) ───────────────────────────────
const chartState = {
  doc: null,
  zoom: 1,
  panX: 0,
  panY: 0,
  activeLayers: new Set(['harbor', 'wake', 'course', 'hazard', 'brain_lens']),
};

function openFeatureDrawer(feat) {
  const props = feat.properties || {};
  document.getElementById('drawer-kicker').textContent = `NAUTICAL-CHART.V1 · ${String(props.layer || 'chart').toUpperCase()}`;
  document.getElementById('drawer-title').textContent = String(props.label || props.run_id || props.signal_id || feat.id || 'Chart Mark');
  const summaryEl = document.getElementById('drawer-summary');
  if (props.untrusted_data) {
    summaryEl.textContent = `[UNTRUSTED SIGNAL] ${props.summary || 'Advisory radar signal (read-only).'}`;
  } else if (props.layer === 'brain_lens') {
    summaryEl.textContent = 'Memory / Logbook harbor sector summary (Bridge snapshot, read-only).';
  } else {
    summaryEl.textContent = props.summary || 'Read-only GeoJSON feature from Bridge snapshot.';
  }
  document.getElementById('drawer-json').textContent = JSON.stringify(feat, null, 2);
  scrim.classList.add('open');
  panel.classList.add('open');
}

function renderNauticalChart() {
  const svg = document.getElementById('nautical-chart-svg');
  if (!svg) return;
  const w = 20 / chartState.zoom;
  const h = 12 / chartState.zoom;
  svg.setAttribute('viewBox', `${(-w / 2 + chartState.panX).toFixed(3)} ${(-h / 2 + chartState.panY).toFixed(3)} ${w.toFixed(3)} ${h.toFixed(3)}`);
  while (svg.firstChild) svg.removeChild(svg.firstChild);

  const ns = 'http://www.w3.org/2000/svg';
  const mk = (tag, attrs) => {
    const el = document.createElementNS(ns, tag);
    Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, String(v)));
    return el;
  };

  // Bathymetry contours & graticule
  [2.5, 5.0, 7.5].forEach(r => {
    svg.appendChild(mk('circle', {
      cx: 0, cy: 0, r,
      fill: 'none', stroke: 'rgba(125, 211, 252, 0.12)', 'stroke-width': 0.04, 'stroke-dasharray': '0.18 0.18',
    }));
  });
  svg.appendChild(mk('line', { x1: -12, y1: 0, x2: 12, y2: 0, stroke: 'rgba(148, 163, 184, 0.18)', 'stroke-width': 0.03 }));
  svg.appendChild(mk('line', { x1: 0, y1: -8, x2: 0, y2: 8, stroke: 'rgba(148, 163, 184, 0.18)', 'stroke-width': 0.03 }));

  const features = (chartState.doc && Array.isArray(chartState.doc.features)) ? chartState.doc.features : [];
  const colors = { harbor: '#38bdf8', wake: '#34d399', course: '#a78bfa', hazard: '#f59e0b', brain_lens: '#f472b6' };

  features.forEach(feat => {
    const props = feat.properties || {};
    const layer = props.layer;
    if (!chartState.activeLayers.has(layer)) return;
    const geom = feat.geometry || {};
    const color = colors[layer] || '#e2e8f0';

    if (geom.type === 'LineString' && Array.isArray(geom.coordinates)) {
      const pts = geom.coordinates.map(([x, y]) => `${x},${-y}`).join(' ');
      svg.appendChild(mk('polyline', {
        points: pts,
        fill: 'none',
        stroke: color,
        'stroke-width': 0.1,
        'stroke-dasharray': props.line_style === 'dashed' ? '0.28 0.2' : 'none',
      }));
    } else if (geom.type === 'Point' && Array.isArray(geom.coordinates)) {
      const [x, y] = geom.coordinates;
      if (!Number.isFinite(x) || !Number.isFinite(y)) return;
      const g = mk('g', { class: 'chart-node' });
      g.appendChild(mk('circle', { cx: x, cy: -y, r: layer === 'harbor' ? 0.36 : 0.26, fill: color, stroke: '#0f172a', 'stroke-width': 0.06 }));
      const rawLabel = String(props.label || props.run_id || props.signal_id || feat.id || '');
      const label = mk('text', {
        x: x + 0.38, y: -y + 0.12, fill: 'rgba(226, 232, 240, 0.88)', 'font-size': '0.42', 'font-family': 'monospace',
      });
      label.textContent = rawLabel.length > 18 ? `${rawLabel.slice(0, 17)}…` : rawLabel;
      g.appendChild(label);
      g.addEventListener('click', () => openFeatureDrawer(feat));
      svg.appendChild(g);
    }
  });
}

async function syncNauticalChart() {
  const sub = document.getElementById('chart-sub');
  try {
    const res = await fetch('/api/bridge/chart.geojson', { cache: 'no-store' });
    if (!res.ok) {
      if (sub) sub.textContent = 'nautical-chart.v1 · [STALE] chart endpoint error';
      return;
    }
    chartState.doc = await res.json();
    if (sub && chartState.doc) {
      const dropped = Number(chartState.doc.dropped_signals || 0);
      const trunc = chartState.doc.truncated || {};
      const truncTotal = Object.values(trunc).reduce((a, b) => a + Number(b || 0), 0);
      const notes = [];
      if (truncTotal > 0) notes.push(`${truncTotal} hidden`);
      if (dropped > 0) notes.push(`${dropped} rejected`);
      sub.textContent = notes.length
        ? `nautical-chart.v1 · Bridge snapshot · ${notes.join(', ')}`
        : 'nautical-chart.v1 · Bridge snapshot · click any mark to inspect';
    }
    renderNauticalChart();
  } catch {
    if (sub) sub.textContent = 'nautical-chart.v1 · [STALE] offline or invalid JSON';
  }
}

document.querySelectorAll('#chart-layer-toggles .chart-layer-pill').forEach(btn => {
  btn.addEventListener('click', () => {
    const layer = btn.getAttribute('data-layer');
    if (chartState.activeLayers.has(layer)) {
      chartState.activeLayers.delete(layer);
      btn.classList.remove('active');
    } else {
      chartState.activeLayers.add(layer);
      btn.classList.add('active');
    }
    renderNauticalChart();
  });
});
document.getElementById('chart-zoom-in')?.addEventListener('click', () => { chartState.zoom = Math.min(4, chartState.zoom * 1.25); renderNauticalChart(); });
document.getElementById('chart-zoom-out')?.addEventListener('click', () => { chartState.zoom = Math.max(0.4, chartState.zoom / 1.25); renderNauticalChart(); });
document.getElementById('chart-zoom-reset')?.addEventListener('click', () => { chartState.zoom = 1; chartState.panX = 0; chartState.panY = 0; renderNauticalChart(); });

// Drag-pan support on Open Ocean SVG
const chartSvg = document.getElementById('nautical-chart-svg');
if (chartSvg) {
  let drag = null;
  chartSvg.addEventListener('pointerdown', e => {
    if (e.target.closest('.chart-node')) return;
    drag = { x: e.clientX, y: e.clientY, panX: chartState.panX, panY: chartState.panY };
  });
  window.addEventListener('pointermove', e => {
    if (!drag) return;
    const rect = chartSvg.getBoundingClientRect();
    if (!rect.width || !rect.height) return;
    const scale = Math.max((20 / chartState.zoom) / rect.width, (12 / chartState.zoom) / rect.height);
    chartState.panX = drag.panX - (e.clientX - drag.x) * scale;
    chartState.panY = drag.panY - (e.clientY - drag.y) * scale;
    renderNauticalChart();
  });
  window.addEventListener('pointerup', () => { drag = null; });
  window.addEventListener('pointercancel', () => { drag = null; });
}

// Init
renderGates();
renderBerths();
renderActivityGrid();
renderReceipts();
renderSignals();
startRadar();
renderNauticalChart();
syncLiveBridge();
syncNauticalChart();
setInterval(() => { syncLiveBridge(); syncNauticalChart(); }, 4000);
requestAnimationFrame(() => shader.updateDecks());
