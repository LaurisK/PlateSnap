#!/usr/bin/env python3
"""platesnap worker — event-driven license-plate recognition + whitelist classifier.

Zone/camera-agnostic. It does no zone or camera policy of its own: it just consumes
trigger events off one MQTT topic (the caller — usually a Home Assistant automation —
decides *when* to trigger, e.g. a car entering a zone) and, for each trigger:

  1. Gets a plate:
       - if the trigger already carries a plate (e.g. from Frigate's own LPR), use it;
       - otherwise grab the highest-res still from the camera RTSP and OCR it, retrying
         up to `attempts` times (recognition runs on the grabbed still only).
  2. Classifies the plate against a whitelist (from the trigger, else the add-on option).
  3. Publishes ONE of three events: <result_base>/allowed | /unknown | /unrecognized.

Trigger payload (all fields optional; a raw Frigate `frigate/events` message also works —
id/plate/label are read from its `after` object):
  {
    "id":          "<correlation id>",         # echoed back; used for de-dup
    "plate":       "<known plate>",            # if present, OCR is skipped
    "camera_rtsp": "<override still source>",  # else the add-on's camera_rtsp option
    "roi":         "x0,y0,x1,y1",              # normalized crop where the plate is expected
    "whitelist":   "ABC123,XYZ789",            # else the add-on's whitelist option
    "label":       "car"                       # only used if trigger_label filter is set
  }

Result payload: {id, status, plate, recognized, ocr_conf, det_conf, source, attempts_used, ts}
MQTT broker is auto-discovered from the Supervisor; all site values are add-on options.
"""
import json
import os
import re
import threading
import time
import urllib.request

import paho.mqtt.client as mqtt

import anpr_core


def _load_options():
    """HA supervisor writes add-on options here; fall back to env/defaults for dev."""
    try:
        with open("/data/options.json") as f:
            return json.load(f)
    except Exception:
        return {}


OPT = _load_options()


def opt(key, default):
    v = OPT.get(key, os.environ.get(key.upper()))
    return default if v is None else v


CAMERA_RTSP = opt("camera_rtsp", "")           # required — where to grab the still
DETECT_ROI = anpr_core.parse_roi(opt("detect_roi", ""))  # where the plate is expected
WHITELIST = opt("whitelist", "")               # built-in list; trigger may override
TRIGGER_LABEL = opt("trigger_label", "")       # optional: only act on this Frigate label
TRIGGER_TOPIC = opt("trigger_topic", "platesnap/trigger")
RESULT_BASE = opt("result_base", "platesnap").rstrip("/")
ATTEMPTS = int(opt("attempts", 5))
MIN_OCR_CONF = float(opt("min_ocr_conf", 0.55))
COOLDOWN_S = int(opt("cooldown_s", 20))


def normalize(plate):
    return re.sub(r"[^A-Z0-9]", "", (plate or "").upper())


def whitelist_set(spec):
    return {normalize(x) for x in str(spec or "").split(",") if normalize(x)}


def resolve_mqtt():
    """Prefer the Supervisor's MQTT service discovery (no secret in the add-on); fall
    back to explicit options for dev / non-Supervisor runs."""
    host = opt("mqtt_host", "")
    if host:
        return {"host": host, "port": int(opt("mqtt_port", 1883)),
                "user": opt("mqtt_user", ""), "pass": opt("mqtt_password", ""),
                "ssl": False}
    token = os.environ.get("SUPERVISOR_TOKEN")
    if token:
        try:
            req = urllib.request.Request(
                "http://supervisor/services/mqtt",
                headers={"Authorization": "Bearer " + token})
            d = json.load(urllib.request.urlopen(req, timeout=10))["data"]
            print("mqtt: using Supervisor service discovery", flush=True)
            return {"host": d["host"], "port": int(d["port"]),
                    "user": d.get("username", ""), "pass": d.get("password", ""),
                    "ssl": bool(d.get("ssl", False))}
        except Exception as e:
            print(f"mqtt: service discovery failed ({e!r}); falling back to core-mosquitto",
                  flush=True)
    return {"host": "core-mosquitto", "port": 1883, "user": opt("mqtt_user", ""),
            "pass": opt("mqtt_password", ""), "ssl": False}


_lock = threading.Lock()
_processing = set()   # ids currently being handled
_recent = {}          # id -> finish time (cooldown)


def _claim(evid):
    now = time.time()
    with _lock:
        for k, t in list(_recent.items()):
            if now - t > max(COOLDOWN_S, 120):
                _recent.pop(k, None)
        if evid in _processing or evid in _recent:
            return True
        _processing.add(evid)
        return False


def _release(evid):
    with _lock:
        _processing.discard(evid)
        _recent[evid] = time.time()


def parse_trigger(payload):
    """Normalize a trigger message (our shape, or a raw Frigate event) into a job dict,
    or None if it should be ignored."""
    try:
        p = json.loads(payload)
    except Exception:
        return None
    if not isinstance(p, dict):
        return None
    after = p.get("after") if isinstance(p.get("after"), dict) else {}
    # For raw Frigate events, only 'new'/'update' carry a live object.
    if "type" in p and p.get("type") not in ("new", "update", None):
        return None
    label = p.get("label") or after.get("label")
    if TRIGGER_LABEL and label and label != TRIGGER_LABEL:
        return None
    return {
        "id": str(p.get("id") or after.get("id") or int(time.time() * 1000)),
        "plate": p.get("plate") or after.get("recognized_license_plate"),
        "camera_rtsp": p.get("camera_rtsp") or CAMERA_RTSP,
        "roi": anpr_core.parse_roi(p.get("roi") or p.get("box")) or DETECT_ROI,
        "whitelist": p.get("whitelist") if p.get("whitelist") is not None else WHITELIST,
    }


def _handle(client, payload):
    job = parse_trigger(payload)
    if job is None or _claim(job["id"]):
        return

    def work():
        evid = job["id"]
        def log(m):
            print(f"[{evid}] {m}", flush=True)
        try:
            if job["plate"]:                       # plate already known from the event
                plate, oconf, dconf, source, tries = job["plate"], None, None, "event", 0
                recognized = True
                log(f"plate from event: '{plate}' (skipping OCR)")
            else:
                if not job["camera_rtsp"]:
                    log("no camera_rtsp (option or trigger) -> cannot grab; unrecognized")
                    res = {"recognized": False, "plate": None, "ocr_conf": 0.0,
                           "det_conf": 0.0, "attempts_used": 0}
                else:
                    log(f"reading plate from still (up to {ATTEMPTS}x, roi={job['roi']})")
                    res = anpr_core.read_plate(job["camera_rtsp"], attempts=ATTEMPTS,
                                               roi=job["roi"], min_ocr_conf=MIN_OCR_CONF,
                                               log=log)
                recognized = res["recognized"]
                plate, oconf, dconf = res["plate"], res["ocr_conf"], res["det_conf"]
                source, tries = "ocr", res["attempts_used"]

            wl = whitelist_set(job["whitelist"])
            norm = normalize(plate)
            known = recognized and norm != "" and norm in wl
            status = "allowed" if known else ("unknown" if recognized else "unrecognized")

            out = {"id": evid, "status": status, "plate": norm or None,
                   "recognized": recognized, "ocr_conf": oconf, "det_conf": dconf,
                   "source": source, "attempts_used": tries, "ts": int(time.time())}
            client.publish(f"{RESULT_BASE}/{status}", json.dumps(out), qos=1, retain=False)
            log(f"-> {status}: {out}")
        except Exception as e:
            log(f"ERROR: {e!r}")
        finally:
            _release(evid)

    threading.Thread(target=work, daemon=True).start()


def _on_connect(client, userdata, flags, rc, *args):
    print(f"mqtt connected rc={rc}; subscribing {TRIGGER_TOPIC}", flush=True)
    client.subscribe(TRIGGER_TOPIC, qos=0)


def _on_message(client, userdata, msg):
    _handle(client, msg.payload.decode("utf-8", "ignore"))


def main():
    print(f"platesnap: trigger_topic={TRIGGER_TOPIC} -> {RESULT_BASE}/(allowed|unknown|"
          f"unrecognized); camera_rtsp={'set' if CAMERA_RTSP else 'UNSET'} roi={DETECT_ROI} "
          f"label_filter={TRIGGER_LABEL or 'none'} attempts={ATTEMPTS}", flush=True)
    anpr_core.get_alpr()  # warm the ONNX models before the first trigger
    mq = resolve_mqtt()
    print(f"models loaded; connecting MQTT {mq['host']}:{mq['port']}...", flush=True)
    try:
        client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION1, client_id="platesnap")
    except (AttributeError, TypeError):
        client = mqtt.Client(client_id="platesnap")
    if mq["user"]:
        client.username_pw_set(mq["user"], mq["pass"])
    if mq["ssl"]:
        client.tls_set()
    client.on_connect = _on_connect
    client.on_message = _on_message
    while True:
        try:
            client.connect(mq["host"], mq["port"], keepalive=60)
            client.loop_forever()
        except Exception as e:
            print(f"mqtt loop error: {e!r}; retrying in 5s", flush=True)
            time.sleep(5)


if __name__ == "__main__":
    main()
