# Myzone to intervals.icu sync

## What it does

The first live run backfills from `backfill_from` (default 1 Jan 2026); after that each run
only re-checks the last `recheck_days` (default 3). For every Myzone session:

| intervals.icu has... | The add-on... |
|---|---|
| an activity with heart rate (e.g. Coros) | leaves it alone (Coros wins) |
| an activity with data but no heart rate (e.g. a Stages class FIT) | adds Myzone heart rate only; power and everything else is untouched |
| a Strava copy, and Stages Cloud has the ride (Stages FIT is always preferred over Strava) | uploads the Stages FIT with Myzone heart rate onto the Strava copy |
| a manual entry with no heart rate (e.g. Hevy) | adds Myzone heart rate to that same entry |
| nothing | uploads the session as a heart-rate-only activity |

Your activities are never deleted. Extra data is uploaded onto the existing activity with
intervals.icu's file upload for an activity, so it keeps its id, name, description, RPE,
gear and comments.

**Late arrivals.** If the add-on uploaded a session from Myzone because nothing else had it,
and then something else turns up for the same time within 48 hours (a Coros sync that was
late, a manual entry, Concept2, Hevy, Strava...), the add-on deletes its own workout and
handles the session again as if the late activity had been there all along: the Myzone heart
rate goes onto it if it has none, and an activity with its own heart rate (Coros) is left
alone. It only does this if its workout is untouched: same name and type, and no RPE, feel,
description, extra tags or comments. Otherwise both are kept and Home Assistant shows a
notification so you can delete the one you don't want.

If you keep the Myzone belt on across back-to-back classes, the one long Myzone session is
split: each activity it covers gets just its own minutes of heart rate. Any 7+ minutes of
belt-on time outside those activities (say BodyPump straight after a Cyclone ride) becomes its
own heart-rate-only workout, named from the leftover parts of your Myzone title
("Cyclone (Kelly), BodyPump (Yuliya)" gives "BodyPump (Yuliya)") and the timetable. When every
part of the title is already an activity, the time in between is taken to be arriving early,
waiting or travelling, and skipped unless your heart rate stayed in your intervals.icu Z2 or above for 7+ minutes.

If only Myzone has a long session that covers back-to-back classes, the add-on checks the
David Lloyd timetable (`club_id`, 53 = Port Solent) and uploads one activity per class, split
at the class start times. It only splits when your Myzone title names two or more of the
classes, or is a generic default; your own title is always preferred for naming. For past
days the timetable is only estimated from another week, so it is then used only when your
title names the class (a "PT - Tom" session is never renamed to whatever class was on).

## First run: dry run

1. Fill in the Myzone, Stages Cloud and intervals.icu details. Leave `dry_run` on and
   `discovery` off, and start the add-on.
2. The log lists every session it found and what it WOULD do (`WOULD ...`) or why it skips one
   (`SKIP ...`). Nothing changes in intervals.icu.
3. When the plan looks right, turn `dry_run` off and restart.

Discovery mode is only needed if Myzone or Stages Cloud change their websites.

## Sync now (from an automation)

Scheduled runs happen every `poll_interval_minutes` and leave a session alone until 3 hours
after it ends, so watch uploads (Coros, Strava, Stages) have arrived first. To sync straight
away, send anything to the add-on's input with the `hassio.addon_stdin` action:

```yaml
action: hassio.addon_stdin
data:
  addon: xxxxxxxx_myzone_intervals_sync   # the add-on's slug, from its page URL in Settings > Add-ons
  input: sync
```

An on-demand run:

- acts on every session that has ended, with no 3-hour wait. Give
  `input: {"settle_minutes": 20}` to still skip sessions that ended in the last 20 minutes
  (for example to give the watch time to upload);
- runs even during `quiet_hours`, and restarts the hourly timer;
- still leaves sessions with Myzone's default title ("Move", "Workout") waiting for a name.

Nothing waits for the watch. If the Coros activity (or a manual entry) reaches intervals.icu
after the on-demand run, the Myzone workout is replaced by it on a later run (see Late arrivals
above), so a sync right after a class is safe.

Example automation, run from a dashboard button (an `input_button` helper):

```yaml
alias: Myzone sync now
triggers:
  - trigger: state
    entity_id: input_button.myzone_sync_now
actions:
  - action: hassio.addon_stdin
    data:
      addon: xxxxxxxx_myzone_intervals_sync
      input:
        settle_minutes: 0
```

## Options

- `myzone_email`, `myzone_password`: myzonemoves.com login.
- `stages_email`, `stages_password`: stagescloud.com login (optional).
- `intervals_athlete_id`, `intervals_api_key`: intervals.icu > Settings > Developer Settings.
- `poll_interval_minutes`: how often to sync (default 60).
- `backfill_from`: one-off backfill start date, YYYY-MM-DD (default 2026-01-01). Set it earlier
  to backfill further; leave it empty to use `backfill_days` instead.
- `backfill_days`: only used when `backfill_from` is empty.
- `quiet_hours`: local times with no runs, e.g. `00:00-05:50` (the default); empty = always run.
- `recheck_days`: after the backfill, how far back each run looks (default 3).

Naming in Myzone later: a session still showing Myzone's default title (e.g. "Move") waits up
to 48 hours for you to name it. If you rename a session within 48 hours of it ending, the
workout this add-on created follows the new name and type.
- `club_id`: David Lloyd club for the class timetable (53 = Port Solent, 0 = off).
- `dry_run`: on by default. The log lists what it WOULD do; nothing is changed.
- `discovery`: see above.

## Discovery outside Home Assistant

**Option A: record a HAR in your browser.** In Chrome or Edge on a computer, open DevTools
(F12) > Network, tick **Preserve log**, then sign in, open the page you need (Myzone Activity
Report with a date range, then the CSV download; or a Stages Cloud workout, then Export to FIT).
Right-click the request list > **Save all as HAR (sanitized)**. `tools/har_summary.py` turns it
into a short summary with passwords, cookies and headers removed.

**Option B: run the add-on's discovery on your computer** (Python 3.11+):

```
git clone https://github.com/filcole/ha-addons-intervals-icu
cd ha-addons-intervals-icu/myzone_intervals_sync
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements.txt && playwright install chromium
export DISCOVERY=true DATA_DIR=./data STATE_FILE=./data/state.json SHARE_DIR=./out \
       MYZONE_EMAIL=you@example.com MYZONE_PASSWORD='...' \
       STAGES_EMAIL=you@example.com STAGES_PASSWORD='...'
python -m app.main
```

On Windows PowerShell use `$env:DISCOVERY="true"` and so on instead of `export`. The results
are saved in `out/discovery/`.
