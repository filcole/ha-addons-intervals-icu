import sys
from datetime import UTC, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "trainerroad_dropbox_intervals" / "app"))

import sync


def iso(days_ago):
    return (datetime.now(UTC) - timedelta(days=days_ago)).strftime("%Y-%m-%dT%H:%M:%SZ")


class FakeDropbox:
    def __init__(self, entries):
        self.entries = entries
        self.downloads = []

    def list_files(self, folder):
        return self.entries

    def download(self, fid):
        self.downloads.append(fid)
        return b"FIT" + fid.encode()


class FakeResp:
    def __init__(self, status=200, body=None):
        self.status_code = status
        self.ok = 200 <= status < 300
        self._body = body or {"id": "i1", "activities": [{"id": "i999"}]}
        self.text = str(self._body)

    def json(self):
        return self._body


class FakeIntervals:
    def __init__(self, status=200):
        self.uploads = []
        self.status = status

    def upload(self, name, content):
        self.uploads.append(name)
        return FakeResp(self.status)


def entry(fid, name, days_ago, chash=None):
    return {
        ".tag": "file",
        "id": fid,
        "name": name,
        "path_display": f"/Apps/TrainerRoad/{name}",
        "client_modified": iso(days_ago),
        "server_modified": iso(days_ago),
        "content_hash": chash or f"h-{fid}",
    }


def cfg(tmp_path):
    return sync.Config("i1", "k", "a", "b", "r", state_file=str(tmp_path / "state.json"))


def test_first_run_backfills_7_days_then_only_new(tmp_path):
    c = cfg(tmp_path)
    dbx = FakeDropbox([entry("id:1", "old.fit", 30), entry("id:2", "recent.fit", 2), entry("id:3", "notes.txt", 1)])
    icu = FakeIntervals()
    counts = sync.sync_once(c, dbx, icu, sync.State(c.state_file))
    assert icu.uploads == ["recent.fit"]
    assert counts["skipped_backfill"] == 1

    # Second run: nothing new, nothing re-uploaded
    icu2 = FakeIntervals()
    sync.sync_once(c, dbx, icu2, sync.State(c.state_file))
    assert icu2.uploads == []

    # A new (even old-dated) file after first run is uploaded
    dbx.entries.append(entry("id:4", "new.fit", 0))
    icu3 = FakeIntervals()
    sync.sync_once(c, dbx, icu3, sync.State(c.state_file))
    assert icu3.uploads == ["new.fit"]


def test_same_content_new_id_not_reuploaded(tmp_path):
    c = cfg(tmp_path)
    dbx = FakeDropbox([entry("id:1", "a.fit", 1, chash="same")])
    sync.sync_once(c, dbx, FakeIntervals(), sync.State(c.state_file))
    dbx.entries = [entry("id:9", "a (1).fit", 0, chash="same")]
    icu = FakeIntervals()
    sync.sync_once(c, dbx, icu, sync.State(c.state_file))
    assert icu.uploads == []


def test_failed_upload_retried_then_gives_up(tmp_path):
    c = cfg(tmp_path)
    dbx = FakeDropbox([entry("id:1", "a.fit", 1)])
    for _ in range(sync.MAX_ATTEMPTS + 2):
        sync.sync_once(c, dbx, FakeIntervals(status=500), sync.State(c.state_file))
    st = sync.State(c.state_file)
    assert st.files["id:1"]["status"] == "failed"
    assert st.files["id:1"]["attempts"] == sync.MAX_ATTEMPTS


def test_dry_run_changes_nothing(tmp_path):
    c = cfg(tmp_path)
    dbx = FakeDropbox([entry("id:1", "a.fit", 1)])
    icu = FakeIntervals()
    sync.sync_once(c, dbx, icu, sync.State(c.state_file), dry_run=True)
    assert icu.uploads == [] and not Path(c.state_file).exists()


def test_config_from_options(tmp_path, monkeypatch):
    for k in ["INTERVALS_ATHLETE_ID", "INTERVALS_API_KEY", "DROPBOX_FOLDER"]:
        monkeypatch.delenv(k, raising=False)
    opts = tmp_path / "options.json"
    opts.write_text(
        '{"intervals_athlete_id":"i1","intervals_api_key":"k","dropbox_app_key":"a",'
        '"dropbox_app_secret":"b","dropbox_refresh_token":"r",'
        '"dropbox_folder":"Apps/TrainerRoad/","poll_interval_hours":6}'
    )
    c = sync.Config.load(str(opts))
    assert c.dropbox_folder == "/Apps/TrainerRoad"
    assert c.poll_interval_hours == 6.0


class WatchDropbox:
    def __init__(self, polls):
        self.polls = list(polls)
        self.cursors = 0

    def latest_cursor(self, folder):
        self.cursors += 1
        return f"c{self.cursors}"

    def longpoll(self, cursor, timeout):
        item = self.polls.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def test_watch_syncs_on_start_and_on_change(tmp_path, monkeypatch):
    monkeypatch.setattr(sync.time, "sleep", lambda s: None)
    c = cfg(tmp_path)
    dbx = WatchDropbox([{"changes": False}, {"changes": True}, {"changes": False, "backoff": 5}])
    calls = []
    sync.watch(c, dbx, lambda: calls.append(1) or True, max_loops=4)
    assert len(calls) == 2  # initial full sync + one change


def test_watch_recovers_from_cursor_reset(tmp_path, monkeypatch):
    monkeypatch.setattr(sync.time, "sleep", lambda s: None)
    c = cfg(tmp_path)
    dbx = WatchDropbox([sync.CursorReset("reset")])
    calls = []
    sync.watch(c, dbx, lambda: calls.append(1) or True, max_loops=3)
    assert len(calls) == 2  # start, then full sync after reset


def test_realtime_option_parsing(tmp_path, monkeypatch):
    monkeypatch.setenv("REALTIME", "false")
    opts = tmp_path / "options.json"
    opts.write_text(
        '{"intervals_athlete_id":"i1","intervals_api_key":"k","dropbox_app_key":"a",'
        '"dropbox_app_secret":"b","dropbox_refresh_token":"r"}'
    )
    assert sync.Config.load(str(opts)).realtime is False


def test_longpoll_gateway_timeout_is_quiet_retry():
    class Http:
        def post(self, url, json=None, timeout=None):
            self.timeout = json["timeout"]
            return FakeResp(504, "upstream request timeout")

    d = sync.Dropbox("k", "s", "r", session=Http())
    assert d.longpoll("cursor", 6 * 3600) == {"changes": False, "backoff": 5}
    assert d.http.timeout == sync.LONGPOLL_MAX_SECONDS


def test_sigterm_exits_cleanly():
    """Home Assistant stops the add-on with SIGTERM; it must exit 0 while sleeping between syncs."""
    import signal
    import subprocess

    app = Path(__file__).resolve().parents[2] / "trainerroad_dropbox_intervals" / "app"
    code = (
        "import sys, time\nimport sync\nsync.exit_on_sigterm()\n"
        "print('ready', flush=True)\ntime.sleep(30)\nsys.exit(3)\n"
    )
    p = subprocess.Popen([sys.executable, "-c", code], cwd=app, stdout=subprocess.PIPE, text=True)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=10) == 0


def test_version_from_config():
    cfg = Path(__file__).resolve().parents[2] / "trainerroad_dropbox_intervals" / "config.yaml"
    expected = next(line for line in cfg.read_text().splitlines() if line.startswith("version:"))
    assert sync.version() == expected.split(":", 1)[1].strip().strip('"')


RIDE = {
    "id": "i1",
    "name": "Ramp Test",
    "source": "UPLOAD",
    "start_date_local": "2026-01-05T20:00:00",
    "moving_time": 1560,
    "stream_types": ["time", "watts"],
}
COPY = {"id": "123", "source": "STRAVA", "start_date_local": "2026-01-05T20:00:20"}


class StravaIntervals(FakeIntervals):
    def __init__(self, *activities, comments=(), delete_error=None):
        super().__init__()
        self.acts = {a["id"]: a for a in activities}
        self.comments = list(comments)
        self.delete_error = delete_error
        self.deleted = []
        self.calls = 0

    def activities(self, oldest, newest):
        self.calls += 1
        return list(self.acts.values())

    def activity(self, aid):
        self.calls += 1
        if aid not in self.acts:
            resp = sync.requests.Response()
            resp.status_code = 404
            raise sync.requests.HTTPError(response=resp)
        return self.acts[aid]

    def messages(self, aid):
        return self.comments

    def delete(self, aid):
        if self.delete_error:
            raise self.delete_error
        self.deleted.append(aid)
        del self.acts[aid]


def strava_setup(tmp_path, monkeypatch, icu, mode="delete"):
    """Upload one ride, then return a function that runs a Strava check, and the notifications sent."""
    c = cfg(tmp_path)
    c.strava_copy = mode
    sync.sync_once(c, FakeDropbox([entry("id:1", "ramp.fit", 0)]), icu, sync.State(c.state_file))
    sent = []
    monkeypatch.setattr(sync, "notify", lambda *a: sent.append(a))
    return lambda: sync.check_strava(c, icu, sync.State(c.state_file)), sent, c


def test_strava_copy_arriving_later_is_deleted(tmp_path, monkeypatch):
    other = {**COPY, "id": "124", "start_date_local": "2026-01-05T20:40:00"}
    coros = {**COPY, "id": "i5", "source": "COROS"}
    icu = StravaIntervals(RIDE, other, coros)
    check, sent, _ = strava_setup(tmp_path, monkeypatch, icu)
    check()
    assert icu.deleted == []
    icu.acts["123"] = COPY
    check()
    assert icu.deleted == ["123"] and set(icu.acts) == {"i1", "124", "i5"} and sent == []
    icu.acts["123"] = COPY  # Strava sends it again: tell the user rather than loop
    check()
    check()
    assert icu.deleted == ["123"] and len(sent) == 1


def test_notify_mode_reports_once_and_deletes_nothing(tmp_path, monkeypatch):
    icu = StravaIntervals(RIDE, COPY)
    check, sent, _ = strava_setup(tmp_path, monkeypatch, icu, mode="notify")
    check()
    check()
    assert icu.deleted == [] and len(sent) == 1


def test_strava_copy_kept_until_upload_has_power(tmp_path, monkeypatch):
    icu = StravaIntervals({**RIDE, "stream_types": []}, COPY)
    check, sent, _ = strava_setup(tmp_path, monkeypatch, icu)
    check()
    assert icu.deleted == [] and sent == []
    icu.acts["i1"] = RIDE
    check()
    assert icu.deleted == ["123"]


def test_strava_copy_kept_if_uploaded_ride_is_gone(tmp_path, monkeypatch):
    icu = StravaIntervals(COPY)
    check, sent, c = strava_setup(tmp_path, monkeypatch, icu)
    check()
    assert icu.deleted == [] and sent == []
    assert sync.strava_check_delay(c, sync.State(c.state_file)) is None


def test_strava_copy_with_comments_or_rpe_is_kept(tmp_path, monkeypatch):
    for n, icu in enumerate(
        [StravaIntervals(RIDE, COPY, comments=["hi"]), StravaIntervals(RIDE, {**COPY, "icu_rpe": 7})]
    ):
        check, sent, _ = strava_setup(tmp_path / str(n), monkeypatch, icu)
        check()
        assert icu.deleted == [] and len(sent) == 1


def test_refused_delete_gives_up_and_notifies(tmp_path, monkeypatch):
    icu = StravaIntervals(RIDE, COPY, delete_error=sync.requests.HTTPError("403"))
    check, sent, _ = strava_setup(tmp_path, monkeypatch, icu)
    for _ in range(sync.MAX_ATTEMPTS + 2):
        check()
    assert len(sent) == 1


def test_failed_check_of_copy_never_deletes_and_does_not_mark_ride_gone(tmp_path, monkeypatch):
    icu = StravaIntervals(RIDE, COPY)
    real = icu.activity
    gone = StravaIntervals()
    icu.activity = lambda aid: gone.activity(aid) if aid == "123" else real(aid)
    check, sent, c = strava_setup(tmp_path, monkeypatch, icu)
    check()
    assert icu.deleted == [] and sync.strava_check_delay(c, sync.State(c.state_file)) is not None
    for _ in range(sync.MAX_ATTEMPTS):
        check()
    assert icu.deleted == [] and len(sent) == 1


def test_strava_checks_slow_down_then_stop(tmp_path, monkeypatch):
    icu = StravaIntervals(RIDE)
    _, _, c = strava_setup(tmp_path, monkeypatch, icu)
    now = datetime.now(UTC)
    for hours, expected in ((0, sync.STRAVA_CHECK_FAST), (4, sync.STRAVA_CHECK_SLOW), (49, None)):
        monkeypatch.setattr(sync, "_now", lambda h=hours: now + timedelta(hours=h))
        assert sync.strava_check_delay(c, sync.State(c.state_file)) == expected
    icu.calls = 0
    sync.check_strava(c, icu, sync.State(c.state_file))
    assert icu.calls == 0


def test_watch_shortens_longpoll_for_strava_check(tmp_path):
    class Dbx(WatchDropbox):
        def longpoll(self, cursor, timeout):
            self.timeout = timeout
            return super().longpoll(cursor, timeout)

    dbx = Dbx([{"changes": False}])
    sync.watch(cfg(tmp_path), dbx, lambda: True, lambda: 120, max_loops=2)
    assert dbx.timeout == 120
