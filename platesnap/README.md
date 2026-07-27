# PlateSnap — Home Assistant add-on

Event-driven license-plate recognition **and whitelist classifier** for **Frigate**. It
does **not** run LPR on the video stream, and it is **zone/camera-agnostic** — deciding
*when* to read a plate (the zone/camera policy) is Home Assistant's job.

Per trigger it:

1. **Gets a plate** — if the trigger already carries one (e.g. from Frigate's own LPR) it
   uses that; otherwise it grabs the **highest-res still** from the camera RTSP and OCRs it
   with `fast-alpr` (yolov9 plate detector + `cct-xs` OCR), **retrying up to `attempts`**.
2. **Classifies** the plate against a **whitelist** (supplied in the trigger, or the
   `whitelist` option).
3. **Emits one of three events** on MQTT: `<result_base>/allowed`, `/unknown`, or
   `/unrecognized`.

Recognition runs on a grabbed still **only on a trigger**, off the video path — so a
CPU-only HA box isn't doing continuous OCR, and you get a deterministic N× retry.

A ready-to-adapt Home Assistant example (whitelist helper + a trigger automation that owns
the zone policy + handlers for the three events) is in
[`examples/home_assistant.yaml`](examples/home_assistant.yaml).

## MQTT contract

**Consumes** `trigger_topic` (default `platesnap/trigger`). Payload — all fields
optional; a raw `frigate/events` message also works (`id`/`plate`/`label` are read from
its `after` object):

```json
{
  "id": "correlation-id",              // echoed back; used for de-dup
  "plate": "ABC123",                   // if present, OCR is skipped
  "camera_rtsp": "rtsp://...",         // overrides the camera_rtsp option for this read
  "roi": "x0,y0,x1,y1",                // normalized crop where the plate is expected
  "whitelist": "ABC123,XYZ789"         // overrides the whitelist option for this read
}
```

**Publishes** one of `<result_base>/{allowed,unknown,unrecognized}` (default base
`platesnap`):

```json
{"id":"...","status":"allowed","plate":"ABC123","recognized":true,
 "ocr_conf":0.99,"det_conf":0.73,"source":"ocr","attempts_used":1,"ts":...}
```

`source` is `"event"` when the plate came from the trigger, `"ocr"` when read from a still.

## Requirements

- **Frigate** publishing object events to MQTT (the detect stream can be low-res — this
  add-on reads plates off the separate high-res stream, so Frigate needs **no LPR**).
- The **MQTT** integration / Mosquitto broker add-on (used for broker discovery).
- The add-on host must be able to reach the camera's RTSP URL.

## Install

The repo root has a `repository.yaml`, so it is a Home Assistant **add-on repository** —
installable/updatable over git, like a HACS source.

### A) Over git (recommended)

1. **Settings → Add-ons → Add-on Store → ⋮ (top right) → Repositories** → paste the repo
   URL → **Add** (for a private repo use a tokened URL, `https://<token>@github.com/you/repo`).
2. The store lists **PlateSnap** → **Install** (first build takes a few minutes — it
   bakes the ONNX models into the image). Bumping `version:` later shows an **Update**.

### B) Local copy (no git)

1. Copy this `platesnap/` folder to the HA host's `/addons/platesnap/` (via the
   *Samba share*, *SSH & Web Terminal*, *Studio Code Server*, or *File editor* add-on).
2. **Add-on Store → ⋮ → Reload** → **Local add-ons** → **PlateSnap** → **Install**.

### Configure & start

1. **Configuration** tab — set **`camera_rtsp`** (highest-res RTSP, with credentials if
   needed) unless every trigger supplies its own; optionally `whitelist`, `detect_roi`.
   MQTT is **auto-discovered** — leave `mqtt_*` blank unless overriding.
2. Add the HA automations from `examples/home_assistant.yaml` (the trigger that fires
   `platesnap/trigger`, and the handlers).
3. **Start**, enable **Start on boot** + **Watchdog**. The **Log** should show
   `models loaded; connecting MQTT ...` then `mqtt connected`.

## Options

| Option | Default | Notes |
|--------|---------|-------|
| `camera_rtsp` | *(blank)* | Highest-res RTSP for the grab; needed only when OCR runs (a trigger may override) |
| `detect_roi` | *(full frame)* | `x0,y0,x1,y1` fractions where the plate is expected — see below |
| `whitelist` | *(blank)* | Comma-separated allowed plates; a trigger's `whitelist` overrides |
| `trigger_label` | *(none)* | Optional: only act when a Frigate-shaped trigger's label matches |
| `trigger_topic` | `platesnap/trigger` | Topic the add-on consumes |
| `result_base` | `platesnap` | Publishes `<base>/allowed \| /unknown \| /unrecognized` |
| `attempts` | `5` | Grab+OCR tries before `unrecognized` |
| `min_ocr_conf` | `0.55` | Reject OCR reads below this confidence |
| `cooldown_s` | `20` | Don't re-process the same trigger `id` within this window |
| `mqtt_*` | *(auto-discovered)* | Override broker only if discovery isn't available |

### `detect_roi` — the one tuning knob that matters

The plate detector downsamples its whole input to **384 px**, so on a full 2304-wide frame
a small/distant plate can shrink below what it can find. If plates are missed even though a
vehicle is clearly there, set `detect_roi` (or pass `roi`/`box` in the trigger) to the
fractions of the frame where vehicles actually stop, e.g. `0,0,0.5,0.6`. Cropping keeps the
plate large enough. Leave blank (full frame) if plates are already big.

## Troubleshooting

- **`grab failed` every attempt** — the container can't reach the camera. Verify the RTSP
  URL/credentials; if the default bridge network can't route to the camera's LAN IP, set
  `host_network: true` in `config.yaml` and rebuild.
- **MQTT won't connect** — ensure the Mosquitto broker add-on / MQTT integration is set up
  (discovery needs it), or fill the `mqtt_*` options manually.
- **Plates never read** — see `detect_roi` above; also try lowering `min_ocr_conf`, and
  note night/IR plates can over/under-expose.
- **Nothing happens on a car** — check your HA trigger automation is publishing to
  `trigger_topic`; watch it with an MQTT client subscribed to `platesnap/#`.
