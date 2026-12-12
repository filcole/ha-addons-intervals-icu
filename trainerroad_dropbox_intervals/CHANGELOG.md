# Changelog

## 0.3.1
- TrainerRoad icon and logo (TR mark from Simple Icons, brand red #DA291C).

## 0.3.0
- Now lives in filcole/ha-addons-intervals-icu alongside the Myzone add-on. Add that repository in Home Assistant; options and behaviour are unchanged.

## 0.2.0
- Near-real-time sync: watches Dropbox with long-polling and syncs within seconds of a new file (no public URL needed). The full sync every `poll_interval_hours` stays as a safety net. Turn off with `realtime: false`.

## 0.1.0
- First version: polls Dropbox, uploads new .fit files to intervals.icu, backfills 7 days on first run.
