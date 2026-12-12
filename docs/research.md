# Step 1 research: data sources and recommended approach

_December 2026_

## 1. Myzone (myzonemoves.com)

- **Official API is not for individuals.** Myzone's developer API (`ext-api.myzone.org`, docs.myzone.org)
  uses OAuth client credentials with facility scopes (`read:facilities`). It's built for gyms and
  partners, so Phil can't get credentials for his own account.
- **The web app has a private JSON backend.** An open-source bot (OneLogicalMyth/monkey-bot,
  `plugins/myzone.py`) logs in with `POST https://www.myzonemoves.com/calls/login/`
  (form fields `e`=email, `p`=password, `r`=0), keeps the `PHPSESSID` cookie, and calls JSON
  endpoints under `/sessioncalls/` (e.g. `/sessioncalls/leaderboard/`). That code is several years old.
- **Still to confirm (needs Phil's login in a browser):** the current login call, the endpoint that
  lists moves (start time, duration, activity type, MEPs, avg/peak HR), and the endpoint behind the
  per-move heart-rate graph, plus its sample rate (per second vs per minute). My cloud sandbox
  can't reach myzonemoves.com, so this needs to be done from Phil's computer or the HA box.

**Plan:** log in with email and password from the add-on options, reuse the session cookie, list
moves for the backfill window, and fetch each move's HR samples. Re-login when the session expires.

## 2. Full ride data for Stages Studio cycle classes

What happens today: Stages Studio pushes the class ride to Strava, and intervals.icu picks it up
from Strava. Since Strava's Nov 2024 API terms, intervals.icu can show Strava-sourced activities
but can't hand them out through its own API, and some data is missing.

**Update (Phil, 12 Dec):** stagescloud.com has a Workout Details page per class with an
"Export to FIT" option (power, cadence, speed, time). This is now the primary source; the
add-on logs in to stagescloud.com with Playwright and downloads the FIT. Strava is a fallback only.

Original options considered:

1. **Strava "export original" per activity (recommended).** Each of Phil's own activities can be
   downloaded as the original file from the Strava website (`/activities/{id}/export_original`)
   while logged in. The add-on would hold a long-lived Strava web session cookie that Phil pastes
   into the options once. This gives the full power, cadence and time data Stages sent.
   Risk: it relies on the website, not an API, so a Strava login change could break it.
2. **Strava API with Phil's own app.** Since about Oct 2026, personal Strava API apps need a Strava
   subscription. If Phil has (or wants) one, this is the most robust route: the streams endpoint
   gives watts, cadence, HR and time. Note: a new API base URL arrives in Jan 2027 and the old one
   is retired by June 2027.
3. **Stages Studio rider account.** Stages Studio's integrations are Strava and TrainingPeaks only,
   and I found no documented FIT download for class rides. Worth a quick look in Phil's
   stagesstudio.com account in case ride history offers a download.
4. **Strava bulk export (manual).** Fine for a one-off backfill, but not for ongoing sync.

**How it lands in intervals.icu:** build one FIT file with the Stages power/cadence plus Myzone HR,
upload it, and remove the Strava stub so there are no duplicates (intervals.icu keeps both if the
stub isn't removed). Upload behaviour gets confirmed in a dry run first.

## 3. Sessions only Myzone has

Blaze, yoga, Pilates and forgotten-watch sessions: build a FIT file with the Myzone HR samples and
the right sport type, and upload it to intervals.icu.

## 4. Merge rules (for step 2)

- Coros wins. If a Coros activity overlaps the Myzone session, leave it alone, unless it has no HR,
  in which case add Myzone HR only.
- Never overwrite power, cadence or other existing data.
- Match on start time overlap (plus or minus a few minutes) and duration.

## 5. Home Assistant packaging

Home Assistant now calls add-ons "apps". Since Supervisor 2026.04, `build.yaml` is deprecated and
the Dockerfile sets its own `FROM ghcr.io/home-assistant/base:latest`. The skeleton builds locally
on the HA box, so no CI or image registry is needed. Options live in `/data/options.json`.

## Questions for Phil

1. Do you have a Strava subscription? (Decides option 1 vs 2 above.)
2. Can I use the built-in browser on your computer, signed in to myzonemoves.com, to map the
   endpoints? Or would you rather share a HAR file?
3. Do you have a stagesstudio.com rider login, and does its ride history offer any download?
