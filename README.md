# PlateSnap — Home Assistant add-on repository

Event-driven license-plate recognition + whitelist classifier for **Frigate**.
Grabs a high-res still on a trigger, OCRs it (yolov9 + cct-xs, retry N×), and emits
`allowed` / `unknown` / `unrecognized` over MQTT. Zone/camera policy stays in Home
Assistant. See [`platesnap/README.md`](platesnap/README.md) for full docs.

## Install

**Settings → Add-ons → Add-on Store → ⋮ → Repositories** → add
`https://github.com/LaurisK/PlateSnap` → the **PlateSnap** add-on appears → **Install**.
