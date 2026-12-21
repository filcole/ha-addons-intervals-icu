# Changelog

## 0.4.0
- Strava duplicates: rides still upload as soon as they reach Dropbox. The add-on
  then looks for the same ride arriving from Strava (same start, within a minute): about
  every 3 minutes for 15 minutes, then after 1 hour, 6 hours and 24 hours. It stops once a copy is found, and never contacts
  intervals.icu when no ride has a check due.
  The new `strava_copy` option says what happens to it: `delete` (default) deletes the Strava copy
  from intervals.icu, `notify` only sends a Home Assistant notification, `off` does nothing.
- The TrainerRoad upload is always the copy kept, because intervals.icu cannot take a file onto a
  Strava activity. With `delete`, the Strava copy only goes once the upload is there with its power
  data, and never if the copy has an RPE, feel or comments. Nothing is changed on Strava.
- `homeassistant_api: true`, for the notifications.

## 0.3.5
- Logs its version at startup, like the Myzone add-on.

## 0.3.4
- Stopping the add-on from Home Assistant no longer shows an error: the stop signal is now handled
  and the add-on exits cleanly instead of being killed after a timeout.

## 0.3.3
- Removed `startup`/`boot` from config.yaml (they were the defaults; flagged by the HA add-on linter).
- Code formatting and lint fixes from adding CI checks; no change in behaviour.

## 0.3.2
- Dropbox long-poll gateway timeouts (502/503/504) are now a quiet retry instead of an error with a traceback; long-poll wait cut to 300 s.

## 0.3.1
- TrainerRoad icon and logo (TR mark from Simple Icons, brand red #DA291C).

## 0.3.0
- Now lives in filcole/ha-addons-intervals-icu alongside the Myzone add-on. Add that repository in Home Assistant; options and behaviour are unchanged.

## 0.2.0
- Near-real-time sync: watches Dropbox with long-polling and syncs within seconds of a new file (no public URL needed). The full sync every `poll_interval_hours` stays as a safety net. Turn off with `realtime: false`.

## 0.1.0
- First version: polls Dropbox, uploads new .fit files to intervals.icu, backfills 7 days on first run.
