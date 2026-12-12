# Myzone to intervals.icu sync

## What it does

Each run looks back `backfill_days` and, for every Myzone session:

| intervals.icu has... | The add-on... |
|---|---|
| an activity with heart rate (e.g. Coros) | leaves it alone (Coros wins) |
| an activity with data but no heart rate (e.g. a Stages class FIT) | adds Myzone heart rate only; power and everything else is untouched |
| a Strava copy, and Stages Cloud has the ride (Stages FIT is always preferred over Strava) | uploads the Stages FIT with Myzone heart rate and removes the Strava copy |
| a manual entry with no heart rate (e.g. Hevy) | adds Myzone heart rate, keeping its name, description and type. If intervals.icu won't add streams to a manual entry, it uploads an HR file with the same details and removes the manual one |
| nothing | uploads the session as a heart-rate-only activity |

Adding heart rate uses intervals.icu's stream update. If your account isn't allowed to do
that, it downloads the original file, adds heart rate, uploads the new file and deletes the
old activity.

## First run: discovery

The Myzone and Stages Cloud data calls aren't public, so they are mapped once:

1. Fill in the Myzone (and Stages Cloud) logins, turn **discovery** on, and start the add-on.
2. When the log says "Discovery finished", copy the files from the `share/myzone_sync/discovery`
   folder (Samba share) and send them to Claude. Passwords, tokens and cookies are removed,
   and lists are cut to 20 items.
3. Turn discovery off.

## Options

- `myzone_email`, `myzone_password`: myzonemoves.com login.
- `stages_email`, `stages_password`: stagescloud.com login (optional).
- `intervals_athlete_id`, `intervals_api_key`: intervals.icu > Settings > Developer Settings.
- `poll_interval_minutes`: how often to sync (default 60).
- `backfill_days`: how far back each run looks (default 30).
- `dry_run`: on by default. The log lists what it WOULD do; nothing is changed.
- `discovery`: see above.
