"""Leaflet map (via folium) with proportional symbols / choropleth, explicit missing & suppressed styles and a fixed legend."""
from __future__ import annotations
import json, math
import branca.colormap as bcm
import folium
from backend.config import GEO_DIR


def build_map(rows: list[dict], metric: str, selected: list[str]) -> folium.Map:
    m = folium.Map(location=[15.9, 79.7], zoom_start=6, tiles="OpenStreetMap", control_scale=True)
    key = {"cases": "new_cases", "rate": "incidence"}[metric]
    vals = [r[key] for r in rows if r["status"] == "ok" and r.get(key) is not None]
    vmin, vmax = (min(vals), max(vals)) if vals else (0, 1)
    if vmin == vmax:
        vmax = vmin + 1
    cmap = bcm.LinearColormap(["#E0F2F1", "#087E8B", "#11243B"], vmin=vmin, vmax=vmax,
                              caption="Reported incidence per 100,000 (colour)" if metric == "rate" else "Reported cases")
    geo_file = GEO_DIR / "districts.geojson"
    by_code = {r["geography_code"]: r for r in rows}
    if geo_file.exists():   # optional real boundaries: features need property 'geography_code'
        def style(f):
            r = by_code.get(f["properties"].get("geography_code"))
            if not r or r["status"] != "ok" or r.get(key) is None:
                return {"fillColor": "#CBD5E1", "color": "#64748B", "weight": 1, "dashArray": "4 3", "fillOpacity": 0.35}
            return {"fillColor": cmap(r[key]), "color": "#334155", "weight": 1, "fillOpacity": 0.75}
        folium.GeoJson(json.loads(geo_file.read_text()), style_function=style).add_to(m)
    max_cases = max([r["new_cases"] for r in rows if r.get("new_cases")] or [1])
    for r in rows:
        if r.get("lat") is None:
            continue
        sel = r["geography_code"] in selected
        pop = (f"<b>{r['name']}</b><br>Cases: {r['new_cases'] if r['new_cases'] is not None else 'suppressed'}"
               f"<br>Incidence/100k: {'n/a' if r['incidence'] is None else round(r['incidence'], 1)}<br>Change: {r['change_text']}"
               f"<br>Status: {r['status'].replace('_', ' ')}")
        rad = 8 + 22 * math.sqrt((r["new_cases"] or 0) / max_cases)
        if r["status"] == "suppressed":
            kw = dict(color="#475569", weight=2, dash_array="2 6", fill=False, radius=12)
        elif metric == "rate" and r["status"] != "ok":
            kw = dict(color="#64748B", weight=2, dash_array="6 4", fill=True, fill_color="#CBD5E1", fill_opacity=0.5, radius=rad)
        else:
            col = cmap(r[key]) if metric == "rate" and r.get(key) is not None else "#087E8B"
            kw = dict(color="#F59E0B" if sel else "#11243B", weight=4 if sel else 1.5, fill=True, fill_color=col, fill_opacity=0.8, radius=rad)
        folium.CircleMarker(location=[r["lat"], r["lon"]], tooltip=r["name"], popup=folium.Popup(pop, max_width=240), **kw).add_to(m)
    cmap.add_to(m)
    legend = """<div style="position:fixed;bottom:24px;left:12px;z-index:9999;background:#fff;padding:8px 10px;border:1px solid #94A3B8;
      border-radius:8px;font-size:12px;color:#172B4D"><b>Legend</b><br>● size = reported cases<br>
      <span style="color:#64748B">◌ dashed grey = no valid denominator / no data</span><br>
      <span style="color:#475569">◌ dotted = suppressed (small count)</span><br>Boundary: demo points (v1)</div>"""
    m.get_root().html.add_child(folium.Element(legend))
    return m
