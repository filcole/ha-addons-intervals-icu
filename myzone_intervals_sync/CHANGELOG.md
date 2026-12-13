# Changelog

## 0.10.1
- Stopping the add-on from Home Assistant no longer shows an error. The add-on ignored the stop
  signal (Python runs as the container's PID 1), so Docker killed it after a timeout and Home
  Assistant reported that as a failure. It now logs "Stopping", closes the browser and exits cleanly.

## 0.10.0
- On-demand sync from Home Assistant: the add-on now listens on stdin, so an automation or
  script can start a sync straight away with the `hassio.addon_stdin` action instead of waiting
  for the next hourly run. An on-demand run skips the 3-hour settle (or waits only
  `settle_minutes`, if given) and also runs during quiet hours. Sessions still carrying
  Myzone's default title keep waiting for a name as before. See DOCS.md for examples.
- Late arrivals: when a workout this add-on uploaded from Myzone is followed, within 48 hours,
  by another activity for the same time (late Coros sync, manual entry, Concept2, Hevy,
  Strava...), the add-on deletes its own workout and handles the session again, so the Myzone
  HR goes onto the late activity if it has none. Only untouched workouts are deleted (same name
  and type, no RPE, feel, description, extra tags or comments); otherwise both are kept and a
  Home Assistant notification says so. "Arrived later" is told by intervals.icu's activity ids,
  which go up in arrival order.
- `homeassistant_api: true`, for those notifications.

## 0.9.9
Fixes from the first live run:
- Manual and Hevy entries have no file to upload onto (intervals.icu: "Activity has no original
  file to replace"), so Myzone HR now goes onto them as heart-rate streams
  (PUT /activity/{id}/streams). Same activity, nothing deleted. If intervals.icu refuses
  (streams can be a supporter feature) it is logged once and left alone.
- State is saved after every change, so stopping the add-on part-way never repeats work.
  (Re-runs were already safe: an uploaded workout or added HR is found next time.)
- A failed change is retried on the next runs, even when it is older than recheck_days; after
  3 failures it is given up and logged.
- A class inside the time of a long Hevy entry (14 Jan: Weights then Yoga, one 95-minute Hevy
  entry) becomes its own workout; the Hevy entry gets the HR around it.

## 0.9.8
Fixes from the 0.9.7 dry run:
- Trimming a long Myzone-only session to its class now needs the class name to match (not just
  the instructor: 26 Mar BodyPump vs Zumba with Yuliya) and no real effort outside the guessed
  class time, since past days use another week's timetable.
- An on-screen (virtual) class never places a title part that names an instructor
  ("Blaze (Sam)" is not BLAZE on Screen).
- A named timetable class is never put in a gap under 20 minutes.
- When the belt went on just before an unnamed watch recording ("Evening Workout"), that
  recording is the first thing in the title (1 Apr: the Coros workout is "Blaze numero deux").

## 0.9.7
- Splitting a gap into classes (30 Jan: Pilates then Sound Bath after Spirit on the watch):
  - the minutes before the first class starts are the changeover between rooms and are skipped;
  - when the last class comes from another week's timetable and would run past the belt coming
    off, it is taken to end when the belt did (Sound Bath 18:56-19:26, not 19:25 onwards);
  - an HR-dip changeover is never looked for before the earlier class has started.
- Myzone-only sessions with a default title ("Workout"), shorter than 30 minutes and with an
  average HR under 90 are skipped: the belt was on, but it wasn't a workout.

## 0.9.6
- Library chatter (urllib3 "Starting new HTTPS connection", asyncio "Using selector") is
  kept to warnings even when log_level is debug, so the Home Assistant log viewer stays usable.
  log_level (info by default) still controls the add-on's own lines.
- A Myzone-only session that runs 30+ minutes past the one class its title names is trimmed
  to that class, give or take 5 minutes (1 Feb: 2 hours of belt-on time for a 1-hour BodyPump).
- Myzone's "(BLAZE ..." tag is dropped however it is spaced or cut short (3 Feb).

## 0.9.5
- Fix: sessions abroad were still read as UK time, because intervals.icu's activity list has
  no time zone. The zone is now worked out from each activity's local and UTC start times.
- Log wording: "warm-up before a matched activity".

## 0.9.4
Fixes from the 0.9.2 full-year dry run:
- Sessions abroad: Myzone times are the phone's local time. On days when intervals.icu
  activities were recorded in another time zone (Venice, Málaga) the session is read in that
  zone, so the marathon's "last hour" is no longer an extra workout.
- Class names go to the belt-on gap the timetable puts the class in (4 Apr: Rhythm and Yoga
  after the Coros workout, not squeezed into the 36 minutes before it). Without a timetable
  slot, a name keeps the title's order and prefers a free gap whose HR looks like a workout.
- A lone title part only pairs with a lone activity of a compatible kind: a ride class is
  never the treadmill run after it (8 Dec).
- A short burst of HR running straight into a matched activity is the warm-up before the
  watch was started, not a separate workout (6 Oct).
- The first sport named in a title decides the type ("Fresh Bodypump ... no cyclone before!"
  is WeightTraining); "PT" is WeightTraining; "Spirit" and "tread" only qualify other words.
- A timetable split uses each title part once (7 Jul: Blaze, Rhythm, Yoga, not Blaze twice).
- Myzone's "(BLAZE 45)" / "(BLAZE TURBO)" tag is dropped from titles.

## 0.9.3
- Every WOULD/SKIP/DONE line shows its start-end time (UK time): the existing activity's for
  add_hr/skip lines, the new workout's for uploads. Under each Myzone session the lines are in
  start-time order.

## 0.9.2
- Fix: a Stages ride that is the same class as an intervals.icu activity was counted as a second
  activity and used up a title part, so e.g. "Cyclone (Kelly), Pilates (Louise)" lost its
  Pilates class and the time was wrongly judged on HR. Named classes (Pilates, Yoga...) are
  never put through the HR test.

## 0.9.1
- The log and last_run.txt show each Myzone session as a heading (time span, title, Myzone
  activity type, minutes, average and max HR), with the WOULD/SKIP/DONE decisions for it
  indented underneath.

## 0.9.0
From the first full-year dry run (413 Myzone sessions):
- A leftover title part only names a new workout if it says what the workout is: a sport word
  (run, sprint, row, swim, yoga, Blaze...) or a class on the timetable. Comments and names
  ("Salted Crisps", "back with Rick", "Arse on Train") no longer become workouts; that time is
  judged on HR like any other gap.
- The HR test needs one continuous stretch of 7+ minutes in Z2 or above (one dipping minute
  allowed), not 7 minutes added up across hours, and a kept workout is trimmed to that stretch.
- Split parts shorter than 7 minutes are skipped.
- Types: sprint and strides are Run; run is an outdoor Run unless it says treads (indoor);
  walks are Walk.

## 0.8.9
- Belt-on time between activities counts as a workout when the HR is at or above the bottom of
  your intervals.icu HR Z2 for 7+ minutes (zones read from your sport settings, Run first).
  The 80%-of-median rule is only a fallback if zones can't be read.
- Leftover time is considered from 7 minutes (was 15), so a short piece like a 2K row (~8 min)
  is kept.
- Leftover time takes the unmatched title parts in the order they're written, one workout per
  part, and only the parts written between the activities either side of it. E.g. "Hyroxness
  (Gary), BodyPump (Yuliya), Wattbike ..." with the Wattbike ride in intervals.icu gives a
  Hyroxness workout then a BodyPump one (was: BodyPump twice). Changeovers come from a timetable
  class the part names, else from the lowest dip in HR.
- One title part (e.g. "BodyPump (Yuliya)") is never split across two timetable classes.
- Hyrox sessions are typed Crossfit and tagged "Hyrox". An existing activity is only tagged
  (never renamed or retyped) when your Myzone title part for it says Hyrox.
- A single unmatched title part and a single unmatched activity are paired up.

## 0.8.8
- Belt-on time outside the matched activities is only made into a new workout when it is one.
  If the Myzone title names something besides the matched activities, that part names the gap.
  If every part of the title is already an activity (matched by name, or by kind: a "Parkrun"
  part and a Coros run, a "Wattbike" part and a TrainerRoad ride), the gap is treated as
  arriving early, waiting or travelling, and skipped unless the HR stays up for 15+ minutes at
  80% of the matched activities' median HR (and at least 100 bpm). Skips are logged with the
  HR figures.

## 0.8.7
- Dry-run and plan lines show the start and end time (UK time) of every new activity,
  including split-off parts, e.g. `Thu 10 Dec 18:45-19:38 Blaze (Demi): upload_hr_only ...`.

## 0.8.6
- Removed `startup`/`boot` from config.yaml (they were the defaults; flagged by the HA add-on linter).
- Fix: an intervals.icu start time with no zone and no local zone crashed (`timezone` was not imported).
- Code tidy-up from adding lint, formatting and type checks; no change in behaviour.

## 0.8.5
- Days or months with no Myzone sessions (empty CSV, empty or odd JSON) are handled quietly.
- Each month of the backfill is fetched on its own: one failing month is logged and retried
  next run without losing the others.

## 0.8.4
- Fix: crash comparing times ("offset-naive and offset-aware") when an intervals.icu activity
  only has a local start time; those are now read as UK time.
- Fix: Myzone returned 0 sessions for every month. The sign-in check passed on a stale session
  that could no longer download the CSV. The check is now stricter, and if Myzone lists moves
  but the CSV is empty the add-on signs in afresh and retries (with a warning in the log).
- A backfill that finds no Myzone sessions at all is not marked done, so it is retried.

## 0.8.3
- Heart rate alignment checked against a second-by-second recording of the same belt: a Myzone
  value stamped HH:MM is the average of the minute starting then (0.4 bpm mean difference, no
  clock offset). Each value is now placed mid-minute and the seconds between are interpolated
  (was: held as steps), which roughly halves the worst-case error. Missing minutes stay empty.
- Adding HR to an existing ride now writes back the original FIT with every message and field
  unchanged (laps, zones, device info, power, cadence, speed...) and only heart_rate added.

## 0.8.2
- `quiet_hours` (default 00:00-05:50, UK time): no runs then; the first run after 05:50 picks
  up anything that settled overnight. Leave it empty to run around the clock.

## 0.8.1
- Class types agreed with Phil: Meditation and Sound Bath -> Other, Aqua -> Swim,
  Gym Floor Thirty -> WeightTraining (Zumba/Dance stay Workout).

## 0.8.0
- One-off backfill from `backfill_from` (default 2026-01-01), fetched from Myzone a month at a
  time. Once a live run completes it, it is remembered and each later run only re-checks the
  last `recheck_days` (default 3). Dry runs always scan the whole range and save nothing.
- Myzone renames: sessions still carrying a default title (Move, Workout...) wait up to 48 h for
  a name; a workout already created follows a rename made within 48 h (name and type).

## 0.7.2
- Myzone-only Cyclone, Rhythm and other indoor cycling classes are created as a Ride marked
  indoor (trainer), intervals.icu's indoor cycling, instead of VirtualRide.

## 0.7.1
- Dry runs no longer write state. Earlier dry runs saved their skips; those are cleared once on
  first start (nothing has run live yet).
- Each plan line ends with what intervals.icu will show, e.g.
  `[new: name "Blaze (Demi)", type HighIntensityIntervalTraining]` or
  `[name "Bulgarians" and type WeightTraining unchanged]`.
- New HR-only workouts get their name and type set explicitly after upload. Existing activities
  get their original name and type put back after a file upload, so they never change.
- A Stages FIT rebuilt with Myzone HR keeps the original file's sport.

## 0.7.0
- Belt left on: minutes of a Myzone session outside the activities it matched (15+ min) become
  their own HR-only workouts, named from the leftover parts of the Myzone title, then the
  timetable. E.g. "Cyclone (Kelly), BodyPump (Yuliya)": HR onto the Cyclone ride, plus a new
  "BodyPump (Yuliya)" workout for the rest.
- Estimated (past-day) timetable classes are only used when the Myzone title names them, so
  "PT - Tom", "Workout" or "Hyrox ish" are no longer named after an unrelated class.
- Multi-class titles split on "," "+" "&" "/" "and" "then"; each split part takes its own
  piece of the title.

## 0.6.1
- Logging now goes to stdout like the TrainerRoad add-on, so INFO lines (version, progress,
  WOULD/SKIP plan) show in the Home Assistant log. A startup line is printed before anything else.
- Each run's plan is also saved to share/myzone_sync/last_run.txt.

## 0.6.0
- David Lloyd class timetable (club_id option, 53 = Port Solent, 0 = off). Fetched each run and
  cached in /data, since the API only lists upcoming classes; older days use the same weekday
  from the nearest known week (logged as estimated). Children's and family sessions are ignored.
- Myzone-only sessions that span back-to-back classes are split into one activity per class
  when the Myzone title names two or more of them (e.g. "Cyclone and Blaze") or is a generic
  default. Otherwise the session stays whole under your title.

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
