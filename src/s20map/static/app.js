"use strict";

// ----------------------------------------------------------------------------- constants
const FLOOR = [146, 196, 255];
const WALL = [120, 141, 161];
const ZONE_STYLE = {
  nogo: { fill: "rgba(229, 72, 77, 0.28)", stroke: "#e5484d", label: "No-go" },
  nomop: { fill: "rgba(240, 160, 40, 0.28)", stroke: "#f0a028", label: "No-mop" },
};
const HANDLE_PX = 7;
const MIN_ZONE_M = 0.2;
const MIN_SPLIT_M = 0.3;
const HINTS = {
  select: "Drag to pan, scroll to zoom. Click a room to rename it, click a zone to move or resize it.",
  nogo: "Drag on the map to draw a no-go rectangle. Press Save zones when done.",
  nomop: "Drag on the map to draw a no-mop rectangle. Press Save zones when done.",
  merge: "Click two or more adjacent rooms, then press Merge rooms in the sidebar.",
  split: "Click a room to pick it, then drag a line across it to split it. Hold Shift to lock the line horizontal or vertical.",
};

// ----------------------------------------------------------------------------- state
const el = (id) => document.getElementById(id);
const canvas = el("map");
const ctx = canvas.getContext("2d");

const state = {
  map: null, // MapState from /api/map
  grid: null, // recoloured grid as an offscreen canvas
  view: { scale: 1, ox: 0, oy: 0 },
  tool: "select",
  zones: [], // editable copy: {kind, x0, y0, x1, y1} in metres, x0<x1, y0<y1
  dirty: false,
  selectedRoom: null,
  selectedZone: null,
  hoverRoom: null,
  mergeSelection: new Set(),
  splitRoom: null,
  showPath: true,
  showLabels: true,
  drag: null,
};

// ----------------------------------------------------------------------------- api
async function request(method, path, body) {
  const response = await fetch(path, {
    method,
    credentials: "same-origin",
    headers: body ? { "content-type": "application/json" } : undefined,
    body: body ? JSON.stringify(body) : undefined,
  });
  const text = await response.text();
  let data = null;
  try {
    data = text ? JSON.parse(text) : null;
  } catch {
    data = { detail: text };
  }
  if (!response.ok) {
    const error = new Error((data && data.detail) || `HTTP ${response.status}`);
    error.status = response.status;
    error.state = data && data.state;
    throw error;
  }
  return data;
}

// ----------------------------------------------------------------------------- geometry
function meta() {
  return state.map.map.meta;
}
function worldToGrid(x, y) {
  const m = meta();
  return [(x - m.origin[0]) / m.resolution, m.height - (y - m.origin[1]) / m.resolution - 1];
}
function gridToWorld(px, py) {
  const m = meta();
  return [px * m.resolution + m.origin[0], (m.height - 1 - py) * m.resolution + m.origin[1]];
}
// The map's display rotation (0/90/180/270, stored on the robot) turns the grid about its
// centre. Everything on screen goes through these two so hit-testing stays exact.
function gridToScreen(px, py) {
  const m = meta();
  const cx = m.width / 2;
  const cy = m.height / 2;
  let x = px - cx;
  let y = py - cy;
  const r = m.rotation_deg || 0;
  if (r === 90) [x, y] = [-y, x];
  else if (r === 180) [x, y] = [-x, -y];
  else if (r === 270) [x, y] = [y, -x];
  return [(x + cx) * state.view.scale + state.view.ox, (y + cy) * state.view.scale + state.view.oy];
}
function screenToGrid(sx, sy) {
  const m = meta();
  const cx = m.width / 2;
  const cy = m.height / 2;
  let x = (sx - state.view.ox) / state.view.scale - cx;
  let y = (sy - state.view.oy) / state.view.scale - cy;
  const r = m.rotation_deg || 0;
  if (r === 90) [x, y] = [y, -x];
  else if (r === 180) [x, y] = [-x, -y];
  else if (r === 270) [x, y] = [-y, x];
  return [x + cx, y + cy];
}
function worldToScreen(x, y) {
  return gridToScreen(...worldToGrid(x, y));
}
function screenToWorld(sx, sy) {
  return gridToWorld(...screenToGrid(sx, sy));
}
function pointInPolygon([x, y], polygon) {
  let inside = false;
  for (let i = 0, j = polygon.length - 1; i < polygon.length; j = i++) {
    const [xi, yi] = polygon[i];
    const [xj, yj] = polygon[j];
    if (yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi) inside = !inside;
  }
  return inside;
}
function centroid(polygon) {
  const n = polygon.length;
  return [polygon.reduce((s, p) => s + p[0], 0) / n, polygon.reduce((s, p) => s + p[1], 0) / n];
}
function zoneFromPolygon(zone) {
  const xs = zone.polygon.map((p) => p[0]);
  const ys = zone.polygon.map((p) => p[1]);
  return { kind: zone.kind, x0: Math.min(...xs), y0: Math.min(...ys), x1: Math.max(...xs), y1: Math.max(...ys) };
}
function zoneCorners(z) {
  // top-left, top-right, bottom-right, bottom-left with y pointing up, as the app stores them
  return [
    [z.x0, z.y1],
    [z.x1, z.y1],
    [z.x1, z.y0],
    [z.x0, z.y0],
  ];
}
function zoneContains(z, [x, y]) {
  return x >= z.x0 && x <= z.x1 && y >= z.y0 && y <= z.y1;
}
function normalise(z) {
  return {
    kind: z.kind,
    x0: Math.min(z.x0, z.x1),
    x1: Math.max(z.x0, z.x1),
    y0: Math.min(z.y0, z.y1),
    y1: Math.max(z.y0, z.y1),
  };
}
function snapAxis(start, end) {
  // lock to 0/90/180/270 degrees: keep whichever axis the stroke moved along more
  const dx = end[0] - start[0];
  const dy = end[1] - start[1];
  return Math.abs(dx) >= Math.abs(dy) ? [end[0], start[1]] : [start[0], end[1]];
}
function screenBox(z) {
  // screen-space bounding box of a zone; axis-aligned for every 90-degree rotation
  const pts = zoneCorners(z).map((c) => worldToScreen(...c));
  const xs = pts.map((p) => p[0]);
  const ys = pts.map((p) => p[1]);
  return [Math.min(...xs), Math.min(...ys), Math.max(...xs), Math.max(...ys)];
}

// ----------------------------------------------------------------------------- loading
async function loadGrid() {
  const image = new Image();
  image.src = `api/map/grid.png?v=${encodeURIComponent(state.map.version || state.map.fetched_at)}`;
  await image.decode();
  const off = document.createElement("canvas");
  off.width = image.width;
  off.height = image.height;
  const octx = off.getContext("2d");
  octx.drawImage(image, 0, 0);
  const data = octx.getImageData(0, 0, off.width, off.height);
  const px = data.data;
  for (let i = 0; i < px.length; i += 4) {
    const v = px[i];
    let rgb = null;
    if (v < 100) rgb = WALL;
    else if (v >= 250) rgb = FLOOR;
    if (rgb) {
      px[i] = rgb[0];
      px[i + 1] = rgb[1];
      px[i + 2] = rgb[2];
      px[i + 3] = 255;
    } else {
      px[i + 3] = 0; // unknown: transparent
    }
  }
  octx.putImageData(data, 0, 0);
  state.grid = off;
}

function applyState(mapState, { keepZones = false } = {}) {
  state.map = mapState;
  if (!keepZones) {
    state.zones = mapState.map.zones.map(zoneFromPolygon);
    state.dirty = false;
    state.selectedZone = null;
  }
  const ids = new Set(mapState.map.rooms.map((r) => r.id));
  if (state.selectedRoom && !ids.has(state.selectedRoom)) state.selectedRoom = null;
  if (state.splitRoom && !ids.has(state.splitRoom)) state.splitRoom = null;
  for (const id of [...state.mergeSelection]) if (!ids.has(id)) state.mergeSelection.delete(id);
  const m = mapState.map.meta;
  el("map-meta").textContent = `map ${mapState.map.map_id.slice(0, 8)} · version ${(mapState.version || "?").slice(0, 8)} · ${new Date(mapState.fetched_at * 1000).toLocaleTimeString()}${m.rotation_deg ? ` · rotated ${m.rotation_deg}°` : ""}`;
  renderSidebar();
  updateButtons();
}

async function loadAll({ refresh = false, keepZones = false } = {}) {
  const mapState = await request("GET", refresh ? "api/map?refresh=true" : "api/map");
  const first = !state.map;
  applyState(mapState, { keepZones });
  await loadGrid();
  if (first) fit();
  draw();
}

async function loadDevice() {
  try {
    const d = await request("GET", "api/device");
    el("device-name").textContent = `${d.name} · ${d.map_name ? `map ${d.map_name}` : "S20"}`;
    el("device-status").textContent = `${d.online ? "online" : "offline"} · ${d.working_status.replace(/_/g, " ")} · battery ${d.battery ?? "?"}%`;
  } catch (error) {
    el("device-status").textContent = error.message;
  }
}

async function loadBackups() {
  try {
    const items = await request("GET", "api/backups");
    const list = el("backup-list");
    list.replaceChildren();
    for (const b of items.slice(0, 12)) {
      const li = document.createElement("li");
      const name = document.createElement("span");
      name.className = "name";
      name.textContent = `${new Date(b.created_at * 1000).toLocaleString()} · ${b.kind}`;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.textContent = "Restore";
      btn.addEventListener("click", (event) => {
        event.stopPropagation();
        restoreBackup(b);
      });
      li.append(name, btn);
      list.append(li);
    }
    if (!items.length) {
      const li = document.createElement("li");
      li.className = "muted";
      li.textContent = "none yet";
      list.append(li);
    }
  } catch (error) {
    notify(error.message, "error");
  }
}

// ----------------------------------------------------------------------------- drawing
function resizeCanvas() {
  const rect = canvas.getBoundingClientRect();
  const dpr = window.devicePixelRatio || 1;
  canvas.width = Math.round(rect.width * dpr);
  canvas.height = Math.round(rect.height * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  draw();
}

function fit() {
  if (!state.map) return;
  const rect = canvas.getBoundingClientRect();
  const m = meta();
  const swapped = m.rotation_deg === 90 || m.rotation_deg === 270;
  const w = swapped ? m.height : m.width;
  const h = swapped ? m.width : m.height;
  const scale = Math.min(rect.width / w, rect.height / h) * 0.94;
  // the rotation pivots on the grid centre, so centre the unrotated grid and it lands right
  state.view = {
    scale,
    ox: rect.width / 2 - (m.width / 2) * scale,
    oy: rect.height / 2 - (m.height / 2) * scale,
  };
  draw();
}

function tracePolygon(points) {
  ctx.beginPath();
  points.forEach(([x, y], i) => (i ? ctx.lineTo(x, y) : ctx.moveTo(x, y)));
  ctx.closePath();
}

function draw() {
  const rect = canvas.getBoundingClientRect();
  ctx.clearRect(0, 0, rect.width, rect.height);
  if (!state.map || !state.grid) return;
  const { scale } = state.view;
  const m = meta();

  // raster, rotated about the grid centre
  const [cx, cy] = gridToScreen(m.width / 2, m.height / 2);
  ctx.save();
  ctx.translate(cx, cy);
  ctx.rotate(((m.rotation_deg || 0) * Math.PI) / 180);
  ctx.imageSmoothingEnabled = false;
  ctx.drawImage(state.grid, (-m.width / 2) * scale, (-m.height / 2) * scale, m.width * scale, m.height * scale);
  ctx.restore();

  for (const room of state.map.map.rooms) {
    const pts = room.polygon.map((p) => worldToScreen(...p));
    tracePolygon(pts);
    const merging = state.mergeSelection.has(room.id);
    const splitting = room.id === state.splitRoom;
    const active = room.id === state.selectedRoom || room.id === state.hoverRoom || merging || splitting;
    ctx.fillStyle = hexToRgba(room.color, active ? 0.78 : 0.45);
    ctx.fill();
    ctx.lineWidth = merging || splitting ? 3 : active ? 2 : 1;
    ctx.strokeStyle = merging ? "#7c3aed" : splitting ? "#0f766e" : active ? "#1d4ed8" : "#5a7ca8";
    ctx.stroke();
  }

  if (state.showPath) {
    ctx.lineWidth = Math.max(1, scale * 0.35);
    ctx.strokeStyle = "rgba(255,255,255,0.85)";
    ctx.lineJoin = "round";
    for (const run of state.map.map.path) {
      ctx.beginPath();
      run.forEach((p, i) => {
        const [x, y] = worldToScreen(...p);
        i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
      });
      ctx.stroke();
    }
  }

  state.zones.forEach((z, index) => {
    const style = ZONE_STYLE[z.kind];
    const [x0, y0, x1, y1] = screenBox(z);
    ctx.fillStyle = style.fill;
    ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    ctx.lineWidth = index === state.selectedZone ? 2.5 : 1.5;
    ctx.strokeStyle = style.stroke;
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    if (index === state.selectedZone) {
      for (const [wx, wy] of zoneCorners(z)) {
        const [sx, sy] = worldToScreen(wx, wy);
        ctx.fillStyle = "#fff";
        ctx.strokeStyle = style.stroke;
        ctx.lineWidth = 1.5;
        ctx.beginPath();
        ctx.rect(sx - HANDLE_PX / 2, sy - HANDLE_PX / 2, HANDLE_PX, HANDLE_PX);
        ctx.fill();
        ctx.stroke();
      }
      ctx.fillStyle = style.stroke;
      ctx.font = "12px sans-serif";
      ctx.fillText(`${style.label} ${(z.x1 - z.x0).toFixed(2)} × ${(z.y1 - z.y0).toFixed(2)} m`, x0 + 4, y0 - 6);
    }
  });

  const d = state.drag;
  if (d && d.mode === "draw" && d.zone) {
    const z = normalise(d.zone);
    const style = ZONE_STYLE[z.kind];
    const [x0, y0, x1, y1] = screenBox(z);
    ctx.fillStyle = style.fill;
    ctx.fillRect(x0, y0, x1 - x0, y1 - y0);
    ctx.setLineDash([6, 4]);
    ctx.strokeStyle = style.stroke;
    ctx.strokeRect(x0, y0, x1 - x0, y1 - y0);
    ctx.setLineDash([]);
  }
  if (d && d.mode === "splitline" && d.end) {
    const [x0, y0] = worldToScreen(...d.start);
    const [x1, y1] = worldToScreen(...d.end);
    ctx.setLineDash([8, 5]);
    ctx.lineWidth = 2.5;
    ctx.strokeStyle = "#0f766e";
    ctx.beginPath();
    ctx.moveTo(x0, y0);
    ctx.lineTo(x1, y1);
    ctx.stroke();
    ctx.setLineDash([]);
  }

  const dock = state.map.map.dock;
  if (dock) {
    const [x, y] = worldToScreen(dock.x, dock.y);
    const r = Math.max(5, scale * 2);
    ctx.beginPath();
    ctx.arc(x, y, r, 0, Math.PI * 2);
    ctx.fillStyle = "#2f6f3e";
    ctx.fill();
    ctx.strokeStyle = "#fff";
    ctx.lineWidth = 2;
    ctx.stroke();
    const tip = worldToScreen(dock.x + Math.cos(dock.heading) * 0.4, dock.y + Math.sin(dock.heading) * 0.4);
    ctx.beginPath();
    ctx.moveTo(x, y);
    ctx.lineTo(...tip);
    ctx.strokeStyle = "#2f6f3e";
    ctx.lineWidth = 2;
    ctx.stroke();
  }

  if (state.showLabels) {
    ctx.font = "600 13px sans-serif";
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    for (const room of state.map.map.rooms) {
      const [x, y] = worldToScreen(...centroid(room.polygon));
      ctx.lineWidth = 3;
      ctx.strokeStyle = "rgba(255,255,255,0.9)";
      ctx.strokeText(room.name, x, y);
      ctx.fillStyle = "#1b3a5c";
      ctx.fillText(room.name, x, y);
    }
    ctx.textAlign = "start";
    ctx.textBaseline = "alphabetic";
  }
}

function hexToRgba(hex, alpha) {
  const n = parseInt(hex.slice(1), 16);
  return `rgba(${(n >> 16) & 255}, ${(n >> 8) & 255}, ${n & 255}, ${alpha})`;
}

// ----------------------------------------------------------------------------- hit testing
function hitHandle(sx, sy) {
  if (state.selectedZone === null) return null;
  const corners = zoneCorners(state.zones[state.selectedZone]);
  for (let i = 0; i < corners.length; i++) {
    const [cx, cy] = worldToScreen(...corners[i]);
    if (Math.abs(cx - sx) <= HANDLE_PX && Math.abs(cy - sy) <= HANDLE_PX) return i;
  }
  return null;
}
function hitZone(world) {
  for (let i = state.zones.length - 1; i >= 0; i--) if (zoneContains(state.zones[i], world)) return i;
  return null;
}
function hitRoom(world) {
  const room = state.map.map.rooms.find((r) => pointInPolygon(world, r.polygon));
  return room ? room.id : null;
}

// ----------------------------------------------------------------------------- pointer handling
function pointerPos(event) {
  const rect = canvas.getBoundingClientRect();
  return [event.clientX - rect.left, event.clientY - rect.top];
}

canvas.addEventListener("pointerdown", (event) => {
  if (!state.map || event.button !== 0) return;
  canvas.focus();
  canvas.setPointerCapture(event.pointerId);
  const [sx, sy] = pointerPos(event);
  const world = screenToWorld(sx, sy);

  if (state.tool === "select") {
    const handle = hitHandle(sx, sy);
    if (handle !== null) {
      const z = state.zones[state.selectedZone];
      const anchor = zoneCorners(z)[(handle + 2) % 4]; // opposite corner stays put
      state.drag = { mode: "resize", anchor, index: state.selectedZone, start: world };
      return;
    }
    const zoneIndex = hitZone(world);
    if (zoneIndex !== null) {
      state.selectedZone = zoneIndex;
      state.selectedRoom = null;
      state.drag = { mode: "move", index: zoneIndex, start: world, origin: { ...state.zones[zoneIndex] }, moved: false };
      renderSidebar();
      draw();
      return;
    }
  } else if (state.tool === "nogo" || state.tool === "nomop") {
    state.drag = { mode: "draw", zone: { kind: state.tool, x0: world[0], y0: world[1], x1: world[0], y1: world[1] } };
    return;
  } else if (state.tool === "split") {
    const room = hitRoom(world);
    if (room) {
      state.drag = { mode: "splitline", room, start: world, end: null };
      return;
    }
  }
  state.drag = { mode: "pan", sx, sy, ox: state.view.ox, oy: state.view.oy, moved: false, world };
  canvas.classList.add("grabbing");
});

canvas.addEventListener("pointermove", (event) => {
  if (!state.map) return;
  const [sx, sy] = pointerPos(event);
  const world = screenToWorld(sx, sy);
  const d = state.drag;
  if (!d) {
    const hover = state.tool === "select" || state.tool === "merge" || state.tool === "split" ? hitRoom(world) : null;
    if (hover !== state.hoverRoom) {
      state.hoverRoom = hover;
      draw();
    }
    canvas.style.cursor = state.tool === "select" && hitHandle(sx, sy) !== null ? "nwse-resize" : "";
    return;
  }
  if (d.mode === "pan") {
    state.view.ox = d.ox + (sx - d.sx);
    state.view.oy = d.oy + (sy - d.sy);
    if (Math.abs(sx - d.sx) + Math.abs(sy - d.sy) > 3) d.moved = true;
  } else if (d.mode === "draw") {
    d.zone.x1 = world[0];
    d.zone.y1 = world[1];
  } else if (d.mode === "splitline") {
    d.rawEnd = world;
    d.end = event.shiftKey ? snapAxis(d.start, world) : world;
  } else if (d.mode === "move") {
    const dx = world[0] - d.start[0];
    const dy = world[1] - d.start[1];
    if (Math.abs(dx) + Math.abs(dy) > 0.02) d.moved = true;
    const z = state.zones[d.index];
    z.x0 = d.origin.x0 + dx;
    z.x1 = d.origin.x1 + dx;
    z.y0 = d.origin.y0 + dy;
    z.y1 = d.origin.y1 + dy;
  } else if (d.mode === "resize") {
    const z = state.zones[d.index];
    Object.assign(z, normalise({ kind: z.kind, x0: d.anchor[0], y0: d.anchor[1], x1: world[0], y1: world[1] }));
  }
  draw();
});

function endDrag(event) {
  const d = state.drag;
  if (!d) return;
  state.drag = null;
  canvas.classList.remove("grabbing");
  if (d.mode === "pan") {
    if (!d.moved) {
      const room = hitRoom(d.world);
      if (state.tool === "select") {
        selectRoom(room);
        state.selectedZone = null;
      } else if (state.tool === "merge" && room) {
        if (state.mergeSelection.has(room)) state.mergeSelection.delete(room);
        else state.mergeSelection.add(room);
      }
    }
  } else if (d.mode === "draw") {
    const z = normalise(d.zone);
    if (z.x1 - z.x0 >= MIN_ZONE_M && z.y1 - z.y0 >= MIN_ZONE_M) {
      state.zones.push(z);
      state.selectedZone = state.zones.length - 1;
      markDirty();
    }
  } else if (d.mode === "splitline") {
    const length = d.end ? Math.hypot(d.end[0] - d.start[0], d.end[1] - d.start[1]) : 0;
    if (length < MIN_SPLIT_M) {
      state.splitRoom = d.room; // a click just picks the room
    } else {
      state.splitRoom = d.room;
      splitRoom(d.room, d.start, d.end);
    }
  } else if (d.mode === "move" || d.mode === "resize") {
    if (d.mode === "resize" || d.moved) markDirty();
  }
  renderSidebar();
  draw();
  if (event && event.pointerId !== undefined && canvas.hasPointerCapture(event.pointerId)) {
    canvas.releasePointerCapture(event.pointerId);
  }
}
canvas.addEventListener("pointerup", endDrag);
canvas.addEventListener("pointercancel", endDrag);

canvas.addEventListener("wheel", (event) => {
  if (!state.map) return;
  event.preventDefault();
  const [sx, sy] = pointerPos(event);
  const factor = Math.exp(-event.deltaY * 0.0015);
  const next = Math.min(Math.max(state.view.scale * factor, 0.3), 40);
  const ratio = next / state.view.scale;
  state.view.ox = sx - (sx - state.view.ox) * ratio;
  state.view.oy = sy - (sy - state.view.oy) * ratio;
  state.view.scale = next;
  draw();
}, { passive: false });

// Pressing or releasing Shift mid-drag re-snaps the split line without needing mouse movement.
function onShiftChange(event) {
  const d = state.drag;
  if (event.key !== "Shift" || !d || d.mode !== "splitline" || !d.rawEnd) return;
  d.end = event.type === "keydown" ? snapAxis(d.start, d.rawEnd) : d.rawEnd;
  draw();
}
window.addEventListener("keydown", onShiftChange);
window.addEventListener("keyup", onShiftChange);

canvas.addEventListener("dblclick", () => {
  if (state.selectedRoom) el("rename-input").focus();
});

canvas.addEventListener("keydown", (event) => {
  if ((event.key === "Delete" || event.key === "Backspace") && state.selectedZone !== null) {
    event.preventDefault();
    state.zones.splice(state.selectedZone, 1);
    state.selectedZone = null;
    markDirty();
    renderSidebar();
    draw();
  } else if (event.key === "Escape") {
    state.selectedZone = null;
    selectRoom(null);
    setTool("select");
    draw();
  }
});

// ----------------------------------------------------------------------------- sidebar and tools
function selectRoom(roomId) {
  state.selectedRoom = roomId;
  const form = el("rename-form");
  if (roomId) {
    const room = state.map.map.rooms.find((r) => r.id === roomId);
    form.hidden = false;
    el("rename-target").textContent = `${room.name} (${room.id})`;
    el("rename-input").value = room.name;
  } else {
    form.hidden = true;
  }
  renderSidebar();
  draw();
}

function renderSidebar() {
  if (!state.map) return;
  const rooms = el("room-list");
  rooms.replaceChildren();
  for (const room of state.map.map.rooms) {
    const li = document.createElement("li");
    const picked =
      room.id === state.selectedRoom || state.mergeSelection.has(room.id) || room.id === state.splitRoom;
    li.className = picked ? "selected" : "";
    const swatch = document.createElement("span");
    swatch.className = "swatch";
    swatch.style.background = room.color;
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = room.name;
    const id = document.createElement("span");
    id.className = "id";
    id.textContent = room.id.replace("ROOM_", "#");
    li.append(swatch, name, id);
    li.addEventListener("click", () => {
      if (state.tool === "merge") {
        if (state.mergeSelection.has(room.id)) state.mergeSelection.delete(room.id);
        else state.mergeSelection.add(room.id);
        renderSidebar();
        draw();
      } else if (state.tool === "split") {
        state.splitRoom = room.id;
        renderSidebar();
        draw();
      } else {
        state.selectedZone = null;
        selectRoom(room.id);
        el("rename-input").focus();
      }
    });
    rooms.append(li);
  }
  el("merge-box").hidden = state.tool !== "merge";
  el("merge-count").textContent = String(state.mergeSelection.size);
  el("btn-merge").disabled = state.mergeSelection.size < 2;
  el("split-box").hidden = state.tool !== "split";

  const zones = el("zone-list");
  zones.replaceChildren();
  state.zones.forEach((z, index) => {
    const li = document.createElement("li");
    li.className = index === state.selectedZone ? "selected" : "";
    const swatch = document.createElement("span");
    swatch.className = "swatch";
    swatch.style.background = ZONE_STYLE[z.kind].stroke;
    const name = document.createElement("span");
    name.className = "name";
    name.textContent = `${ZONE_STYLE[z.kind].label} ${(z.x1 - z.x0).toFixed(1)} × ${(z.y1 - z.y0).toFixed(1)} m`;
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "danger";
    btn.textContent = "Delete";
    btn.addEventListener("click", (event) => {
      event.stopPropagation();
      state.zones.splice(index, 1);
      state.selectedZone = null;
      markDirty();
      renderSidebar();
      draw();
    });
    li.append(swatch, name, btn);
    li.addEventListener("click", () => {
      state.selectedZone = index;
      selectRoom(null);
    });
    zones.append(li);
  });
  if (!state.zones.length) {
    const li = document.createElement("li");
    li.className = "muted";
    li.textContent = "no zones";
    zones.append(li);
  }
}

function setTool(tool) {
  state.tool = tool;
  document.querySelectorAll("button.tool").forEach((b) => b.classList.toggle("active", b.dataset.tool === tool));
  canvas.classList.toggle("tool-zone", tool !== "select");
  el("hint").textContent = HINTS[tool] || "";
  if (tool !== "select") selectRoom(null);
  if (tool !== "merge") state.mergeSelection.clear();
  if (tool !== "split") state.splitRoom = null;
  renderSidebar();
  draw();
}

function markDirty() {
  state.dirty = true;
  updateButtons();
}

function updateButtons() {
  el("btn-save-zones").disabled = !state.dirty;
  el("btn-discard").disabled = !state.dirty;
  el("dirty-flag").hidden = !state.dirty;
}

let statusTimer = null;
function notify(message, kind = "") {
  const status = el("status");
  status.textContent = message;
  status.className = `show ${kind}`;
  clearTimeout(statusTimer);
  if (kind !== "error") statusTimer = setTimeout(() => (status.className = ""), 4000);
}

function setBusy(busy) {
  document.querySelectorAll("button").forEach((b) => (b.disabled = busy ? true : b.disabled));
  if (!busy) {
    document.querySelectorAll("button").forEach((b) => (b.disabled = false));
    updateButtons();
    renderSidebar();
  }
}

// ----------------------------------------------------------------------------- writes
async function withWrite(label, fn) {
  setBusy(true);
  notify(`${label}…`);
  try {
    await fn();
    notify(`${label} done`, "ok");
    loadBackups();
  } catch (error) {
    if (error.status === 409 && error.state) {
      applyState(error.state, { keepZones: true });
      await loadGrid();
      draw();
      notify("The map changed in the cloud since you loaded it. Reloaded; check your edits and try again.", "warn");
    } else {
      notify(error.message, "error");
    }
  } finally {
    setBusy(false);
  }
}

async function applyWritten(next, { keepZones = false } = {}) {
  applyState(next, { keepZones });
  await loadGrid();
  draw();
}

el("rename-form").addEventListener("submit", (event) => {
  event.preventDefault();
  const roomId = state.selectedRoom;
  const name = el("rename-input").value.trim();
  if (!roomId || !name) return;
  withWrite(`Renaming ${roomId}`, async () => {
    const next = await request("POST", `api/map/rooms/${encodeURIComponent(roomId)}/name`, {
      name,
      version: state.map.version,
    });
    await applyWritten(next, { keepZones: state.dirty });
    selectRoom(roomId);
  });
});

el("btn-save-zones").addEventListener("click", () => {
  withWrite("Saving zones", async () => {
    const zones = state.zones.map((z) => ({ kind: z.kind, polygon: zoneCorners(normalise(z)) }));
    const next = await request("PUT", "api/map/zones", { zones, version: state.map.version });
    await applyWritten(next);
  });
});

el("btn-discard").addEventListener("click", () => {
  applyState(state.map);
  draw();
});

el("btn-merge").addEventListener("click", () => {
  const ids = [...state.mergeSelection];
  if (ids.length < 2) return;
  const names = ids.map((id) => state.map.map.rooms.find((r) => r.id === id).name).join(", ");
  if (!window.confirm(`Merge ${names} into one room? This can only be undone by splitting again.`)) return;
  withWrite("Merging rooms", async () => {
    const next = await request("POST", "api/map/rooms/merge", { room_ids: ids, version: state.map.version });
    state.mergeSelection.clear();
    await applyWritten(next, { keepZones: state.dirty });
  });
});

el("btn-merge-all").addEventListener("click", () => {
  const count = state.map.map.rooms.length;
  if (count < 2) return notify("There is only one room", "warn");
  if (!window.confirm(`Merge all ${count} rooms into a single room? You can then cut it up with the split tool. The current rooms are backed up first and can be restored from the Backups list.`)) return;
  withWrite("Merging all rooms", async () => {
    const next = await request("POST", "api/map/rooms/merge-all", { version: state.map.version });
    state.mergeSelection.clear();
    await applyWritten(next, { keepZones: state.dirty });
  });
});

function splitRoom(roomId, start, end) {
  const room = state.map.map.rooms.find((r) => r.id === roomId);
  if (!window.confirm(`Split ${room.name} along the line you drew? The robot computes the new outline.`)) {
    draw();
    return;
  }
  withWrite(`Splitting ${room.name}`, async () => {
    const next = await request("POST", `api/map/rooms/${encodeURIComponent(roomId)}/split`, {
      a: start,
      b: end,
      version: state.map.version,
    });
    state.splitRoom = null;
    await applyWritten(next, { keepZones: state.dirty });
  });
}

el("btn-rotate").addEventListener("click", () => {
  const degrees = ((meta().rotation_deg || 0) + 90) % 360;
  withWrite(`Rotating map to ${degrees}°`, async () => {
    const next = await request("POST", "api/map/rotate", { degrees, version: state.map.version });
    await applyWritten(next, { keepZones: state.dirty });
    fit();
  });
});

function restoreBackup(backup) {
  if (!window.confirm(`Push the ${backup.kind} backup from ${new Date(backup.created_at * 1000).toLocaleString()} back to the robot?`)) return;
  withWrite("Restoring backup", async () => {
    const next = await request("POST", `api/backups/${encodeURIComponent(backup.id)}/restore`, { version: state.map.version });
    await applyWritten(next);
  });
}

// ----------------------------------------------------------------------------- wiring
document.querySelectorAll("button.tool").forEach((b) => b.addEventListener("click", () => setTool(b.dataset.tool)));
el("btn-fit").addEventListener("click", fit);
el("chk-path").addEventListener("change", (e) => {
  state.showPath = e.target.checked;
  draw();
});
el("chk-labels").addEventListener("change", (e) => {
  state.showLabels = e.target.checked;
  draw();
});
el("btn-refresh").addEventListener("click", async () => {
  if (state.dirty && !window.confirm("Discard unsaved zone changes and reload?")) return;
  setBusy(true);
  try {
    await loadAll({ refresh: true });
    await loadDevice();
    notify("Reloaded", "ok");
  } catch (error) {
    notify(error.message, "error");
  } finally {
    setBusy(false);
  }
});
window.addEventListener("beforeunload", (event) => {
  if (state.dirty) {
    event.preventDefault();
    event.returnValue = "";
  }
});
window.addEventListener("resize", resizeCanvas);

(async function init() {
  resizeCanvas();
  el("hint").textContent = HINTS.select;
  try {
    await loadAll();
    await loadDevice();
    await loadBackups();
    resizeCanvas();
    fit();
  } catch (error) {
    notify(`Could not load the map: ${error.message}`, "error");
    el("device-status").textContent = error.message;
  }
})();
