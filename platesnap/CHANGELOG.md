# Changelog

## 1.0.0

- Initial release.
- Zone/camera-agnostic: consumes a trigger on `platesnap/trigger`.
- Reads a plate from the trigger, or grabs the highest-res still from `camera_rtsp` and
  OCRs it with `fast-alpr` (yolov9 detector + `cct-xs` OCR), retrying up to `attempts`.
- Classifies against a whitelist (from the trigger or the `whitelist` option) and emits
  one of `platesnap/{allowed,unknown,unrecognized}`.
- MQTT broker auto-discovered from the Supervisor.
