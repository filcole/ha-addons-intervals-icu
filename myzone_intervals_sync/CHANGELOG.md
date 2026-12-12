# Changelog

## 0.5.0
- Fix: Myzone CSV rows where the move name contains a comma no longer break parsing.
- One Myzone session that spans several activities (belt left on between classes) now adds
  heart rate to each of them, using only the minutes that overlap each one.
- Sport for Myzone-only sessions comes from the move name first (Reformer, Blaze, Cyclone...),
  then Myzone's activity type.

## 0.4.1
- Myzone icon and logo.

## 0.4.0
- Myzone: signs in to moves.myzone.org and downloads the Activity Report CSV for the backfill window, plus activity types. The add-on now runs end to end; dry run is still on by default.
- Sessions are only handled 3 hours after they end, so Coros and Strava uploads arrive first.

## 0.3.0
- Stages Cloud: signs in, lists rides and downloads their FIT files (API mapped from a browser recording).

## 0.2.3
- Progress logging for discovery (each site, sign-in, page and click) and for each sync pass.
- Chromium no longer relies on /dev/shm, which is small inside Home Assistant containers and can make the browser hang.

## 0.2.2
- Logs its version at startup.

## 0.2.1
- Stages Cloud address fixed (stagescloud.com, no www); page loads retry; one site failing in discovery no longer stops the other.

## 0.2.0
- Never deletes: uploads files onto existing activities (POST /activity/{id}/file).
- Myzone source is moves.myzone.org; parser for its Activity Report CSV (per-minute HR).
- Manual entries (Hevy) without HR get Myzone HR.
- Merge rules (Coros wins, Myzone HR only where none, never overwrite power), FIT writer,
  intervals.icu client, Playwright logins and a discovery mode for mapping Myzone and
  Stages Cloud. Myzone and Stages fetching waits on a discovery run. Dry run is on by default.

## 0.1.0
- Skeleton.
