// 3D views, built with Three.js. Source of static/scenes.js - rebuild with scripts/build_scenes.sh
//   <div data-scene="device">    the phone on the start page
//   <div data-scene="pipeline">  a running acquisition: data flows from the phone into the case
//   <div data-scene="evidence">  what was found, as clickable nodes around the phone
//   <div data-scene="activity">  day x hour landscape of recorded events
// Every view has a plain HTML counterpart on the same page, so nothing depends on WebGL.
import {
  AmbientLight, BufferAttribute, BufferGeometry, BoxGeometry, CanvasTexture, CircleGeometry, Color, CylinderGeometry,
  DirectionalLight, DynamicDrawUsage, ExtrudeGeometry, Group, InstancedMesh, Line, LineBasicMaterial, Mesh,
  MeshBasicMaterial, MeshStandardMaterial, Object3D, PerspectiveCamera, PMREMGenerator, Raycaster, Scene, Shape,
  ShapeGeometry, SphereGeometry, SRGBColorSpace, Vector2, Vector3, WebGLRenderer, ACESFilmicToneMapping,
} from "three";
import { RoomEnvironment } from "three/examples/jsm/environments/RoomEnvironment.js";

const calm = matchMedia("(prefers-reduced-motion: reduce)");
const css = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const clamp = (v, a, b) => Math.min(b, Math.max(a, v));

// ------------------------------------------------------------------ stage: renderer, camera, drag, sleep
class Stage {
  constructor(el, { fov = 30, distance = 10, pitch = 0.12, yaw = -0.5, minPitch = -0.6, maxPitch = 0.9, spin = 0, height = 0 }) {
    this.el = el;
    this.renderer = new WebGLRenderer({ antialias: true, alpha: true, powerPreference: "low-power" });
    this.renderer.toneMapping = ACESFilmicToneMapping;
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.canvas = this.renderer.domElement;
    this.canvas.setAttribute("aria-hidden", "true");
    el.prepend(this.canvas);
    this.scene = new Scene();
    const pm = new PMREMGenerator(this.renderer);
    this.scene.environment = pm.fromScene(new RoomEnvironment(), 0.04).texture;
    pm.dispose();
    this.scene.environmentIntensity = 0.75;
    const key = new DirectionalLight(0xffffff, 1.6);
    key.position.set(4, 7, 6);
    this.scene.add(key, new AmbientLight(0xffffff, 0.25));
    this.camera = new PerspectiveCamera(fov, 1, 0.1, 100);
    this.distance = distance; this.lookY = height;
    this.yaw = this.toYaw = yaw; this.pitch = this.toPitch = pitch;
    this.limits = [minPitch, maxPitch];
    this.spin = spin;
    this.root = new Group();
    this.scene.add(this.root);
    this.onFrame = () => {};
    this.visible = true; this.until = 0; this.last = performance.now();
    this.drag();
    new ResizeObserver(() => this.resize()).observe(el);
    new IntersectionObserver(([e]) => { this.visible = e.isIntersecting; this.wake(); }).observe(el);
    document.addEventListener("visibilitychange", () => this.wake());
    new MutationObserver(() => { if (this.onTheme) this.onTheme(); this.wake(); })
      .observe(document.documentElement, { attributes: true, attributeFilter: ["data-theme"] });
    this.resize();
  }
  drag() {
    let from = null;
    this.moved = false;
    this.canvas.addEventListener("pointerdown", (e) => {
      from = [e.clientX, e.clientY, this.toYaw, this.toPitch]; this.moved = false;
      this.canvas.setPointerCapture(e.pointerId); this.el.classList.add("grabbing");
    });
    this.canvas.addEventListener("pointermove", (e) => {
      if (!from) return;
      const dx = e.clientX - from[0], dy = e.clientY - from[1];
      if (Math.hypot(dx, dy) > 4) this.moved = true;
      this.toYaw = from[2] + dx * 0.008;
      this.toPitch = clamp(from[3] + dy * 0.006, ...this.limits);
      this.touched = performance.now();
      this.wake();
    });
    const end = () => { from = null; this.el.classList.remove("grabbing"); };
    this.canvas.addEventListener("pointerup", end);
    this.canvas.addEventListener("pointercancel", end);
    this.dragging = () => !!from;
  }
  resize() {
    const w = this.el.clientWidth, h = this.el.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h;
    this.camera.updateProjectionMatrix();
    if (this.onResize) this.onResize(w, h);
    this.wake();
  }
  wake(ms = 900) {
    this.until = Math.max(this.until, performance.now() + ms);
    if (!this.raf && this.visible && !document.hidden) { this.last = performance.now(); this.raf = requestAnimationFrame((t) => this.frame(t)); }
  }
  frame(t) {
    this.raf = 0;
    const dt = Math.min(0.05, (t - this.last) / 1000);
    this.last = t;
    const moving = !calm.matches && (this.spin || this.busy);
    if (moving && this.spin && !this.dragging() && t - (this.touched || 0) > 2500) this.toYaw += this.spin * dt;
    const k = calm.matches ? 1 : 1 - Math.exp(-9 * dt);
    this.yaw += (this.toYaw - this.yaw) * k;
    this.pitch += (this.toPitch - this.pitch) * k;
    const c = Math.cos(this.pitch) * this.distance;
    this.camera.position.set(Math.sin(this.yaw) * c, this.lookY + Math.sin(this.pitch) * this.distance, Math.cos(this.yaw) * c);
    this.camera.lookAt(0, this.lookY, 0);
    this.onFrame(dt, t / 1000);
    this.renderer.render(this.scene, this.camera);
    if (!this.raf && this.visible && !document.hidden && (moving || t < this.until)) this.raf = requestAnimationFrame((n) => this.frame(n));
  }
  screen(v) {                                    // world position -> pixels inside the stage
    const p = v.clone().project(this.camera);
    return [(p.x + 1) / 2 * this.el.clientWidth, (1 - p.y) / 2 * this.el.clientHeight, p.z];
  }
}

// ------------------------------------------------------------------ the phone (a generic slab phone)
function rounded(w, h, r) {
  const s = new Shape(), x = -w / 2, y = -h / 2;
  s.moveTo(x + r, y); s.lineTo(x + w - r, y); s.absarc(x + w - r, y + r, r, -Math.PI / 2, 0);
  s.lineTo(x + w, y + h - r); s.absarc(x + w - r, y + h - r, r, 0, Math.PI / 2);
  s.lineTo(x + r, y + h); s.absarc(x + r, y + h - r, r, Math.PI / 2, Math.PI);
  s.lineTo(x, y + r); s.absarc(x + r, y + r, r, Math.PI, Math.PI * 1.5);
  return s;
}
class Phone extends Group {
  constructor() {
    super();
    const W = 1.56, H = 3.26, D = 0.15, R = 0.27;
    const metal = new MeshStandardMaterial({ color: 0x8d929a, metalness: 0.95, roughness: 0.32 });
    const glass = new MeshStandardMaterial({ color: 0x07090c, metalness: 0.2, roughness: 0.12 });
    const back = new MeshStandardMaterial({ color: 0x3a3f47, metalness: 0.35, roughness: 0.5 });
    const slab = (w, h, r, d, bevel, mat) => {
      const g = new ExtrudeGeometry(rounded(w, h, r), { depth: d, bevelEnabled: true, bevelSize: bevel, bevelThickness: bevel, bevelSegments: 5, curveSegments: 20 });
      g.translate(0, 0, -d / 2);
      return new Mesh(g, mat);
    };
    this.add(slab(W, H, R, D, 0.025, metal));
    const front = new Mesh(new ShapeGeometry(rounded(W, H, R), 20), glass); front.position.z = D / 2 + 0.0265;
    const rear = new Mesh(new ShapeGeometry(rounded(W, H, R), 20), back); rear.position.z = -D / 2 - 0.0265; rear.rotation.y = Math.PI;
    this.add(front, rear);
    // display with a canvas texture
    this.cv = document.createElement("canvas"); this.cv.width = 560; this.cv.height = 1200;
    this.tex = new CanvasTexture(this.cv); this.tex.colorSpace = SRGBColorSpace; this.tex.anisotropy = 8;
    const sw = W - 0.09, sh = H - 0.09, sg = new ShapeGeometry(rounded(sw, sh, R - 0.045), 20);
    const pos = sg.attributes.position, uv = sg.attributes.uv;
    for (let i = 0; i < pos.count; i++) uv.setXY(i, pos.getX(i) / sw + 0.5, pos.getY(i) / sh + 0.5);
    const screen = new Mesh(sg, new MeshBasicMaterial({ map: this.tex, toneMapped: false }));
    screen.position.z = D / 2 + 0.0285;
    this.add(screen);
    // camera and buttons
    const bump = slab(0.72, 0.72, 0.2, 0.05, 0.012, back); bump.position.set(0.34, 1.16, -D / 2 - 0.05); this.add(bump);
    [[0.5, 1.33], [0.5, 1.0], [0.2, 1.165]].forEach(([x, y]) => {
      const ring = new Mesh(new CylinderGeometry(0.135, 0.135, 0.05, 36), metal), lens = new Mesh(new CircleGeometry(0.105, 32), glass);
      ring.rotation.x = Math.PI / 2; ring.position.set(x, y, -D / 2 - 0.105);
      lens.rotation.y = Math.PI; lens.position.set(x, y, -D / 2 - 0.132);
      this.add(ring, lens);
    });
    [[-1, 0.62, 0.3], [-1, 0.22, 0.3], [1, 0.5, 0.5]].forEach(([side, y, len]) => {
      const b = new Mesh(new BoxGeometry(0.03, len, 0.07), metal); b.position.set(side * (W / 2 + 0.03), y, 0); this.add(b);
    });
    this.show({});
  }
  show({ title = "", line = "", value = null, tone = "idle" }) {
    const sig = [title, line, value === null ? "" : Math.round(value), tone].join("|");
    if (sig === this.sig) return;
    this.sig = sig;
    const g = this.cv.getContext("2d"), W = this.cv.width, H = this.cv.height;
    const colors = { idle: ["#1a1f28", "#0d1016", "#8b95a5"], on: ["#1b3a8f", "#0c1838", "#a9c1ff"], ok: ["#0f5b43", "#08251c", "#8fe3c0"], err: ["#7a211b", "#2a0c0a", "#ffb4ab"] };
    const [a, b, c] = colors[tone] || colors.idle;
    const bg = g.createLinearGradient(0, 0, 0, H); bg.addColorStop(0, a); bg.addColorStop(1, b);
    g.fillStyle = bg; g.fillRect(0, 0, W, H);
    g.fillStyle = "#000"; g.beginPath(); g.roundRect(W / 2 - 76, 34, 152, 44, 22); g.fill();
    g.textAlign = "center"; g.fillStyle = "#fff";
    const font = "-apple-system, BlinkMacSystemFont, 'Segoe UI', sans-serif";
    const cx = W / 2, cy = 500, r = 150;
    g.lineWidth = 16; g.lineCap = "round";
    g.strokeStyle = "rgba(255,255,255,.14)"; g.beginPath(); g.arc(cx, cy, r, 0, 7); g.stroke();
    if (value !== null) {
      g.strokeStyle = c; g.beginPath(); g.arc(cx, cy, r, -Math.PI / 2, -Math.PI / 2 + Math.PI * 2 * clamp(value, 0.5, 100) / 100); g.stroke();
      g.font = `600 84px ${font}`; g.fillText(Math.round(value) + "%", cx, cy + 30);
    } else {                                      // plug / check glyph
      g.strokeStyle = c; g.lineWidth = 18; g.lineJoin = "round"; g.beginPath();
      if (tone === "idle") { g.moveTo(cx - 34, cy - 62); g.lineTo(cx - 34, cy - 18); g.moveTo(cx + 34, cy - 62); g.lineTo(cx + 34, cy - 18); g.moveTo(cx - 62, cy - 16); g.lineTo(cx + 62, cy - 16); g.arc(cx, cy - 6, 62, 0, Math.PI); g.moveTo(cx, cy + 58); g.lineTo(cx, cy + 92); }
      else if (tone === "err") { g.moveTo(cx - 48, cy - 48); g.lineTo(cx + 48, cy + 48); g.moveTo(cx + 48, cy - 48); g.lineTo(cx - 48, cy + 48); }
      else { g.moveTo(cx - 60, cy + 4); g.lineTo(cx - 16, cy + 48); g.lineTo(cx + 64, cy - 44); }
      g.stroke();
    }
    const fit = (text, size, y, color, weight) => {
      do g.font = `${weight} ${size}px ${font}`; while (g.measureText(text).width > W - 70 && --size > 22);
      g.fillStyle = color; g.fillText(text, cx, y);
    };
    fit(title, 50, 770, "#fff", 600);
    fit(line, 34, 828, c, 500);
    this.tex.needsUpdate = true;
  }
}

// ------------------------------------------------------------------ start page
function device(el) {
  const st = new Stage(el, { distance: 8.6, yaw: 0.45, pitch: 0.1 });
  const phone = new Phone();
  st.root.add(phone);
  st.spin = 0.0001;                              // keeps the frame loop alive for the slow sway
  let bob = 0;
  st.onFrame = (dt, t) => { if (!calm.matches) { bob += dt; phone.position.y = Math.sin(bob * 0.9) * 0.05; phone.rotation.y = Math.sin(bob * 0.45) * 0.22; } };
  const set = (d) => {
    phone.show(d ? { title: d.name || "iPhone", line: d.paired === false ? "Waiting for Trust" : "Connected", tone: d.paired === false ? "idle" : "on" }
      : { title: "No phone", line: "Connect a USB cable", tone: "idle" });
    st.wake();
  };
  set(null);
  document.addEventListener("iflab:devices", (e) => set(e.detail.find((d) => d.udid) || null));
}

// ------------------------------------------------------------------ running job: an X-ray of the phone
// Which part lights up for which step. Everything the tool reads comes out of flash storage; during analysis the
// part shown is the one that produced the data being parsed (photos -> camera, workouts -> motion sensor, ...).
const PARTS = {
  storage: "Flash storage", chip: "Main processor", secure: "Secure Enclave", battery: "Battery", camera: "Cameras",
  radio: "Wi-Fi and Bluetooth", modem: "Cellular modem", motion: "Motion sensors", port: "USB port",
};
const STEP_PART = [
  [/snapshot/i, ["chip"], "Reading model, iOS version and storage"], [/Backup encryption/, ["secure"], "Checking backup encryption"],
  [/Full backup/, ["storage", "port"], "Copying files out of storage"], [/Crash/, ["chip", "port"], "Copying crash logs"],
  [/^Sysdiagnose/, ["battery", "chip"], "Collecting power and usage logs"], [/Hash|Verify evidence/, ["storage"], "Fingerprinting every copied file"],
  [/Decrypt backup/, ["secure"], "Unlocking the copied files"], [/keychain/i, ["secure"], "Reading saved accounts"],
  [/Spyware scan/, ["storage", "chip"], "Comparing with known spyware"], [/Hash (working|results)/, ["storage"], "Fingerprinting every file"], [/Export/, ["storage"], "Writing the export"],
];
const DETAIL_PART = [
  [/^Communication:|^Contacts/, ["modem"], "Calls, messages and contacts"], [/^Photos & media:/, ["camera"], "Photos, videos and albums"], [/^Location:/, ["radio", "motion"], "Places and routes"],
  [/^Health & fitness:/, ["motion"], "Steps, heart rate, sleep and workouts"], [/^Network/, ["radio"], "Wi-Fi, Bluetooth and SIM"], [/^Web/, ["chip"], "Browsing and searches"],
  [/^Accounts/, ["secure"], "Accounts, permissions and settings"], [/^(App activity|Third-party|Device|Files|Apple Watch)/, ["chip", "storage"], "App and system records"],
  [/calls, messages/i, ["modem"], "Apps, calls and messages"], [/Health/, ["motion"], "Steps, workouts and routes"], [/Photos/, ["camera"], "Photos and where they were taken"],
  [/Wi-Fi/, ["radio"], "Contacts, Wi-Fi, Bluetooth and notes"], [/Sysdiagnose/, ["battery"], "Screen time and power log"], [/Sessions/, ["chip"], "App sessions and crash logs"],
  [/Deleted/, ["storage"], "Recovering deleted records"], [/Security/, ["secure"], "Security findings"], [/files/i, ["storage"], "Indexing files"], [/./, ["chip"], "Putting the timeline together"],
];
const ON_PHONE = /snapshot|Backup encryption|Full backup|Crash|^Sysdiagnose/;

function xray() {
  const g = new Group(), W = 2.5, H = 5.1, parts = {};
  const body = new MeshStandardMaterial({ transparent: true, opacity: 0.13, roughness: 0.2, metalness: 0.1, depthWrite: false });
  const rim = new MeshStandardMaterial({ color: 0x9aa1ab, metalness: 0.9, roughness: 0.3 });
  const slab = (w, h, r, d, mat, hole) => {
    const s = rounded(w, h, r); if (hole) s.holes.push(rounded(w - hole, h - hole, r - hole / 2));
    const geo = new ExtrudeGeometry(s, { depth: d, bevelEnabled: true, bevelSize: 0.012, bevelThickness: 0.012, bevelSegments: 2, curveSegments: 16 });
    geo.translate(0, 0, -d / 2); return new Mesh(geo, mat);
  };
  g.add(slab(W, H, 0.42, 0.3, rim, 0.13));
  const front = slab(W - 0.13, H - 0.13, 0.36, 0.01, body); front.position.z = 0.17; front.renderOrder = 5; g.add(front);
  const part = (key, w, h, d, x, y, z, r = 0.05) => {
    const mat = new MeshStandardMaterial({ roughness: 0.45, metalness: 0.25 });
    const m = slab(w, h, Math.min(r, w / 2.2, h / 2.2), d, mat); m.position.set(x, y, z); g.add(m);
    (parts[key] ||= { meshes: [], at: new Vector3(x, y, z), glow: 0 }).meshes.push(m); return m;
  };
  const plain = (w, h, d, x, y, z, r = 0.04) => { const m = slab(w, h, r, d, plain.mat); m.position.set(x, y, z); g.add(m); };
  plain.mat = new MeshStandardMaterial({ roughness: 0.6, metalness: 0.2 });
  part("battery", 1.12, 2.7, 0.12, -0.52, -0.42, -0.02, 0.12);
  plain(0.86, 2.75, 0.03, 0.66, -0.3, -0.08, 0.06);                        // logic board
  part("chip", 0.6, 0.6, 0.07, 0.66, 0.62, -0.01); part("secure", 0.24, 0.24, 0.08, 0.86, 0.08, 0, 0.03);
  part("storage", 0.6, 0.78, 0.08, 0.66, -0.5, 0, 0.04); part("modem", 0.5, 0.36, 0.06, 0.66, -1.3, -0.01, 0.03);
  part("motion", 0.22, 0.22, 0.06, 0.42, 0.08, -0.01, 0.03);
  [[-0.72, 2.02], [-0.72, 1.38], [-0.16, 1.7]].forEach(([x, y]) => { part("camera", 0.5, 0.5, 0.16, x, y, 0, 0.25); });
  parts.camera.at.set(-0.55, 1.7, 0);
  part("radio", 1.0, 0.09, 0.08, 0.6, 2.2, 0, 0.04); part("radio", 0.5, 0.3, 0.05, 0.66, 1.45, 0, 0.04);
  parts.radio.at.set(0.66, 1.8, 0);
  part("port", 0.42, 0.14, 0.14, 0, -2.38, 0, 0.05);
  plain(0.62, 0.42, 0.1, -0.68, -2.1, 0, 0.08); plain(0.62, 0.42, 0.1, 0.72, -2.1, 0, 0.08);   // speakers
  return { g, parts, body, plain: plain.mat, H };
}

function pipeline(el) {
  const st = new Stage(el, { distance: 13.4, fov: 28, yaw: -0.12, pitch: 0.08, minPitch: -0.4, maxPitch: 0.6 });
  const x = xray(); x.g.position.x = -1.7; x.g.rotation.y = 0.3; st.root.add(x.g);
  // the light band that sweeps the body, like a scanner
  const band = new Mesh(new BoxGeometry(2.62, 0.035, 0.46), new MeshBasicMaterial({ transparent: true, opacity: 0.5, depthWrite: false })); x.g.add(band);
  // the case on this Mac: blocks that fill up with the overall progress
  const N = 5, L = 3, V = 9, total = N * V * L, size = 0.24, gap = 0.3, home = [];
  const box = new InstancedMesh(new BoxGeometry(size, size, size), new MeshStandardMaterial({ metalness: 0.15, roughness: 0.42 }), total);
  for (let y = 0; y < V; y++) for (let z = 0; z < L; z++) for (let c = 0; c < N; c++)
    home.push(new Vector3(2.75 + (c - (N - 1) / 2) * gap, (y - (V - 1) / 2) * gap - 0.6, (z - (L - 1) / 2) * gap));
  const o = new Object3D(), full = new Color(), blank = new Color(), hot = new Color(), cold = new Color();
  let settled = 0, goal = 0, state = "queued", next = 0, active = [], fromPhone = true, clock = 0;
  const settle = () => {
    for (let i = 0; i < total; i++) {
      o.position.copy(home[i]); o.scale.setScalar(i < settled ? 1 : 0.4); o.updateMatrix(); box.setMatrixAt(i, o.matrix); box.setColorAt(i, i < settled ? full : blank);
    }
    box.instanceMatrix.needsUpdate = true; box.instanceColor.needsUpdate = true;
  };
  const paint = () => {
    full.set(css(state === "failed" ? "--crit" : "--accent")); blank.set(css("--stage-block")); hot.set(css("--scan")); cold.set(css("--part"));
    x.body.color.set(css("--accent")); x.plain.color.set(css("--stage-block")); band.material.color.copy(hot); settle();
  };
  box.instanceMatrix.setUsage(DynamicDrawUsage); st.root.add(box); st.onTheme = paint; paint();
  // particles: along the board to the USB port, then across to the case
  const P = 90, pts = new InstancedMesh(new BoxGeometry(0.05, 0.05, 0.05), new MeshBasicMaterial(), P);
  const seeds = Array.from({ length: P }, (_, i) => [i / P, Math.random() * 2 - 1, Math.random() * 2 - 1, 0.7 + Math.random() * 0.6]);
  pts.instanceMatrix.setUsage(DynamicDrawUsage); pts.frustumCulled = false; st.root.add(pts);
  const a = new Vector3(), b2 = new Vector3(), c2 = new Vector3(), d2 = new Vector3(), v = new Vector3();
  const mix = (p, q, t) => v.copy(p).lerp(q, t);
  // labels with leader lines
  const layer = document.createElement("div"); layer.className = "scene-labels"; el.appendChild(layer);
  const svg = document.createElementNS("http://www.w3.org/2000/svg", "svg"); svg.setAttribute("class", "leaders"); layer.appendChild(svg);
  const left = ["camera", "battery", "port"], tags = {};
  Object.keys(PARTS).forEach((k) => {
    const t = document.createElement("span"); t.className = "part-tag " + (left.includes(k) ? "l" : "r"); t.textContent = PARTS[k]; layer.appendChild(t);
    const l = document.createElementNS("http://www.w3.org/2000/svg", "line"); svg.appendChild(l); tags[k] = { t, l };
  });
  const caseTag = document.createElement("span"); caseTag.className = "part-tag case"; caseTag.textContent = "Case on this Mac"; layer.appendChild(caseTag);
  const order = ["radio", "chip", "motion", "secure", "storage", "modem"];
  st.onFrame = (dt) => {
    const live = state === "running" || state === "queued";
    clock += dt;
    if (!st.dragging() && !calm.matches) x.g.rotation.y = 0.3 + Math.sin(clock * 0.35) * 0.16;
    band.visible = live && !calm.matches; band.position.y = Math.sin(clock * 0.9) * 2.4;
    Object.entries(x.parts).forEach(([k, p]) => {
      const on = live && active.includes(k);
      p.glow += ((on ? 1 : 0) - p.glow) * Math.min(1, dt * 7);
      const pulse = p.glow * (calm.matches ? 1 : 0.78 + 0.22 * Math.sin(clock * 5));
      p.meshes.forEach((m) => { m.material.color.copy(cold).lerp(hot, p.glow); m.material.emissive.copy(hot); m.material.emissiveIntensity = pulse * 0.75; m.position.z = (m.userData.z ??= m.position.z) + p.glow * 0.16; });
    });
    x.g.updateMatrixWorld();
    // callouts
    const W = el.clientWidth, edge = [0, 0], spots = {};
    Object.keys(tags).forEach((k) => { spots[k] = st.screen(x.g.localToWorld(v.copy(x.parts[k].at))); });
    const l0 = st.screen(x.g.localToWorld(v.set(-1.5, 0, 0)))[0], r0 = st.screen(x.g.localToWorld(v.set(1.5, 0, 0)))[0];
    edge[0] = l0 - 26; edge[1] = r0 + 26;
    let lastY = -99;
    const place = (k, side, y) => {
      const { t, l } = tags[k], px = edge[side];
      t.style.transform = `translate(${side ? 0 : "-100%"}, -50%) translate(${(side ? px : px).toFixed(1)}px, ${y.toFixed(1)}px)`;
      t.classList.toggle("on", live && active.includes(k)); l.classList.toggle("on", live && active.includes(k));
      l.setAttribute("x1", spots[k][0]); l.setAttribute("y1", spots[k][1]); l.setAttribute("x2", px + (side ? -4 : 4)); l.setAttribute("y2", y);
    };
    left.forEach((k) => place(k, 0, spots[k][1]));
    order.forEach((k) => { const y = Math.max(spots[k][1], lastY + 27); lastY = y; place(k, 1, y); });
    const cs = st.screen(v.set(2.75, -2.2, 0)); caseTag.style.transform = `translate(-50%, 0) translate(${Math.min(cs[0], W - 80).toFixed(1)}px, ${cs[1].toFixed(1)}px)`;
    // data stream
    pts.visible = live && active.length > 0 && !calm.matches;
    if (pts.visible) {
      pts.material.color.copy(hot);
      const src = x.parts[active[0]];
      x.g.localToWorld(a.copy(src.at).setZ(0.12)); x.g.localToWorld(b2.set(0, -2.45, 0.05)); c2.set(0.2, -3.0, 0.2); d2.set(2.75, -1.9, 0);
      seeds.forEach((s, i) => {
        s[0] = (s[0] + dt * 0.24 * s[3]) % 1;
        let t = s[0], w;
        if (fromPhone) {                            // leaves through the USB port
          if (t < 0.42) { mix(a, b2, t / 0.42); w = 0.13; } else {
            const u = (t - 0.42) / 0.58, q = 1 - u;                      // curve from the port to the case
            v.set(q * q * b2.x + 2 * q * u * 0.9 + u * u * d2.x, q * q * b2.y + 2 * q * u * -3.3 + u * u * d2.y, q * q * b2.z + u * u * d2.z); w = 0.1 + 0.4 * u; }
        } else {                                    // analysing the copy: the case is read, shown on the matching part
          const u = t * t * (3 - 2 * t); mix(d2.set(2.1, -0.5, 0), a, u); w = 0.5 * (1 - u) + 0.08; v.y += Math.sin(Math.PI * u) * 0.5; }
        o.position.set(v.x + s[1] * w * 0.6, v.y + s[2] * w * (fromPhone ? 0.5 : 2), v.z + s[2] * w * 0.5);
        o.scale.setScalar(Math.min(1, Math.sin(Math.PI * t) * 3)); o.updateMatrix(); pts.setMatrixAt(i, o.matrix);
      });
      pts.instanceMatrix.needsUpdate = true;
    }
    const want = Math.round(goal / 100 * total);
    if (want < settled) { settled = want; settle(); }
    next -= dt;
    if (settled < want && next <= 0) { settled += Math.max(1, Math.round((want - settled) / 14)); next = 0.05; settle(); st.wake(); }
  };
  document.addEventListener("iflab:job", (e) => {
    const j = e.detail, changed = state !== j.state;
    state = j.state; goal = j.state === "done" ? 100 : j.overall;
    st.busy = state === "running" || state === "queued";
    const run = j.steps.filter((s) => s.status === "running");
    // several steps can run at once: show the one that reads the phone, else the last one started
    const cur = run.find((s) => ON_PHONE.test(s.name)) || run[run.length - 1];
    let hit = cur && STEP_PART.find(([re]) => re.test(cur.name));
    if (cur && cur.detail && /Analyze/.test(cur.name)) hit = DETAIL_PART.find(([re]) => re.test(cur.detail));
    active = hit ? hit[1] : []; fromPhone = !!cur && ON_PHONE.test(cur.name);
    const cap = document.getElementById("scan-caption");
    if (cap) {
      const say = (big, small) => { const [b, i] = cap.children; if (b.textContent !== big) b.textContent = big; if (i.textContent !== small) i.textContent = small; };
      if (state === "done") say("Extraction complete", "The case is ready to open.");
      else if (state === "failed" || state === "cancelled") say(state === "failed" ? "Stopped" : "Cancelled", "Finished steps are kept.");
      else say(hit ? hit[2] : "Preparing", fromPhone ? "Reading from the phone. Keep it connected." : cur ? "Working on the copy on this Mac. The phone isn't being read." : "");
    }
    if (changed) paint();
    st.wake();
  });
  const fit = (w, h) => { st.distance = w / h < 1.9 ? 13.4 * Math.min(1.9, 1.9 / (w / h)) : 13.4; svg.setAttribute("viewBox", `0 0 ${w} ${h}`); };
  st.onResize = fit; st.resize();
}

// ------------------------------------------------------------------ evidence map
function evidence(el) {
  const items = JSON.parse(el.dataset.items).filter((d) => d.count > 0);
  const st = new Stage(el, { distance: 12.4, yaw: 0.22, pitch: 0.1, minPitch: -0.3, maxPitch: 0.6, spin: 0.05 });
  const phone = new Phone(); phone.scale.setScalar(0.72); st.root.add(phone);
  phone.show({ title: el.dataset.device || "Phone", line: el.dataset.ios || "", tone: "on" });
  const top = Math.log10(Math.max(...items.map((d) => d.count), 10));
  const layer = document.createElement("div"); layer.className = "scene-labels"; el.appendChild(layer);
  const tones = ["--series-1", "--series-3", "--series-2", "--series-4"];
  const nodes = items.map((d, i) => {
    const a = (i / items.length) * Math.PI * 2, r = 3.6, up = i % 2 === 0, y = up ? 1.25 : -1.25;     // two rings, staggered
    const p = new Vector3(Math.sin(a) * r, y, Math.cos(a) * r);
    const mat = new MeshStandardMaterial({ metalness: 0.1, roughness: 0.35 });
    const ball = new Mesh(new SphereGeometry(0.13 + 0.25 * Math.log10(d.count + 1) / top, 36, 24), mat); ball.position.copy(p);
    const line = new Line(new BufferGeometry().setFromPoints([new Vector3(0, y * 0.5, 0), p]), new LineBasicMaterial({ transparent: true, opacity: 0.35 }));
    st.root.add(ball, line);
    const link = document.createElement("a");
    link.href = d.href; link.tabIndex = -1; link.className = "scene-label";
    const n = document.createElement("b"); n.textContent = d.count.toLocaleString();
    link.append(n, document.createTextNode(d.label)); layer.appendChild(link);
    const node = { d, p, up, r: ball.geometry.parameters.radius, ball, line, link, mat, big: 1 };
    link.addEventListener("pointerenter", () => { hover = node; st.wake(); });
    link.addEventListener("pointerleave", () => { hover = null; st.wake(); });
    return node;
  });
  let hover = null;
  st.onTheme = () => nodes.forEach((n) => { n.mat.color.set(css(tones[n.d.group % 4])); if (document.documentElement.dataset.theme === "dark") n.mat.color.multiplyScalar(0.55); n.line.material.color.set(css("--text-faint")); });
  st.onTheme();
  const ray = new Raycaster(), m = new Vector2();
  const pick = (e) => {
    const r = st.canvas.getBoundingClientRect();
    m.set((e.clientX - r.left) / r.width * 2 - 1, 1 - (e.clientY - r.top) / r.height * 2);
    ray.setFromCamera(m, st.camera);
    const hit = ray.intersectObjects(nodes.map((n) => n.ball))[0];
    return hit ? nodes.find((n) => n.ball === hit.object) : null;
  };
  st.canvas.addEventListener("pointermove", (e) => { if (st.dragging()) return; hover = pick(e); st.canvas.style.cursor = hover ? "pointer" : ""; st.wake(); });
  st.canvas.addEventListener("click", (e) => { if (st.moved) return; const n = pick(e); if (n) location.href = n.d.href; });
  const v = new Vector3();
  st.onFrame = (dt) => {
    if (hover) st.touched = performance.now();      // hold still while something is being pointed at
    phone.rotation.y = st.yaw * 0.85;               // the phone keeps facing the viewer
    nodes.forEach((n) => {
      n.big += ((n === hover ? 1.35 : 1) - n.big) * Math.min(1, dt * 12);
      n.ball.scale.setScalar(n.big);
      n.line.material.opacity = n === hover ? 0.9 : 0.3;
      const [x, y] = st.screen(v.copy(n.p));
      const near = clamp((st.camera.position.distanceTo(n.p) - (st.distance - 3.6)) / 7.2, 0, 1);
      const px = n.r * n.big * st.el.clientHeight / (2 * Math.tan(st.camera.fov * Math.PI / 360) * st.camera.position.distanceTo(n.p));
      n.link.style.transform = `translate(-50%, 0) translate(${x.toFixed(1)}px, ${(n.up ? y - px - 46 : y + px + 4).toFixed(1)}px)`;
      const show = n === hover ? 1 : clamp((0.62 - near) * 5, 0, 1);       // the far side stays unlabelled until pointed at
      n.link.style.opacity = show.toFixed(2);
      n.link.style.pointerEvents = show > 0.3 ? "auto" : "none";
      n.link.style.zIndex = n === hover ? 100 : Math.round((1 - near) * 50);
      n.link.classList.toggle("on", n === hover);
    });
  };
  st.onResize = (w, h) => { st.distance = w / h < 1.6 ? 12.4 * Math.min(1.8, 1.6 / (w / h)) : 12.4; };
  st.resize();
}

// ------------------------------------------------------------------ activity landscape (day x hour)
async function activity(el) {
  const data = await (await fetch(el.dataset.src)).json();
  if (!data.days.length) { el.closest(".card").hidden = true; return; }
  const D = data.days.length, cx = 0.27, cz = 0.27, max = Math.max(1, ...data.grid.flat());
  const st = new Stage(el, { distance: 15, yaw: -0.3, pitch: 0.68, minPitch: 0.15, maxPitch: 1.4, height: -0.3, fov: 24 });
  const bars = new InstancedMesh(new BoxGeometry(0.21, 1, 0.21), new MeshStandardMaterial({ roughness: 0.55, metalness: 0.05 }), D * 24);
  const o = new Object3D(), lo = new Color(), hi = new Color(), c = new Color(), at = (d, h) => [(d - (D - 1) / 2) * cx, (h - 11.5) * cz];
  const height = (n) => n ? 0.08 + 2.3 * Math.sqrt(n / max) : 0.025;
  let hot = -1, grow = calm.matches ? 1 : 0;
  const paint = () => {
    lo.set(css("--ramp-lo")); hi.set(css("--ramp-hi"));
    for (let i = 0; i < D * 24; i++) {
      const n = data.grid[Math.floor(i / 24)][i % 24];
      c.copy(lo).lerp(hi, n ? 0.15 + 0.85 * Math.sqrt(n / max) : 0);
      if (i === hot) c.set(css("--series-2"));
      bars.setColorAt(i, c);
    }
    bars.instanceColor.needsUpdate = true;
  };
  const shape = () => {
    for (let i = 0; i < D * 24; i++) {
      const d = Math.floor(i / 24), h = i % 24, [x, z] = at(d, h), y = height(data.grid[d][h]) * Math.min(1, Math.max(0.02, grow * 1.8 - d / D * 0.8));
      o.position.set(x, y / 2, z); o.scale.set(1, y, 1); o.updateMatrix(); bars.setMatrixAt(i, o.matrix);
    }
    bars.instanceMatrix.needsUpdate = true; bars.computeBoundingSphere();
  };
  st.root.add(bars); st.root.position.y = -0.6; st.onTheme = paint; paint(); shape();
  const layer = document.createElement("div"); layer.className = "scene-labels"; el.appendChild(layer);
  const label = (text, x, z) => { const s = document.createElement("span"); s.className = "scene-axis"; s.textContent = text; layer.appendChild(s); return [s, new Vector3(x, -0.6, z)]; };
  const zEnd = 12.6 * cz, xEnd = (D / 2 + 0.9) * cx;
  const marks = [0, 6, 12, 18, 23].map((h) => label(String(h).padStart(2, "0") + ":00", -xEnd - 0.45, at(0, h)[1]));
  const every = Math.max(1, Math.ceil(D / 6));
  data.days.forEach((d, i) => { if (i % every === 0) marks.push(label(d.slice(5), at(i, 0)[0], zEnd + 0.3)); });
  const tip = document.createElement("div"); tip.className = "tip"; el.appendChild(tip);
  const ray = new Raycaster(), m = new Vector2();
  const pick = (e) => {
    const r = st.canvas.getBoundingClientRect();
    m.set((e.clientX - r.left) / r.width * 2 - 1, 1 - (e.clientY - r.top) / r.height * 2);
    ray.setFromCamera(m, st.camera);
    const hit = ray.intersectObject(bars)[0];
    return hit ? hit.instanceId : -1;
  };
  st.canvas.addEventListener("pointermove", (e) => {
    if (st.dragging() && st.moved) { tip.style.display = "none"; return; }
    const i = pick(e);
    if (i !== hot) { hot = i; paint(); st.wake(); }
    st.canvas.style.cursor = i < 0 ? "" : "pointer";
    if (i < 0) { tip.style.display = "none"; return; }
    const d = Math.floor(i / 24), h = i % 24, r = el.getBoundingClientRect();
    tip.textContent = "";
    const b = document.createElement("strong"); b.textContent = data.grid[d][h].toLocaleString() + " events";
    tip.append(b, `${data.days[d]}, ${String(h).padStart(2, "0")}:00-${String(h).padStart(2, "0")}:59`);
    tip.style.display = "block";
    tip.style.left = clamp(e.clientX - r.left + 14, 0, r.width - tip.offsetWidth) + "px";
    tip.style.top = Math.max(0, e.clientY - r.top - 52) + "px";
  });
  st.canvas.addEventListener("pointerleave", () => { hot = -1; tip.style.display = "none"; paint(); st.wake(); });
  st.canvas.addEventListener("click", (e) => { if (st.moved) return; const i = pick(e); if (i >= 0) location.href = el.dataset.day.replace("DAY", data.days[Math.floor(i / 24)]); });
  st.onFrame = (dt) => {
    if (grow < 1) { grow = Math.min(1, grow + dt * 0.9); shape(); st.wake(); }
    marks.forEach(([s, p]) => { const [x, y] = st.screen(p); s.style.transform = `translate(-50%, -50%) translate(${x.toFixed(1)}px, ${y.toFixed(1)}px)`; });
  };
  const fit = (w, h) => { st.distance = Math.max(11.5, (D * cx + 5) / (2 * Math.tan(12 * Math.PI / 180) * (w / h)) + 5); };
  st.onResize = fit; st.resize();
}

const scenes = { device, pipeline, evidence, activity };
document.querySelectorAll("[data-scene]").forEach(async (el) => {
  try {
    await scenes[el.dataset.scene](el);           // listeners are attached before the first await returns
    el.classList.add("ready");
  } catch (e) {
    console.warn("3D view unavailable:", e);
    el.classList.add("no-webgl");                 // the plain HTML next to it carries the same information
  }
});
document.dispatchEvent(new CustomEvent("iflab:scenes"));      // app.js answers with the latest device / job state
