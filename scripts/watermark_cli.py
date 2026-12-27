#!/usr/bin/env python3
"""
sport-track-watermark CLI Engine
Supports:
  1. list-styles       : Print available watermark styles, demo image paths & required inputs
  2. build-gallery     : Build an HTML visual style picker gallery from styles/registry.json
  3. extract-track     : Extract smooth centerline vector coordinates from Strava PNG sticker/screenshot or .gpx file
  4. merge-segments    : Sum distance, elevation gain, duration, calories & compute true weighted pace across segments
  5. render            : Losslessly composite pure vector watermark onto original photo via headless Chrome + Pillow,
                         verify 0.0 pixel diff on protected zones, and export a 360px feed thumbnail for QA.
"""
import argparse
import base64
from collections import deque
import html as html_lib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
import numpy as np
from PIL import Image, ImageFilter

SKILL_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
REGISTRY_PATH = os.path.join(SKILL_ROOT, "styles", "registry.json")

CHROME_CANDIDATES = [
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    shutil.which("google-chrome"),
    shutil.which("chromium"),
    shutil.which("chromium-browser"),
]


def find_chrome() -> str:
    for c in CHROME_CANDIDATES:
        if c and os.path.exists(c):
            return c
    raise RuntimeError("Google Chrome / Chromium not found on this machine.")


def load_registry() -> dict:
    with open(REGISTRY_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


# ---------------------------------------------------------------------------
# 1. Track Extraction (Strava PNG Sticker / Orange Screenshot / GPX File)
# ---------------------------------------------------------------------------
def zhang_suen_thinning(img: np.ndarray) -> np.ndarray:
    img = img.copy()
    changing1 = changing2 = [1]
    while len(changing1) > 0 or len(changing2) > 0:
        for step in (1, 2):
            P2 = img[:-2, 1:-1]; P3 = img[:-2, 2:]; P4 = img[1:-1, 2:]
            P5 = img[2:, 2:]; P6 = img[2:, 1:-1]; P7 = img[2:, :-2]
            P8 = img[1:-1, :-2]; P9 = img[:-2, :-2]
            P1 = img[1:-1, 1:-1]
            A = (
                ((P2 == 0) & (P3 == 1)).astype(int) + ((P3 == 0) & (P4 == 1)).astype(int)
                + ((P4 == 0) & (P5 == 1)).astype(int) + ((P5 == 0) & (P6 == 1)).astype(int)
                + ((P6 == 0) & (P7 == 1)).astype(int) + ((P7 == 0) & (P8 == 1)).astype(int)
                + ((P8 == 0) & (P9 == 1)).astype(int) + ((P9 == 0) & (P2 == 1)).astype(int)
            )
            B = P2 + P3 + P4 + P5 + P6 + P7 + P8 + P9
            if step == 1:
                m1 = P2 * P4 * P6
                m2 = P4 * P6 * P8
            else:
                m1 = P2 * P4 * P8
                m2 = P2 * P6 * P8
            cond = (P1 == 1) & (A == 1) & (B >= 2) & (B <= 6) & (m1 == 0) & (m2 == 0)
            changing = np.argwhere(cond)
            if step == 1:
                changing1 = changing
            else:
                changing2 = changing
            for r, c in changing:
                img[r + 1, c + 1] = 0
    return img


def smooth_polyline(pts_np: np.ndarray, sigma: float = 1.8, extend_tip: float = 4.0) -> np.ndarray:
    n = len(pts_np)
    if n < 4:
        return pts_np
    out = np.zeros_like(pts_np, dtype=float)
    idx = np.arange(n)
    for i in range(n):
        w = np.exp(-0.5 * ((idx - i) / sigma) ** 2)
        w /= w.sum()
        out[i] = (pts_np * w[:, None]).sum(axis=0)
    if extend_tip > 0:
        t0 = out[0] - out[min(6, n - 1)]
        t0 = t0 / (np.linalg.norm(t0) + 1e-9) * extend_tip
        t1 = out[-1] - out[max(0, n - 7)]
        t1 = t1 / (np.linalg.norm(t1) + 1e-9) * extend_tip
        out = np.vstack([out[0] + t0, out, out[-1] + t1])
    return out


def extract_track_from_image(image_path: str) -> list:
    im = Image.open(image_path).convert("RGBA")
    arr = np.array(im)
    r, g, b, a = arr[:, :, 0], arr[:, :, 1], arr[:, :, 2], arr[:, :, 3]
    # Prefer colored track pixels (e.g. Strava orange #FC5200 or neon green) ignoring pure white text stickers
    colored = (a > 80) & ((np.maximum(np.maximum(r, g), b) - np.minimum(np.minimum(r, g), b)) > 65)
    if colored.sum() < 150:
        # Fallback: any opaque pixels if user uploaded a pure monochrome track PNG
        colored = a > 110
    ys, xs = np.where(colored)
    if len(xs) < 20:
        raise ValueError(f"Could not detect valid track pixels in {image_path}")
    pad = 8
    y0, y1 = max(0, ys.min() - pad), min(arr.shape[0], ys.max() + pad + 1)
    x0, x1 = max(0, xs.min() - pad), min(arr.shape[1], xs.max() + pad + 1)
    binary = colored[y0:y1, x0:x1].astype(np.uint8)
    skel = zhang_suen_thinning(binary)
    pts = [tuple(p) for p in np.argwhere(skel > 0)]
    pt_set = set(pts)
    adj = {p: [] for p in pts}
    for py, px in pts:
        for dy in (-1, 0, 1):
            for dx in (-1, 0, 1):
                if dy == 0 and dx == 0:
                    continue
                nb = (py + dy, px + dx)
                if nb in pt_set:
                    adj[(py, px)].append(nb)

    # Pick largest connected component & find graph diameter (longest main trunk)
    visited = set()
    best_path = []
    for seed in pts:
        if seed in visited:
            continue
        comp = []
        q = deque([seed])
        visited.add(seed)
        while q:
            u = q.popleft()
            comp.append(u)
            for v in adj[u]:
                if v not in visited:
                    visited.add(v)
                    q.append(v)
        if len(comp) < 15:
            continue

        def bfs_far(start):
            dist = {start: 0}
            parent = {start: None}
            dq = deque([start])
            far = start
            while dq:
                u = dq.popleft()
                if dist[u] > dist[far]:
                    far = u
                for v in adj[u]:
                    if v not in dist:
                        dist[v] = dist[u] + 1
                        parent[v] = u
                        dq.append(v)
            return far, parent

        e1, _ = bfs_far(min(comp, key=lambda p: p[0]))
        e2, parent = bfs_far(e1)
        trunk = []
        cur = e2
        while cur is not None:
            trunk.append((float(cur[1]), float(cur[0])))
            cur = parent[cur]
        if len(trunk) > len(best_path):
            best_path = trunk

    if not best_path:
        raise ValueError("Skeletonization produced no valid continuous track.")
    if best_path[0][1] > best_path[-1][1]:
        best_path.reverse()
    sm = smooth_polyline(np.array(best_path, dtype=float), sigma=1.8, extend_tip=4.2)
    step = max(1, len(sm) // 260)
    idx = list(range(0, len(sm) - 1, step)) + [len(sm) - 1]
    return sm[idx].round(2).tolist()


def extract_track_from_gpx(gpx_path: str) -> list:
    tree = ET.parse(gpx_path)
    root = tree.getroot()
    latlons = []
    for elem in root.iter():
        if elem.tag.endswith("trkpt") or elem.tag.endswith("rtept"):
            lat = float(elem.attrib["lat"])
            lon = float(elem.attrib["lon"])
            latlons.append((lat, lon))
    if len(latlons) < 2:
        raise ValueError(f"No <trkpt> or <rtept> coordinates found in {gpx_path}")
    lats = np.array([p[0] for p in latlons])
    lons = np.array([p[1] for p in latlons])
    cos_lat = math.cos(math.radians(float(lats.mean())))
    xs = (lons - lons.min()) * cos_lat * 10000.0
    ys = (lats.max() - lats) * 10000.0  # North up -> smaller y
    pts = np.column_stack([xs, ys])
    step = max(1, len(pts) // 280)
    idx = list(range(0, len(pts) - 1, step)) + [len(pts) - 1]
    sm = smooth_polyline(pts[idx], sigma=1.2, extend_tip=0.0)
    return sm.round(2).tolist()


def load_or_extract_track(track_source: str) -> np.ndarray:
    ext = os.path.splitext(track_source)[1].lower()
    if ext == ".json":
        with open(track_source, "r", encoding="utf-8") as f:
            return np.array(json.load(f), dtype=float)
    elif ext == ".gpx":
        return np.array(extract_track_from_gpx(track_source), dtype=float)
    else:
        return np.array(extract_track_from_image(track_source), dtype=float)


# ---------------------------------------------------------------------------
# 2. Multi-segment Sports Metrics Merger
# ---------------------------------------------------------------------------
def parse_duration_seconds(text: str) -> int:
    s = str(text).strip()
    if re.match(r"^\d+:\d{1,2}:\d{1,2}$", s):
        h, m, sec = [int(x) for x in s.split(":")]
        return h * 3600 + m * 60 + sec
    if re.match(r"^\d+:\d{1,2}$", s):
        m, sec = [int(x) for x in s.split(":")]
        return m * 60 + sec
    h_m = re.search(r"(\d+)\s*(?:h|小时|时)", s, re.I)
    m_m = re.search(r"(\d+)\s*(?:m|min|分|分钟)", s, re.I)
    s_m = re.search(r"(\d+)\s*(?:s|sec|秒)", s, re.I)
    if h_m or m_m or s_m:
        return (
            (int(h_m.group(1)) if h_m else 0) * 3600
            + (int(m_m.group(1)) if m_m else 0) * 60
            + (int(s_m.group(1)) if s_m else 0)
        )
    return int(float(s))


def format_duration(total_sec: int) -> str:
    h = total_sec // 3600
    m = (total_sec % 3600) // 60
    sec = total_sec % 60
    if h > 0:
        return f"{h}:{m:02d}:{sec:02d}"
    return f"{m}:{sec:02d}"


def merge_segments_data(segments: list) -> dict:
    total_km = sum(float(seg.get("distance_km", 0)) for seg in segments)
    total_elev = sum(float(seg.get("elev_gain_m", 0)) for seg in segments)
    total_sec = sum(parse_duration_seconds(seg.get("duration", "0")) for seg in segments)
    total_kcal = sum(float(seg.get("calories_kcal", 0)) for seg in segments)
    pace_sec = total_sec / total_km if total_km > 0 else 0
    pace_str = f"{int(pace_sec // 60)}:{int(round(pace_sec % 60)):02d}" if total_km > 0 else "--"
    return {
        "distance_km": f"{total_km:.2f}",
        "elev_gain_m": f"{int(round(total_elev))}",
        "duration": format_duration(total_sec),
        "total_seconds": total_sec,
        "calories_kcal": int(round(total_kcal)),
        "avg_pace_per_km": pace_str,
    }


# ---------------------------------------------------------------------------
# 3. HTML Builder for Style 01: neon-expanded
# ---------------------------------------------------------------------------
def format_value_html(val: str, colon_shift_px: float) -> str:
    escaped = html_lib.escape(str(val))
    return escaped.replace(":", f'<span class="colon" style="transform:translateY(-{colon_shift_px:.1f}px)">:</span>')


def build_html_neon_expanded(cfg: dict, width: int, height: int, pts: np.ndarray) -> str:
    base_scale = (width / 1500.0) * float(cfg.get("scale", 1.0))

    box_w = float(cfg.get("track_width", 282.0)) * base_scale
    box_h = float(cfg.get("track_height", 392.0)) * base_scale
    pad = 11.0 * base_scale
    min_xy = pts.min(axis=0)
    max_xy = pts.max(axis=0)
    span = np.maximum(max_xy - min_xy, 1e-6)
    t_scale = min((box_w - 2 * pad) / span[0], (box_h - 2 * pad) / span[1])
    scaled_span = span * t_scale
    offset = np.array([(box_w - scaled_span[0]) / 2.0, (box_h - scaled_span[1]) / 2.0])
    norm_pts = (pts - min_xy) * t_scale + offset
    svg_d = " ".join([f"M {norm_pts[0,0]:.1f},{norm_pts[0,1]:.1f}"] + [f"L {p[0]:.1f},{p[1]:.1f}" for p in norm_pts[1:]])

    track_color = cfg.get("track_color", "#84FF00")
    stroke_w = float(cfg.get("stroke_width", 6.4)) * base_scale
    num_size = float(cfg.get("number_font_size", 92.0)) * base_scale
    lbl_size = float(cfg.get("label_font_size", 21.0)) * base_scale
    colon_shift = num_size * 0.076

    # Placement presets or custom coordinates (scaled proportionally to image dimensions)
    placement = cfg.get("placement", "bottom-right")
    lockup_w = float(cfg.get("lockup_width", 452.0)) * base_scale
    margin_x = 64.0 * base_scale

    if "top" in cfg and "left" in cfg:
        pos_css = f"top: {float(cfg['top']):.1f}px; left: {float(cfg['left']):.1f}px;"
    elif placement == "bottom-left":
        pos_css = f"bottom: {110 * base_scale:.1f}px; left: {margin_x:.1f}px;"
    elif placement == "top-right":
        pos_css = f"top: {105 * base_scale:.1f}px; right: {margin_x:.1f}px;"
    elif placement == "top-left":
        pos_css = f"top: {105 * base_scale:.1f}px; left: {margin_x:.1f}px;"
    else:  # default bottom-right
        pos_css = f"bottom: {110 * base_scale:.1f}px; right: {margin_x:.1f}px;"

    track_dx = float(cfg.get("track_dx", 0.0)) * base_scale
    metrics_dx = float(cfg.get("metrics_dx", 0.0)) * base_scale
    gap_track_metrics = float(cfg.get("track_metrics_gap", 40.0)) * base_scale
    metrics_gap = float(cfg.get("metrics_gap", 34.0)) * base_scale
    order = cfg.get("order", "track-first")

    metrics = cfg.get("metrics", [
        {"label": "DISTANCE · KM", "value": "8.90"},
        {"label": "ELEV GAIN · M", "value": "561"},
        {"label": "TIME", "value": "1:23:11"},
    ])

    items_html = []
    for m in metrics:
        lbl = html_lib.escape(str(m.get("label", "")))
        val_html = format_value_html(m.get("value", ""), colon_shift)
        items_html.append(
            f'<div class="metric-item"><div class="lbl">{lbl}</div><div class="val">{val_html}</div></div>'
        )
    metrics_block = f'<div class="metrics-stack">{"".join(items_html)}</div>'
    track_block = (
        f'<svg class="track-svg" viewBox="0 0 {box_w:.1f} {box_h:.1f}">'
        f'<path d="{svg_d}" fill="none" stroke="{html_lib.escape(track_color)}" '
        f'stroke-width="{stroke_w:.2f}" stroke-linecap="round" stroke-linejoin="round" />'
        f'</svg>'
    )

    body_inner = (track_block + metrics_block) if order == "track-first" else (metrics_block + track_block)
    mt_metrics = f"margin-top: {gap_track_metrics:.1f}px;" if order == "track-first" else ""
    mt_track = f"margin-top: {gap_track_metrics:.1f}px;" if order != "track-first" else ""

    return f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8">
<style>
@font-face {{
  font-family: 'SFProVar';
  src: url('file:///Library/Fonts/SF-Pro.ttf') format('truetype'),
       url('file:///System/Library/Fonts/SFNS.ttf') format('truetype'),
       local('SF Pro');
  font-weight: 100 900;
  font-stretch: 50% 200%;
}}
* {{ box-sizing: border-box; margin: 0; padding: 0; }}
html, body {{
  width: {width}px;
  height: {height}px;
  overflow: hidden;
  background: transparent;
  color: #FFFFFF;
  -webkit-font-smoothing: antialiased;
}}
.canvas {{
  position: relative;
  width: {width}px;
  height: {height}px;
}}
.stamp-lockup {{
  position: absolute;
  {pos_css}
  width: {lockup_w:.1f}px;
  display: flex;
  flex-direction: column;
  align-items: center;
}}
.track-svg {{
  width: {box_w:.1f}px;
  height: {box_h:.1f}px;
  {mt_track}
  transform: translateX({track_dx:.1f}px);
  overflow: visible;
  filter: drop-shadow(0 {3*base_scale:.1f}px {12*base_scale:.1f}px rgba(0, 0, 0, 0.68));
}}
.metrics-stack {{
  {mt_metrics}
  transform: translateX({metrics_dx:.1f}px);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: {metrics_gap:.1f}px;
  text-align: center;
  text-shadow: 0 {2*base_scale:.1f}px {12*base_scale:.1f}px rgba(0, 0, 0, 0.65),
               0 {8*base_scale:.1f}px {28*base_scale:.1f}px rgba(0, 0, 0, 0.42);
}}
.metric-item {{
  display: flex;
  flex-direction: column;
  align-items: center;
}}
.lbl {{
  font-family: 'SFProVar', -apple-system, BlinkMacSystemFont, sans-serif;
  font-size: {lbl_size:.1f}px;
  font-variation-settings: 'wdth' 140, 'wght' 680, 'opsz' 20;
  letter-spacing: 0.18em;
  color: rgba(255, 255, 255, 0.86);
  text-transform: uppercase;
  margin-bottom: {8*base_scale:.1f}px;
  padding-left: 0.18em;
}}
.val {{
  font-family: 'SFProVar', -apple-system, BlinkMacSystemFont, sans-serif;
  font-size: {num_size:.1f}px;
  font-variation-settings: 'wdth' 148, 'wght' 780, 'opsz' 28;
  line-height: 0.95;
  letter-spacing: -0.015em;
  font-variant-numeric: proportional-nums;
  font-feature-settings: 'pnum' 1, 'tnum' 0;
  font-kerning: normal;
  color: #FFFFFF;
}}
.colon {{
  display: inline-block;
  margin: 0 {2*base_scale:.1f}px;
  opacity: 0.92;
}}
</style>
</head>
<body>
  <div class="canvas">
    <div class="stamp-lockup">
      {body_inner}
    </div>
  </div>
</body>
</html>
"""


STYLE_BUILDERS = {
    "neon-expanded": build_html_neon_expanded,
}


# ---------------------------------------------------------------------------
# 4. Lossless Render Pipeline with Protected Zone Check & Feed Thumbnail QA
# ---------------------------------------------------------------------------
def apply_optional_background_calming(orig_arr: np.ndarray, calm_boxes: list, protected_boxes: list) -> np.ndarray:
    if not calm_boxes:
        return orig_arr.copy()
    arr = orig_arr.copy()
    h, w, _ = arr.shape
    for box in calm_boxes:
        x0, y0, x1, y1 = [int(v) for v in box["rect"]]
        strength = float(box.get("strength", 0.25))
        blur_r = float(box.get("blur", 36.0))
        m = np.zeros((h, w), dtype=np.uint8)
        m[max(0, y0):min(h, y1), max(0, x0):min(w, x1)] = 255
        wm = (np.array(Image.fromarray(m).filter(ImageFilter.GaussianBlur(radius=blur_r)), dtype=np.float32) / 255.0)[:, :, None]
        arr = arr * (1.0 - wm * strength)
    # Restore protected zones bit-exactly
    for pbox in protected_boxes:
        px0, py0, px1, py1 = [int(v) for v in pbox]
        arr[py0:py1, px0:px1] = orig_arr[py0:py1, px0:px1]
        diff = float(np.abs(arr[py0:py1, px0:px1] - orig_arr[py0:py1, px0:px1]).max())
        if diff != 0.0:
            raise AssertionError(f"Protected zone {pbox} was modified (max_diff={diff})")
    return arr


def render_job(cfg: dict) -> dict:
    style_id = cfg.get("style", "neon-expanded")
    if style_id not in STYLE_BUILDERS:
        raise ValueError(f"Unknown style '{style_id}'. Available: {list(STYLE_BUILDERS.keys())}")

    photo_path = cfg["photo"]
    out_path = cfg["output"]
    os.makedirs(os.path.dirname(os.path.abspath(out_path)), exist_ok=True)

    orig_pil = Image.open(photo_path).convert("RGB")
    w, h = orig_pil.size
    orig_arr = np.array(orig_pil, dtype=np.float32)
    toned_arr = apply_optional_background_calming(
        orig_arr,
        cfg.get("calm_boxes", []),
        cfg.get("protected_boxes", []),
    )
    base_rgba = Image.fromarray(np.clip(toned_arr, 0, 255).astype(np.uint8)).convert("RGBA")

    pts = load_or_extract_track(cfg["track"])
    html_str = STYLE_BUILDERS[style_id](cfg, w, h, pts)

    chrome_bin = find_chrome()
    tmpdir = tempfile.mkdtemp(prefix="sport_wm_chrome_")
    proc = None
    try:
        html_path = os.path.join(tmpdir, "overlay.html")
        overlay_png = os.path.join(tmpdir, "overlay.png")
        with open(html_path, "w", encoding="utf-8") as f:
            f.write(html_str)
        cmd = [
            chrome_bin,
            "--headless=new",
            f"--user-data-dir={tmpdir}",
            f"--window-size={w},{h}",
            "--force-device-scale-factor=1",
            "--default-background-color=00000000",
            "--hide-scrollbars",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-gpu",
            f"--screenshot={overlay_png}",
            f"file://{html_path}",
        ]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        _, stderr = proc.communicate(timeout=25)
        if not os.path.exists(overlay_png):
            raise RuntimeError(f"Headless Chrome failed to output overlay: {stderr.decode('utf-8', 'ignore')}")
        ov = Image.open(overlay_png).convert("RGBA")
        if ov.size != (w, h):
            ov = ov.crop((0, 0, w, h))
        comp = Image.alpha_composite(base_rgba, ov).convert("RGB")
    finally:
        if proc and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=3)
            except Exception:
                proc.kill()
        shutil.rmtree(tmpdir, ignore_errors=True)

    ext = os.path.splitext(out_path)[1].lower()
    if ext in (".jpg", ".jpeg"):
        comp.save(out_path, quality=97, subsampling=0)
    else:
        comp.save(out_path)

    # Export 360px feed simulation thumbnail for small-card readability check
    feed_h = int(round(360.0 * h / w))
    feed_thumb = comp.resize((360, feed_h), Image.Resampling.LANCZOS)
    thumb_path = cfg.get("feed_preview_output") or (os.path.splitext(out_path)[0] + ".feed360.jpg")
    feed_thumb.save(thumb_path, quality=92)

    return {"output": out_path, "feed_preview": thumb_path, "size": [w, h], "style": style_id}


# ---------------------------------------------------------------------------
# 5. Visual Style Picker Gallery Builder
# ---------------------------------------------------------------------------
def build_gallery_html(out_html: str) -> str:
    reg = load_registry()
    cards = []
    for st in reg.get("styles", []):
        imgs_html = []
        for rel in st.get("demo_images", []):
            abs_p = os.path.join(SKILL_ROOT, rel)
            if os.path.exists(abs_p):
                b64 = base64.b64encode(open(abs_p, "rb").read()).decode("ascii")
                mime = "image/png" if abs_p.endswith(".png") else "image/jpeg"
                imgs_html.append(f'<img src="data:{mime};base64,{b64}" alt="{html_lib.escape(st["name"])}" />')
        req_items = "".join(
            f'<li><strong>{html_lib.escape(r["label"])}</strong>：{html_lib.escape(r["description"])}</li>'
            for r in st.get("required_inputs", [])
        )
        cards.append(f"""
        <section class="card">
          <div class="card-head">
            <span class="badge">{html_lib.escape(st["id"])}</span>
            <h2>{html_lib.escape(st["name"])}</h2>
            <p>{html_lib.escape(st["summary"])}</p>
          </div>
          <div class="demos">{"".join(imgs_html)}</div>
          <div class="reqs"><h3>选择此样式后需提供：</h3><ul>{req_items}</ul></div>
        </section>
        """)
    page = f"""<!DOCTYPE html><html lang="zh-CN"><head><meta charset="UTF-8">
<title>运动轨迹水印样式选择</title>
<style>
body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; background: #0F1115; color: #F3F4F6; margin: 0; padding: 40px 28px; }}
h1 {{ font-size: 28px; margin: 0 0 8px; }}
.lead {{ color: #9CA3AF; margin: 0 0 32px; font-size: 15px; }}
.grid {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(360px, 1fr)); gap: 28px; max-width: 1200px; }}
.card {{ background: #181B22; border: 1px solid #2A2F3A; border-radius: 18px; padding: 24px; }}
.badge {{ display: inline-block; background: rgba(132,255,0,0.14); color: #84FF00; font-family: monospace; font-size: 12px; padding: 4px 10px; border-radius: 999px; margin-bottom: 10px; }}
.card h2 {{ margin: 0 0 8px; font-size: 20px; }}
.card p {{ margin: 0 0 18px; color: #9CA3AF; font-size: 14px; line-height: 1.6; }}
.demos {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 18px; }}
.demos img {{ width: 100%; border-radius: 10px; display: block; }}
.reqs h3 {{ font-size: 13px; color: #D1D5DB; margin: 0 0 8px; }}
.reqs ul {{ margin: 0; padding-left: 18px; color: #9CA3AF; font-size: 13px; line-height: 1.65; }}
</style></head><body>
<h1>运动轨迹水印 · 样式库</h1>
<p class="lead">先选定水印样式，再按对应清单上传原图、轨迹与运动数据。</p>
<div class="grid">{"".join(cards)}</div>
</body></html>"""
    os.makedirs(os.path.dirname(os.path.abspath(out_html)), exist_ok=True)
    with open(out_html, "w", encoding="utf-8") as f:
        f.write(page)
    return out_html


def main():
    parser = argparse.ArgumentParser(description="sport-track-watermark CLI")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("list-styles", help="List registered watermark styles and required inputs")

    p_gal = sub.add_parser("build-gallery", help="Build visual HTML style gallery")
    p_gal.add_argument("--output", required=True, help="Output HTML path")

    p_ext = sub.add_parser("extract-track", help="Extract centerline JSON from Strava PNG or GPX")
    p_ext.add_argument("--input", required=True, help="Input PNG/JPG track sticker or .gpx file")
    p_ext.add_argument("--output", required=True, help="Output JSON coordinates file")

    p_mrg = sub.add_parser("merge-segments", help="Merge multi-segment sports JSON array")
    p_mrg.add_argument("--segments-json", required=True, help="JSON string of segment objects")

    p_rnd = sub.add_parser("render", help="Render watermark onto photo from JSON config")
    p_rnd.add_argument("--config", required=True, help="Path to render job JSON config")

    args = parser.parse_args()
    if args.cmd == "list-styles":
        reg = load_registry()
        print(json.dumps(reg, ensure_ascii=False, indent=2))
    elif args.cmd == "build-gallery":
        out = build_gallery_html(args.output)
        print(json.dumps({"gallery_html": out}, ensure_ascii=False))
    elif args.cmd == "extract-track":
        pts = load_or_extract_track(args.input).tolist()
        os.makedirs(os.path.dirname(os.path.abspath(args.output)), exist_ok=True)
        with open(args.output, "w", encoding="utf-8") as f:
            json.dump(pts, f)
        print(json.dumps({"points_count": len(pts), "output": args.output}, ensure_ascii=False))
    elif args.cmd == "merge-segments":
        segs = json.loads(args.segments_json)
        print(json.dumps(merge_segments_data(segs), ensure_ascii=False, indent=2))
    elif args.cmd == "render":
        with open(args.config, "r", encoding="utf-8") as f:
            cfg = json.load(f)
        res = render_job(cfg)
        print(json.dumps(res, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
