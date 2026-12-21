# TrainerRoad → Dropbox → intervals.icu

A Home Assistant add-on (and plain Python script) that uploads TrainerRoad
`.fit` files from Dropbox to intervals.icu.

TrainerRoad saves each completed ride as a `.fit` file in Dropbox. This service
polls that folder, downloads every new `.fit` and uploads it to intervals.icu
with the activity upload API. If the same ride also reaches intervals.icu from
Strava, the add-on spots the duplicate (see [Strava copies](#strava-copies)).

## How it works

- Watches the Dropbox folder with Dropbox's long-poll API and syncs within
  seconds of a new file (`realtime: true`, the default). No public URL,
  port forwarding or webhook is needed: the add-on makes outbound calls only.
- Also does a full sync of the folder every `poll_interval_hours` as a safety net.
- Keeps state in `/data/state.json` keyed by Dropbox file id and content hash,
  so a ride is never uploaded twice, even across restarts.
- On the first run it uploads only files from the last `backfill_days` (7) and
  marks older ones as skipped.
- A failed upload is retried on later passes, up to 5 attempts.

## Strava copies

The upload usually beats Strava, so intervals.icu ends up with the ride twice.
intervals.icu cannot take a file onto a Strava activity, so the TrainerRoad upload,
which has the full data, is the copy to keep.

The add-on asks intervals.icu whether a Strava activity with the same start (within a
minute) has arrived: about every 3 minutes for 15 minutes after an upload, then after 1 hour,
6 hours and 24 hours. It stops as soon as one is found, and each check is one request. There is no other polling of intervals.icu: with no recent
upload it makes no requests at all. A Strava copy arriving after 24 hours is not noticed.
`strava_copy` decides what happens then:

- `delete` (default): the Strava copy is deleted from intervals.icu, never from Strava. This waits
  until the upload is there with its power data. A copy with an RPE, feel or comments is left
  alone and you are notified.
- `notify`: Home Assistant shows a notification and nothing is deleted.
- `off`: no checks.

## Dropbox app setup

1. In the [Dropbox App Console](https://www.dropbox.com/developers/apps),
   create an app: **Scoped access**, **Full Dropbox**.
2. On **Permissions**, tick `files.metadata.read` and `files.content.read`, then **Submit**.
3. Copy the **App key** and **App secret** from **Settings**.
4. Open
   `https://www.dropbox.com/oauth2/authorize?client_id=APP_KEY&response_type=code&token_access_type=offline`,
   approve, and copy the code.
5. Exchange it for a refresh token:
   ```
   curl https://api.dropboxapi.com/oauth2/token -d code=THE_CODE \
     -d grant_type=authorization_code -u APP_KEY:APP_SECRET
   ```
   Keep `refresh_token` from the reply.

## Install in Home Assistant

1. **Settings → Add-ons → Add-on store → ⋮ → Repositories**, add
   `https://github.com/filcole/ha-addons-intervals-icu`.

2. Install **TrainerRoad Dropbox to intervals.icu**.
3. On the **Configuration** tab fill in the options, then **Start**.
4. Watch the **Log** tab for the first sync.

### Options

| Option | Default | Notes |
|---|---|---|
| `intervals_athlete_id` | | e.g. `i123456` |
| `intervals_api_key` | | intervals.icu → Settings → Developer |
| `dropbox_app_key` / `dropbox_app_secret` / `dropbox_refresh_token` | | from the setup above |
| `dropbox_folder` | `/Apps/TrainerRoad` | folder TrainerRoad writes to |
| `poll_interval_hours` | `6` | |
| `backfill_days` | `7` | first run only |
| `realtime` | `true` | watch Dropbox for changes; `false` = poll only |
| `strava_copy` | `delete` | `delete`, `notify` or `off`: see [Strava copies](#strava-copies) |
| `log_level` | `INFO` | |

### Alternative: local install

If you fork this as a private repo, the HA add-on store cannot read it. Instead
install it as a local add-on: with the **Samba share** add-on running,
open the `addons` share (e.g. `\\homeassistant.local\addons`) and copy the
`trainerroad_dropbox_intervals` folder into it. (The Terminal & SSH add-on does
not map `/addons`, so use Samba.) Then in the add-on store use
**⋮ → Check for updates**; it appears under **Local add-ons**.

## Running outside Home Assistant

```
pip install -r trainerroad_dropbox_intervals/app/requirements.txt
export INTERVALS_ATHLETE_ID=i123456 INTERVALS_API_KEY=... \
       DROPBOX_APP_KEY=... DROPBOX_APP_SECRET=... DROPBOX_REFRESH_TOKEN=... \
       STATE_FILE=./state.json
python trainerroad_dropbox_intervals/app/sync.py --dry-run   # show what would upload
python trainerroad_dropbox_intervals/app/sync.py --once      # one sync
```

## Tests

```
pip install pytest requests
pytest
```
