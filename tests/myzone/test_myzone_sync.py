import io
from datetime import UTC, date, datetime, timedelta

import fitdecode

from app import fitwriter, merge, sync
from app.intervals import parse_activity
from app.model import Activity, HrSession, RideFile

T0 = datetime(2026, 12, 7, 18, 0, tzinfo=UTC)


def _stages_fit():
    from fit_tool.fit_file_builder import FitFileBuilder
    from fit_tool.profile.messages.record_message import RecordMessage

    b = FitFileBuilder(auto_define=True)
    fitwriter._header(b, T0)
    for t in range(120):
        r = RecordMessage()
        r.timestamp = fitwriter._ms(T0 + timedelta(seconds=t))
        r.power = 200 + t
        b.add(r)
    return b.build().to_bytes()


STAGES_FIT = _stages_fit()


def act(id, start, mins, source="COROS", has_hr=True, has_streams=True):
    return Activity(id, start, mins * 60, "Ride", source, None, has_hr, has_streams)


def sess(id="m1", start=T0, mins=45, label="Cycling", hr=True):
    samples = [(t, 120 + t // 60) for t in range(0, mins * 60, 5)] if hr else []
    return HrSession(id, start, mins * 60, label, samples)


def kinds(actions):
    return [a.kind for a in actions]


def test_coros_with_hr_wins():
    assert kinds(merge.plan([sess()], [], [act("i1", T0, 45)])) == ["skip"]


def test_stages_upload_without_hr_gets_myzone_hr():
    a = act("i2", T0 + timedelta(minutes=1), 43, source="UPLOAD", has_hr=False)
    [x] = merge.plan([sess()], [], [a])
    assert x.kind == "add_hr" and x.activity.id == "i2"


def test_manual_hevy_entry_gets_hr():
    a = act("i3", T0, 40, source="MANUAL", has_hr=False, has_streams=False)
    assert kinds(merge.plan([sess()], [], [a])) == ["add_hr_manual"]


def test_manual_entry_with_hr_is_left_alone():
    a = act("i3", T0, 40, source="MANUAL", has_hr=True, has_streams=False)
    assert kinds(merge.plan([sess()], [], [a])) == ["skip"]


def test_myzone_only_session_is_created():
    other = act("i4", T0 + timedelta(hours=3), 30)
    assert kinds(merge.plan([sess(label="Blaze")], [], [other])) == ["upload_hr_only"]


def test_small_overlap_is_not_a_match():
    a = act("i5", T0 + timedelta(minutes=40), 60)  # 5 of 45 minutes overlap
    assert kinds(merge.plan([sess()], [], [a])) == ["upload_hr_only"]


def test_strava_stub_replaced_by_stages_ride():
    stub = act("123", T0, 44, source="STRAVA", has_hr=False, has_streams=False)
    ride = RideFile("s1", T0, 44 * 60)
    [x] = merge.plan([sess()], [ride], [stub])
    assert x.kind == "upload_ride" and x.ride is ride and x.activity is stub


def test_stages_ride_already_in_intervals_not_reuploaded():
    ride = RideFile("s1", T0, 44 * 60)
    up = act("i6", T0, 44, source="UPLOAD", has_hr=False)
    assert kinds(merge.plan([], [ride], [up])) == []


def test_parse_activity_from_api():
    a = parse_activity(
        {
            "id": "i9",
            "start_date": "2026-12-07T18:00:59Z",
            "elapsed_time": 2614,
            "type": "Ride",
            "source": "UPLOAD",
            "device_name": "STAGES_CYCLING 1",
        }
    )
    assert a.start == datetime(2026, 12, 7, 18, 0, 59, tzinfo=UTC)
    assert not a.has_hr and a.has_streams
    stub = parse_activity({"id": "1234", "start_date_local": "2026-12-07T18:00:00", "source": "STRAVA"})
    assert stub.is_strava_stub and not stub.has_streams


class FakeIcu:
    def __init__(self, fail_replace=False, streams_status=None):
        self.fail_replace, self.calls = fail_replace, []
        self.streams_status, self.streams = streams_status, None

    def put_streams(self, aid, streams):
        self.calls.append(("streams", aid))
        if self.streams_status:
            import requests

            r = requests.Response()
            r.status_code = self.streams_status
            raise requests.HTTPError("refused", response=r)
        self.streams = streams

    def original_file(self, aid):
        return STAGES_FIT

    def replace_file(self, aid, fn, content):
        self.calls.append(("replace", aid))
        if self.fail_replace:
            import requests

            raise requests.HTTPError("nope")
        return {}

    def upload(self, fn, content, name=None, external_id=None):
        self.calls.append(("upload", name))
        return {"activities": [{"id": "i99"}]}

    def update(self, id, **fields):
        fields = {k: v for k, v in fields.items() if v}
        if fields:
            self.calls.append(("update", id, fields))


def _manual_action():
    a = act("i3", T0, 40, source="MANUAL", has_hr=False, has_streams=False)
    a.type, a.name = "WeightTraining", "Bulgarians"
    return merge.Action("add_hr_manual", "", sess(), a)


def test_manual_hr_added_as_streams_on_same_activity():
    # intervals.icu: "Activity has no original file to replace" for manual entries, so no file upload
    icu = FakeIcu()
    sync.add_hr_manual(icu, _manual_action())
    assert icu.calls == [("streams", "i3"), ("update", "i3", {"name": "Bulgarians", "type": "WeightTraining"})]
    time, hr = icu.streams
    assert time["type"] == "time" and len(time["data"]) == 40 * 60 and hr["type"] == "heartrate"
    assert hr["data"][0] == 120 and hr["data"][-1] is not None
    refused = FakeIcu(streams_status=403)
    assert sync.add_hr_manual(refused, _manual_action()).startswith("not added")


def test_stages_activity_gets_hr_in_place():
    icu = FakeIcu()
    a = act("i2", T0, 2, source="UPLOAD", has_hr=False)
    sync.add_hr(icu, merge.Action("add_hr", "", sess(mins=5), a))
    assert icu.calls == [("replace", "i2"), ("update", "i2", {"type": "Ride"})]


def test_strava_copy_never_deleted(monkeypatch):
    from app import stages

    monkeypatch.setattr(stages, "download_fit", lambda ctx, r: STAGES_FIT)
    icu = FakeIcu(fail_replace=True)
    stub = act("123", T0, 2, source="STRAVA", has_hr=False, has_streams=False)
    sync.upload_ride(icu, None, merge.Action("upload_ride", "", sess(mins=5), stub, RideFile("s1", T0, 120)))
    assert icu.calls == [("replace", "123"), ("upload", None)]


def _records(fit):
    with fitdecode.FitReader(io.BytesIO(fit)) as r:
        return [f for f in r if isinstance(f, fitdecode.FitDataMessage)]


def test_hr_only_fit_roundtrip():
    msgs = _records(fitwriter.hr_only_fit(sess(label="Yoga", mins=5)))
    recs = [m for m in msgs if m.name == "record"]
    assert len(recs) == 301 and recs[0].get_value("heart_rate") == 120
    [session] = [m for m in msgs if m.name == "session"]
    assert session.get_value("sub_sport") == "yoga"


def test_ride_with_hr_keeps_power():
    out = [m for m in _records(fitwriter.ride_with_hr(STAGES_FIT, sess(mins=5))) if m.name == "record"]
    assert out[10].get_value("power") == 210 and out[10].get_value("heart_rate") == 120


def test_parse_myzone_csv():
    from pathlib import Path

    from app import myzone_csv

    text = (Path(__file__).parent / "data" / "myzone_activity_sample.csv").read_text()
    a, b = myzone_csv.parse(text)
    assert a.activity == "Wattbike session, with comma"
    assert a.start.isoformat() == "2026-12-11T20:05:00+00:00" and a.duration_s == 660
    assert a.hr[0] == (0, 100) and a.hr[-1] == (600, 110) and len(a.hr) == 11
    assert b.activity == "Blaze (Demi)" and b.start.hour == 6 and b.hr[2] == (120, 122)
    # per-minute samples are held between minutes
    assert fitwriter.hr_at(b.hr, 150) == 122


def test_parse_myzone_csv_summer_time():
    from app import myzone_csv

    text = (
        "Start,End,,,MEPs,Duration\r\n7:00 AM,7:01 AM,Run,1,1,1,0,0,0,0,0,2026-07-01\r\n\r\n"
        "Time,hr\r\n2026-07-01 07:00,100\r\n"
    )
    [s] = myzone_csv.parse(text)
    assert s.start.isoformat() == "2026-07-01T07:00:00+01:00"


class FakeResp:
    def __init__(self, status=200, text="", headers=None):
        self.status, self._text = status, text
        self.ok = 200 <= status < 300
        self.headers = headers or {"content-type": "application/json"}

    def text(self):
        return self._text

    def json(self):
        import json

        return json.loads(self._text)


class FakeRequest:
    def __init__(self, csv_text):
        self.csv_text, self.calls = csv_text, []

    def get(self, url, params=None, max_redirects=None):
        self.calls.append((url, params))
        if "movecalendar" in url:
            return FakeResp(text='{"data": []}')
        if "movesbyrangecsv" in url:
            return FakeResp(text=self.csv_text, headers={"content-type": "text/csv"})
        if "movesbyrange" in url:
            return FakeResp(text='{"data": [{"sStart": "2026-12-11 06:17:00", "activityType": "HIIT"}]}')
        return FakeResp(404)


def test_fetch_sessions_uses_csv_and_types():
    from pathlib import Path

    from app import myzone

    req = FakeRequest((Path(__file__).parent / "data" / "myzone_activity_sample.csv").read_text())
    ctx = type("Ctx", (), {"request": req})()
    a, b = myzone.fetch_sessions(ctx, date(2026, 12, 11), date(2026, 12, 11))
    assert b.activity_type == "HIIT" and a.activity_type is None
    assert (
        "https://moves.myzone.org/sessioncsv/movesbyrangecsv.php",
        {"start": "2026-12-11", "end": "2026-12-11"},
    ) in req.calls


def test_csv_name_with_unquoted_comma_and_24h_time():
    from app import myzone_csv

    text = (
        "Start,End,,,MEPs,Duration,Time in Zone,Average Effort,Average Heart Rate,Calories,"
        "Peak Heart Rate,Date,Z0,Z1,Z2,Z3,Z4,Z5,M0,M1,M2,M3,M4,M5,Class,\r\n"
        "5:57 PM,7:40 PM,Cyclone, then Blaze,1000001,159,103,90,70%,130,900,170,2026-12-10,"
        "1,2,3,4,5,6,0,0,0,0,0,0,0\r\n\r\nTime,hr\r\n2026-12-10 17:57,100\r\n2026-12-10 17:58,101\r\n"
    )
    [s] = myzone_csv.parse(text)
    assert s.activity == "Cyclone, then Blaze"
    assert s.start.hour == 17 and s.start.minute == 57 and s.duration_s == 103 * 60
    assert s.hr == [(0, 100), (60, 101)]


def test_belt_left_on_covers_two_activities():
    long = sess(mins=110)  # 18:00-19:50, belt worn for a cycle class then Blaze
    stages_ride = act("i10", T0 + timedelta(minutes=1), 44, source="UPLOAD", has_hr=False)
    hevy = act("i11", T0 + timedelta(minutes=60), 45, source="MANUAL", has_hr=False, has_streams=False)
    coros = act("i12", T0 + timedelta(minutes=50), 8, source="COROS", has_hr=True)
    out = merge.plan([long], [], [stages_ride, hevy, coros])
    assert [(a.kind, a.activity.id) for a in out] == [("add_hr", "i10"), ("skip", "i12"), ("add_hr_manual", "i11")]
    manual = out[2].session  # clipped to the Hevy entry's window
    assert manual.start == hevy.start and manual.hr[0] == (0, 120 + 60)
    assert len({sync._key(a) for a in out}) == 3


def test_belt_left_on_covers_two_stages_rides():
    long = sess(mins=100)
    r1, r2 = RideFile("s1", T0, 45 * 60), RideFile("s2", T0 + timedelta(minutes=50), 45 * 60)
    out = merge.plan([long], [r1, r2], [])
    assert [(a.kind, a.ride.source_id) for a in out] == [("upload_ride", "s1"), ("upload_ride", "s2")]


def test_sport_from_name_before_type():
    s = sess(label="Reformer Refine (Beth)")
    s.activity_type = "Other"
    assert fitwriter.sport_for_session(s)[1].name == "PILATES"


def _tt():
    from app.timetable import Timetable

    day = {
        "2026-12-10": [
            {"start": "18:00", "minutes": 45, "name": "CYCLONE", "instructors": ["Sam Smith"], "type": "Cycling"},
            {
                "start": "18:00",
                "minutes": 45,
                "name": "CYCLONE On Screen - Virtual",
                "instructors": ["Virtual"],
                "type": "Virtual Cycling",
            },
            {"start": "18:50", "minutes": 45, "name": "Blaze", "instructors": ["Demi Osborne"], "type": "HIIT"},
            {"start": "20:00", "minutes": 60, "name": "Yoga", "instructors": ["Jo Bloggs"], "type": "Holistic"},
        ]
    }
    return Timetable(day, tz="UTC")


def test_timetable_splits_belt_left_on_myzone_only_session():
    t0 = datetime(2026, 12, 10, 17, 58, tzinfo=UTC)
    s = sess(start=t0, mins=100, label="Cyclone and Blaze")  # 17:58-19:38
    out = merge.plan([s], [], [], _tt())
    assert [a.kind for a in out] == ["upload_hr_only", "upload_hr_only"]
    a, b = out
    assert a.session.activity == "CYCLONE (Sam)" and a.session.start == t0
    assert b.session.activity == "Blaze (Demi)" and b.session.start.hour == 18 and b.session.start.minute == 50
    assert b.session.end == s.end and b.session.hr[0][0] == 0
    assert fitwriter.sport_for_session(b.session)[1].name == "HIIT"
    assert len({sync._key(x) for x in out}) == 2


def test_timetable_keeps_single_class_with_title():
    t0 = datetime(2026, 12, 10, 18, 48, tzinfo=UTC)
    [a] = merge.plan([sess(start=t0, mins=50, label="Blaze (Demi)")], [], [], _tt())
    assert a.kind == "upload_hr_only" and a.session.activity == "Blaze (Demi)"
    assert a.session.activity_type == "HIIT"


def test_timetable_past_day_uses_same_weekday_estimate():
    from app.timetable import Timetable

    t = Timetable({"2026-12-10": _tt().cache["2026-12-10"]}, tz="UTC")
    [c, *_] = t.classes_on(date(2026, 12, 3))  # a Thursday a week earlier
    assert c.estimated and c.start.day == 3 and c.start.hour == 18


def test_timetable_fetch_and_cache(tmp_path):
    from app.timetable import Timetable

    class R:
        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

        def raise_for_status(self):
            pass

    class Http:
        def get(self, url, headers=None, timeout=None):
            if url.endswith("class-types"):
                return R({"classTypes": [{"classTypeId": 51, "classTypeName": "HIIT"}]})
            return R(
                {
                    "sessionsDetails": [
                        {
                            "date": "2026-12-12",
                            "startTime": "08:30",
                            "duration": 45,
                            "name": "Blaze",
                            "instructorNames": ["Demi Osborne"],
                            "classTypeId": 51,
                            "status": "active",
                        }
                    ]
                }
            )

    p = tmp_path / "tt.json"
    t = Timetable.load(p, http=Http())
    [c] = t.classes_on(date(2026, 12, 12))
    assert c.label == "Blaze (Demi)" and c.class_type == "HIIT" and p.exists()


def test_no_split_when_title_names_one_thing():
    t0 = datetime(2026, 12, 10, 17, 58, tzinfo=UTC)
    out = merge.plan([sess(start=t0, mins=100, label="Wattbike sweet spot")], [], [], _tt())
    assert len(out) == 1 and out[0].session.activity == "Wattbike sweet spot"


def test_generic_title_split_by_timetable_alone():
    t0 = datetime(2026, 12, 10, 17, 58, tzinfo=UTC)
    out = merge.plan([sess(start=t0, mins=100, label="Evening Move")], [], [], _tt())
    assert [a.session.activity for a in out] == ["CYCLONE (Sam)", "Blaze (Demi)"]


def test_belt_left_on_remainder_after_stages_ride_becomes_own_workout():
    t0 = datetime(2026, 12, 10, 17, 58, tzinfo=UTC)
    s = sess(start=t0, mins=100, label="Hyroxness + GymUno, Cyclone (Kelly), Blaze (Demi)")
    ride = Activity(
        "i20", datetime(2026, 12, 10, 18, 0, tzinfo=UTC), 45 * 60, "Ride", "UPLOAD", None, False, True, "Cyclone"
    )
    out = merge.plan([s], [], [ride], _tt())
    assert [(a.kind, a.activity.id if a.activity else None) for a in out] == [
        ("add_hr", "i20"),
        ("upload_hr_only", None),
    ]
    rest = out[1].session
    assert rest.activity == "Blaze (Demi)" and rest.activity_type == "HIIT"
    assert rest.start.hour == 18 and rest.start.minute == 45 and rest.end == s.end
    assert len({sync._key(a) for a in out}) == 2


def test_short_gaps_between_activities_are_ignored():
    s = sess(mins=60)
    a1 = act("i30", T0 + timedelta(minutes=2), 53, source="UPLOAD", has_hr=False)
    out = merge.plan([s], [], [a1])
    assert kinds(out) == ["add_hr"]


def test_estimated_timetable_needs_title_to_name_class():
    from app.timetable import Timetable

    t = Timetable({"2026-12-10": _tt().cache["2026-12-10"]}, tz="UTC")
    t0 = datetime(2026, 12, 3, 18, 50, tzinfo=UTC)  # a week earlier: estimated
    [a] = merge.plan([sess(start=t0, mins=45, label="PT - Tom")], [], [], t)
    assert a.session.activity == "PT - Tom" and not a.session.activity_type
    assert "timetable" not in a.reason
    [b] = merge.plan([sess("m2", start=t0, mins=45, label="Workout")], [], [], t)
    assert b.session.activity == "Workout" and "timetable" not in b.reason
    [c] = merge.plan([sess("m3", start=t0, mins=45, label="Blaze")], [], [], t)
    assert c.session.activity_type == "HIIT" and "estimated" in c.reason


def test_hr_only_upload_sets_name_and_type():
    icu = FakeIcu()
    s = sess(label="Blaze (Demi)")
    a = merge.Action("upload_hr_only", "", s)
    assert 'name "Blaze (Demi)", type HighIntensityIntervalTraining' in a.describe()
    sync.apply(icu, None, a)
    assert icu.calls[-1] == ("update", "i99", {"name": "Blaze (Demi)", "type": "HighIntensityIntervalTraining"})


def test_existing_activity_name_type_shown_unchanged():
    a = _manual_action()
    assert 'name "Bulgarians" and type WeightTraining unchanged' in a.describe()


def test_ride_with_hr_keeps_original_sport():
    out = fitwriter.ride_with_hr(STAGES_FIT, sess(mins=5))
    assert fitwriter.read_sport(out) == fitwriter.read_sport(STAGES_FIT)


def test_dry_run_never_writes_state(tmp_path, monkeypatch):
    from app import myzone
    from app.config import Config
    from app.state import State

    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess(start=T0 - timedelta(days=1))])
    coros = act("i1", T0 - timedelta(days=1), 45)  # has HR -> skip

    class Icu(FakeIcu):
        def activities(self, a, b):
            return [coros]

    cfg = Config(
        myzone_email="x",
        myzone_password="y",
        intervals_athlete_id="i",
        intervals_api_key="k",
        dry_run=True,
        club_id=0,
        data_dir=str(tmp_path),
        share_dir=str(tmp_path),
        state_file=str(tmp_path / "state.json"),
    )
    st = State(cfg.state_file)
    out = sync.run_once(cfg, Icu(), None, st, today=T0.date())
    assert kinds(out) == ["skip"] and not (tmp_path / "state.json").exists() and not st.data["done"]


def test_old_dry_run_skips_cleared_from_state(tmp_path):
    import json

    from app.state import State

    p = tmp_path / "state.json"
    p.write_text(
        json.dumps({"done": {"myzone:a:i1": {"result": "skipped"}, "myzone:b:new": {"result": "uploaded i5"}}})
    )
    st = State(str(p))
    assert list(st.data["done"]) == ["myzone:b:new"]
    assert json.loads(p.read_text())["schema"] == 2


def test_cyclone_is_indoor_ride():
    icu = FakeIcu()
    a = merge.Action("upload_hr_only", "", sess(label="Cyclone (Kelly)"))
    assert "type Ride (indoor)" in a.describe()
    sync.apply(icu, None, a)
    assert icu.calls[-1] == ("update", "i99", {"name": "Cyclone (Kelly)", "type": "Ride", "trainer": True})


def _cfg(tmp_path, **kw):
    from app.config import Config

    base = {
        "myzone_email": "x",
        "myzone_password": "y",
        "intervals_athlete_id": "i",
        "intervals_api_key": "k",
        "dry_run": False,
        "club_id": 0,
        "data_dir": str(tmp_path),
        "share_dir": str(tmp_path),
        "state_file": str(tmp_path / "state.json"),
        "backfill_from": "2026-01-01",
    }
    base.update(kw)
    return Config(**base)


class WindowIcu(FakeIcu):
    def __init__(self, acts=()):
        super().__init__()
        self.acts = list(acts)
        self.windows = []

    def activities(self, a, b):
        self.windows.append(a)
        return self.acts


def test_backfill_once_then_recent_window(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    asked = []
    monkeypatch.setattr(
        myzone, "fetch_sessions", lambda ctx, a, b, *x, **k: asked.append((a, b)) or [sess(f"m{a}", label="Blaze")]
    )
    cfg, st = _cfg(tmp_path), State(str(tmp_path / "state.json"))
    today = date(2026, 12, 12)
    sync.run_once(cfg, WindowIcu(), None, st, today=today)
    assert asked[0][0] == date(2026, 1, 1) and asked[-1][1] == today and len(asked) == 12
    assert st.data["backfilled_from"] == "2026-01-01"
    asked.clear()
    sync.run_once(cfg, WindowIcu(), None, State(str(tmp_path / "state.json")), today=today)
    assert asked == [(date(2026, 12, 9), today)]


def test_dry_run_backfills_every_time(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    asked = []
    monkeypatch.setattr(myzone, "fetch_sessions", lambda ctx, a, b, *x, **k: asked.append(a) or [])
    cfg = _cfg(tmp_path, dry_run=True)
    sync.run_once(cfg, WindowIcu(), None, State(cfg.state_file), today=date(2026, 12, 12))
    assert asked[0] == date(2026, 1, 1) and not (tmp_path / "state.json").exists()


def test_unnamed_session_waits_for_a_name(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    now = T0 + timedelta(hours=10)
    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess(label="Move"), sess("m2", label="Blaze")])
    cfg = _cfg(tmp_path, dry_run=True)
    out = sync.run_once(cfg, WindowIcu(), None, State(cfg.state_file), today=T0.date(), now=now)
    assert [a.session.activity for a in out] == ["Blaze"]
    out = sync.run_once(cfg, WindowIcu(), None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=50))
    assert sorted(a.session.activity for a in out) == ["Blaze", "Move"]


def test_rename_in_myzone_updates_created_workout(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    title = ["Blaze"]
    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess(label=title[0])])
    cfg, icu = _cfg(tmp_path), WindowIcu()
    sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=4))
    assert icu.calls[-1] == ("update", "i99", {"name": "Blaze", "type": "HighIntensityIntervalTraining"})
    title[0] = "Yoga (Sarah)"
    icu.calls.clear()
    out = sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=20))
    assert out == [] and icu.calls == [("update", "i99", {"name": "Yoga (Sarah)", "type": "Yoga"})]
    icu.calls.clear()  # same title again: nothing to do
    sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=21))
    assert icu.calls == []
    title[0] = "Pilates"  # after 48 h a rename is no longer followed
    sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=60))
    assert icu.calls == []


def test_agreed_class_types():
    lab = lambda n: fitwriter.icu_label(*fitwriter.sport_for(n))
    assert lab("Meditation") == "Other" and lab("SPIRIT & Sound Bath") == "Other"
    assert lab("SPIRIT Breathwork") == "Yoga" and lab("Aqua") == "Swim"
    assert lab("Gym Floor Thirty") == "WeightTraining" and lab("Zumba®") == "Workout"
    assert fitwriter.hr_only_fit(sess(label="Meditation"))  # FIT writes with the meditation sport


def test_quiet_hours():
    from app.main import quiet_wait

    d = lambda h, m: datetime(2026, 12, 13, h, m)
    assert quiet_wait("00:00-05:50", d(3, 0)) == timedelta(hours=2, minutes=50)
    assert quiet_wait("00:00-05:50", d(5, 50)) is None and quiet_wait("00:00-05:50", d(23, 59)) is None
    assert quiet_wait("23:00-06:00", d(23, 30)) == timedelta(hours=6, minutes=30)
    assert quiet_wait("", d(3, 0)) is None


def test_minute_hr_placed_mid_minute_and_interpolated():
    mz = [(0, 100), (60, 110), (120, 130)]  # HH:MM values = average of the minute starting then
    assert fitwriter.hr_at(mz, 0) == 100 and fitwriter.hr_at(mz, 30) == 100  # first half held
    assert fitwriter.hr_at(mz, 60) == 105 and fitwriter.hr_at(mz, 90) == 110  # straight line
    assert fitwriter.hr_at(mz, 150) == 130 and fitwriter.hr_at(mz, 180) == 130
    assert fitwriter.hr_at(mz, 181) is None and fitwriter.hr_at(mz, -1) is None


def test_missing_minutes_are_not_bridged():
    mz = [(0, 100), (60, 100), (300, 150), (360, 150)]
    assert fitwriter.hr_at(mz, 110) == 100 and fitwriter.hr_at(mz, 200) is None
    assert fitwriter.hr_at(mz, 300) == 150


def test_ride_with_hr_keeps_every_original_message():
    def load(b):
        return [
            (f.name, {x.name: x.value for x in f.fields if x.value is not None and x.name != "heart_rate"})
            for f in _records(b)
        ]

    s = HrSession("m", T0, 180, "Cyclone", [(0, 100), (60, 110), (120, 120)])
    out = fitwriter.ride_with_hr(STAGES_FIT, s)
    assert load(out) == load(STAGES_FIT)
    recs = [m for m in _records(out) if m.name == "record"]
    assert [r.get_value("heart_rate") for r in recs[29:32]] == [100, 100, 100]
    assert recs[60].get_value("heart_rate") == 105


def test_activity_with_only_local_start_time_is_aware():
    a = parse_activity(
        {
            "id": "i5",
            "start_date_local": "2026-07-01T07:00:00",
            "elapsed_time": 600,
            "source": "MANUAL",
            "type": "WeightTraining",
        }
    )
    assert a.start.isoformat() == "2026-07-01T07:00:00+01:00"
    ride = RideFile("s1", datetime(2026, 7, 1, 6, 0, tzinfo=UTC), 600)
    merge.plan([], [ride], [a])  # no naive/aware TypeError


def test_overlap_tolerates_naive_times():
    naive = datetime(2026, 12, 7, 18, 0)
    assert merge.overlap_ratio(naive, naive + timedelta(minutes=10), T0, T0 + timedelta(minutes=10)) == 1.0


class _Resp:
    def __init__(self, text, ok=True):
        self._t, self.ok, self.status, self.headers = text, ok, 200, {"content-type": "text/csv"}

    def text(self):
        return self._t

    def json(self):
        import json

        return json.loads(self._t)


CSV_ONE = (
    "Start,End,,,MEPs,Duration,Time in Zone,Average Effort,Average Heart Rate,Calories,Peak Heart Rate,Date\r\n"
    "10:39 AM,11:29 AM,Rhythm (Jess),1,171,50,47,80%,140,705,167,2026-12-12\r\n\r\nTime,hr\r\n"
    "2026-12-12 10:39,103\r\n2026-12-12 10:40,105\r\n"
)


def test_myzone_stale_session_signs_in_again(monkeypatch):
    from app import myzone

    logins = []

    class Req:
        def __init__(self):
            self.fresh = False

        def get(self, url, params=None, max_redirects=None):
            if "movecalendar" in url:
                return _Resp('{"data": []}')
            if "movesbyrange/" in url:
                return _Resp('{"data": [{"sStart": "2026-12-12 10:39:00", "activityType": "Indoor Cycling"}]}')
            return _Resp(CSV_ONE if self.fresh else "")

    class Ctx:
        def __init__(self):
            self.request = Req()

        def clear_cookies(self):
            pass

    ctx = Ctx()
    monkeypatch.setattr(
        myzone,
        "sign_in",
        lambda c, e, p, force=False: logins.append(force) or (setattr(c.request, "fresh", True) if force else None),
    )
    [s] = myzone.fetch_sessions(ctx, date(2026, 12, 1), date(2026, 12, 12))
    assert logins == [False, True] and s.activity == "Rhythm (Jess)" and s.activity_type == "Indoor Cycling"


def test_myzone_signed_in_needs_calendar_list():
    from app import myzone

    class Ctx:
        def __init__(self, body):
            self.request = type("R", (), {"get": lambda _s, *a, **k: _Resp(body)})()

    assert myzone._signed_in(Ctx('{"data": [{"date": "2026-12-01"}]}'))
    assert not myzone._signed_in(Ctx('{"data": false}')) and not myzone._signed_in(Ctx("<html>"))


def test_backfill_not_marked_done_when_myzone_empty(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [])
    cfg = _cfg(tmp_path)
    st = State(cfg.state_file)
    sync.run_once(cfg, WindowIcu(), None, st, today=date(2026, 12, 12))
    assert "backfilled_from" not in st.data


def _ctx(csv_text, moves_text):
    class Req:
        def get(self, url, params=None, max_redirects=None):
            if "movecalendar" in url:
                return _Resp('{"data": []}')
            if "movesbyrange/" in url:
                return _Resp(moves_text)
            return _Resp(csv_text)

    class Ctx:
        request = Req()

        def clear_cookies(self):
            pass

    return Ctx()


def test_no_myzone_sessions_is_fine(monkeypatch):
    from app import myzone, myzone_csv

    monkeypatch.setattr(myzone, "sign_in", lambda *a, **k: None)
    for csv_text, moves in [
        ("", '{"data": []}'),
        ("", '{"data": false}'),
        ("", "{}"),
        ("", "not json"),
        ("Start,End,,,MEPs\r\n", '{"data": []}'),
        ("No moves found", '{"data": []}'),
    ]:
        assert myzone.fetch_sessions(_ctx(csv_text, moves), date(2026, 12, 1), date(2026, 12, 3)) == []
    assert myzone_csv.parse("") == [] and myzone_csv.parse("\r\n\r\n") == []


def test_quiet_days_run_without_crash(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [])
    cfg = _cfg(tmp_path)
    st = State(cfg.state_file)
    st.data["backfilled_from"] = "2026-01-01"  # ongoing run, last 3 days only
    assert sync.run_once(cfg, WindowIcu([act("i1", T0, 30)]), None, st, today=date(2026, 12, 12)) == []
    assert st.data["backfilled_from"] == "2026-01-01"


def test_one_bad_month_does_not_lose_the_rest(tmp_path, monkeypatch):
    from app import myzone

    def fetch(ctx, a, b, *x, **k):
        if a.month == 3:
            raise RuntimeError("boom")
        return [sess(f"m{a}", start=datetime(a.year, a.month, a.day, 18, tzinfo=UTC))]

    monkeypatch.setattr(myzone, "fetch_sessions", fetch)
    out = sync._myzone_sessions(_cfg(tmp_path), None, date(2026, 1, 1), date(2026, 12, 12))
    assert len(out) == 11


def test_naive_start_date_is_read_as_utc():
    from app.intervals import _dt

    assert _dt("2026-12-11T20:05:00").isoformat() == "2026-12-11T20:05:00+00:00"
    assert _dt("2026-07-01T07:00:00", "Europe/London").isoformat() == "2026-07-01T07:00:00+01:00"


def test_new_activities_show_start_and_end_in_uk_time():
    s = sess(start=datetime(2026, 7, 1, 17, 0, tzinfo=UTC), mins=45, label="Blaze")
    assert merge.Action("upload_hr_only", "", s).describe().startswith("Wed 01 Jul 18:00-18:45 Blaze")
    ride = RideFile("s1", datetime(2026, 12, 7, 18, 0, 58, tzinfo=UTC), 2614)
    assert merge.Action("upload_ride", "", None, None, ride).describe().startswith("Mon 07 Dec 18:00-18:44")
    a = act("i1", T0, 30)
    assert merge.Action("add_hr", "", sess(), a).describe().startswith("Mon 07 Dec 18:00-18:30 Cycling")


def _hr_session(sid, start, profile, label):
    """Per-minute Myzone-style session from [(minutes, bpm), ...] blocks."""
    hr, t = [], 0
    for mins, bpm in profile:
        for _ in range(mins):
            hr.append((t, bpm))
            t += 60
    return HrSession(sid, start, t, label, hr)


def test_travel_between_matched_activities_is_not_a_workout():
    # 1 Jan: belt on 08:33-11:19; Coros parkrun 09:05-09:33 and TrainerRoad Wattbike 11:19-12:20
    t0 = datetime(2026, 1, 1, 8, 33, tzinfo=UTC)
    s = _hr_session(
        "m",
        t0,
        [(32, 85), (28, 165), (106, 95), (60, 140)],
        "Southsea Parkrun, Wattbike Trainerroad 1h Sweetspot 8x3:30",
    )
    run = Activity("i1", t0 + timedelta(minutes=32), 28 * 60, "Run", "COROS", None, True, True, "Southsea parkrun")
    ride = Activity("i2", t0 + timedelta(minutes=166), 60 * 60, "VirtualRide", "UPLOAD", None, True, True, "Eichorn")
    out = merge.plan([s], [], [run, ride])
    assert [a.kind for a in out] == ["skip", "skip", "skip", "skip"]
    gap_skips = [a for a in out if "not a workout" in a.reason]
    assert len(gap_skips) == 2 and "median HR 85" in gap_skips[0].reason and "median HR 95" in gap_skips[1].reason
    assert not any(a.kind == "upload_hr_only" for a in out)


def test_unnamed_gap_with_sustained_hr_is_kept():
    t0 = datetime(2026, 1, 3, 9, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(30, 150), (30, 145)], "Parkrun")
    run = Activity("i1", t0, 30 * 60, "Run", "COROS", None, True, True, "Parkrun")
    out = merge.plan([s], [], [run])
    kept = [a for a in out if a.kind == "upload_hr_only"]
    assert len(kept) == 1 and kept[0].session.activity == "Myzone workout" and "looks like a workout" in kept[0].reason


def test_leftover_parts_match_by_type_and_name():
    run = Activity("i1", T0, 60, "Run", "COROS", None, True, True, "Morning run")
    ride = Activity("i2", T0, 60, "VirtualRide", "UPLOAD", None, True, True, "Eichorn")
    assert merge._leftover_parts("Southsea Parkrun, Wattbike sweet spot, BodyPump (Yuliya)", [run, ride]) == [
        "BodyPump (Yuliya)"
    ]
    assert merge._leftover_parts("Cyclone (Kelly), Blaze (Demi)", [], rides=1) == ["Blaze (Demi)"]


def test_gap_judged_against_z2():
    # parkrun matched; then 8 minutes rowing hard, then 20 minutes standing around
    t0 = datetime(2026, 1, 3, 9, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(30, 150), (8, 135), (20, 95)], "Parkrun")
    run = Activity("i1", t0, 30 * 60, "Run", "COROS", None, True, True, "Parkrun")
    out = merge.plan([s], [], [run], z2=128)
    [kept] = [a for a in out if a.kind == "upload_hr_only"]
    assert "8 of 28 min at 128+ bpm (Z2)" in kept.reason
    out = merge.plan([s], [], [run], z2=140)
    assert not [a for a in out if a.kind == "upload_hr_only"]
    assert any("not a workout" in a.reason and "(Z2)" in a.reason for a in out)


def test_named_short_row_after_run_is_its_own_workout():
    t0 = datetime(2026, 1, 3, 9, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(30, 150), (8, 160)], "Parkrun, 2K row")
    run = Activity("i1", t0, 30 * 60, "Run", "COROS", None, True, True, "Parkrun")
    [_, row] = merge.plan([s], [], [run], z2=128)
    assert row.kind == "upload_hr_only" and row.session.activity == "2K row" and row.session.duration_s == 480


def test_z2_floor_from_sport_settings():
    from app.intervals import Intervals

    class Http:
        def get(self, url, **k):
            body = {
                "sportSettings": [
                    {"types": ["Ride", "VirtualRide"], "hr_zones": [130, 150, 170]},
                    {"types": ["Run"], "hr_zones": [127, 147, 160]},
                ]
            }
            return type("R", (), {"status_code": 200, "json": lambda _s: body, "raise_for_status": lambda _s: None})()

    icu = Intervals("i1", "k")
    icu.http = Http()
    assert icu.z2_floor() == 128


def _tt_jan():
    from app.timetable import Timetable

    # an upcoming Thursday, so 8 Jan uses it as an estimate
    day = {
        "2026-12-10": [
            {
                "start": "18:00",
                "minutes": 45,
                "name": "Total Body Workout",
                "instructors": ["Yuliya K"],
                "type": "Strength",
            },
            {
                "start": "19:30",
                "minutes": 60,
                "name": "BODYPUMP",
                "instructors": ["Yuliya K"],
                "type": "Strength & Conditioning",
            },
        ]
    }
    return Timetable(day, tz="UTC")


def test_leftover_parts_named_in_title_order():
    t0 = datetime(2026, 1, 8, 17, 56, tzinfo=UTC)
    s = _hr_session(
        "m",
        t0,
        [(90, 150), (4, 90), (66, 130), (34, 140)],
        "Hyroxness (Gary), BodyPump (Yuliya), Wattbike Trainerroad 30m Endurance",
    )
    wattbike = Activity(
        "i9", t0 + timedelta(minutes=160), 34 * 60, "VirtualRide", "UPLOAD", None, True, True, "Endurance"
    )
    out = merge.plan([s], [], [wattbike], _tt_jan(), z2=120)
    new = [a for a in out if a.kind == "upload_hr_only"]
    assert [a.session.activity for a in new] == ["Hyroxness (Gary)", "BodyPump (Yuliya)"]
    assert [fitwriter.icu_label(*fitwriter.sport_for_session(a.session)) for a in new] == [
        "Crossfit",
        "WeightTraining",
    ]
    hy, bp = new
    assert hy.session.start == t0 and bp.session.start == datetime(2026, 1, 8, 19, 30, tzinfo=UTC)
    assert bp.session.end == wattbike.start  # never overlaps the Wattbike ride
    assert "estimated" in bp.reason


def test_leftover_parts_split_at_hr_dip_without_timetable():
    t0 = datetime(2026, 1, 8, 17, 56, tzinfo=UTC)
    s = _hr_session("m", t0, [(40, 150), (5, 85), (45, 130), (30, 140)], "Hyrox, Kettlebells, Wattbike")
    wattbike = Activity("i9", t0 + timedelta(minutes=90), 30 * 60, "VirtualRide", "UPLOAD", None, True, True, "Ride")
    new = [a for a in merge.plan([s], [], [wattbike]) if a.kind == "upload_hr_only"]
    assert [a.session.activity for a in new] == ["Hyrox", "Kettlebells"]
    dip = new[1].session.start
    assert t0 + timedelta(minutes=40) <= dip <= t0 + timedelta(minutes=45)


def test_gaps_on_either_side_take_their_own_parts():
    t0 = datetime(2026, 12, 5, 10, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(45, 130), (30, 110), (45, 90)], "Rhythm (Jess), Split squats, Yoga (Sarah)")
    hevy = Activity(
        "i3", t0 + timedelta(minutes=45), 30 * 60, "WeightTraining", "MANUAL", None, False, False, "Split squats"
    )
    new = [a for a in merge.plan([s], [], [hevy]) if a.kind == "upload_hr_only"]
    assert [(a.session.activity, a.session.start.hour, a.session.start.minute) for a in new] == [
        ("Rhythm (Jess)", 10, 0),
        ("Yoga (Sarah)", 11, 15),
    ]


def test_one_title_part_never_splits_into_two_classes():
    t0 = datetime(2026, 1, 8, 17, 56, tzinfo=UTC)
    out = merge.plan([_hr_session("m", t0, [(150, 130)], "BodyPump (Yuliya)")], [], [], _tt_jan())
    assert [a.session.activity for a in out] == ["BodyPump (Yuliya)"]


def test_hyrox_new_workout_is_crossfit_with_tag():
    icu = FakeIcu()
    a = merge.Action("upload_hr_only", "", sess(label="Hyroxness (Gary)"))
    assert "type Crossfit, tags Hyrox" in a.describe()
    sync.apply(icu, None, a)
    assert icu.calls[-1] == ("update", "i99", {"name": "Hyroxness (Gary)", "tags": ["Hyrox"], "type": "Crossfit"})


def test_existing_activity_gets_hyrox_tag_only_when_title_says_so():
    t0 = datetime(2026, 12, 1, 18, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(60, 150)], "Hyrox sim")
    coros = Activity("i7", t0, 60 * 60, "Workout", "COROS", None, True, True, "Evening Workout")
    coros.tags = ["gym"]
    out = merge.plan([s], [], [coros])
    [tag] = [a for a in out if a.kind == "add_tag"]
    assert tag.tags == ["Hyrox"] and 'name "Evening Workout" and type Workout unchanged' in tag.describe()
    icu = FakeIcu()
    sync.apply(icu, None, tag)
    assert icu.calls == [("update", "i7", {"tags": ["Hyrox", "gym"]})]
    assert sync._key(tag) == "tag:i7:Hyrox"
    coros.tags = ["Hyrox"]  # already tagged: nothing to do
    assert not [a for a in merge.plan([s], [], [coros]) if a.kind == "add_tag"]
    plain = _hr_session("m2", t0, [(60, 150)], "Circuits")
    assert not [a for a in merge.plan([plain], [], [coros]) if a.kind == "add_tag"]


def test_comment_parts_do_not_make_workouts():
    # "Salted Crisps" is a comment, not a workout: the gap after the run is judged on HR
    t0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    s = _hr_session("m", t0, [(40, 150), (30, 80)], "Run 9k with Rick, Salted Crisps")
    run = Activity("i1", t0, 40 * 60, "Run", "COROS", None, True, True, "Morning Run")
    out = merge.plan([s], [], [run], z2=135)
    assert not [a for a in out if a.kind == "upload_hr_only"]
    assert any("not a workout" in a.reason for a in out)


def test_scattered_hr_is_not_a_workout_but_a_solid_block_is_kept_trimmed():
    t0 = datetime(2026, 6, 2, 9, 0, tzinfo=UTC)
    run = Activity("i1", t0, 30 * 60, "Run", "COROS", None, True, True, "Run")
    scattered = [(30, 150)] + [(3, 140), (5, 80)] * 10  # 30 min above Z2 in total, never 7 in a row
    out = merge.plan([_hr_session("m", t0, scattered, "Run")], [], [run], z2=135)
    assert not [a for a in out if a.kind == "upload_hr_only"]
    solid = [(30, 150), (20, 80), (10, 150), (20, 80)]
    [kept] = [
        a for a in merge.plan([_hr_session("m2", t0, solid, "Run")], [], [run], z2=135) if a.kind == "upload_hr_only"
    ]
    assert kept.session.start == t0 + timedelta(minutes=49) and kept.session.end == t0 + timedelta(minutes=61)
    assert "longest stretch 10 of 50 min" in kept.reason


def test_split_part_too_short_is_skipped():
    # only 10 minutes before the Wattbike for two named parts: neither can be a 7-minute workout
    t0 = datetime(2026, 1, 8, 17, 56, tzinfo=UTC)
    s = _hr_session("m", t0, [(10, 150), (30, 140)], "Hyrox, Kettlebells, Wattbike")
    wattbike = Activity("i9", t0 + timedelta(minutes=10), 30 * 60, "VirtualRide", "UPLOAD", None, True, True, "Ride")
    out = merge.plan([s], [], [wattbike])
    assert not [a for a in out if a.kind == "upload_hr_only"]
    assert len([a for a in out if "too short" in a.reason]) == 2


def test_walks_and_outdoor_runs():
    lab = lambda n: fitwriter.icu_label(*fitwriter.sport_for(n))
    assert lab("Treads walk") == "Walk" and lab("5k treads") == "Run (indoor)" and lab("Parkrun") == "Run"
    assert lab("2min sprint") == "Run" and lab("6xStrides") == "Run"
    s = sess(label="2min sprint")
    s.activity_type = "Holistic"  # a timetable guess never beats a keyword in the title
    assert fitwriter.icu_label(*fitwriter.sport_for_session(s)) == "Run"


def test_report_shows_each_myzone_session_with_decisions_indented(tmp_path):
    t0 = datetime(2026, 1, 8, 17, 56, tzinfo=UTC)
    s = _hr_session(
        "m",
        t0,
        [(90, 150), (4, 90), (66, 130), (34, 140)],
        "Hyroxness (Gary), BodyPump (Yuliya), Wattbike Trainerroad 30m Endurance",
    )
    s.activity_type = "Gym Workout"
    wattbike = Activity(
        "i9", t0 + timedelta(minutes=160), 34 * 60, "VirtualRide", "UPLOAD", None, True, True, "Endurance"
    )
    out = merge.plan([s], [], [wattbike], _tt_jan(), z2=120)
    assert all(a.origin is s for a in out)
    lines = sync._report_lines(_cfg(tmp_path, dry_run=True), out)
    assert lines[0].startswith('MYZONE Thu 08 Jan 17:56-21:10 "Hyroxness (Gary), BodyPump (Yuliya), Wattbike')
    assert "[Gym Workout]: 194 min, avg HR 140, max 150" in lines[0]
    assert len(lines) == 4 and all(x.startswith("    ") for x in lines[1:])
    # in start-time order: Hyroxness, BodyPump, then the Wattbike ride (already has HR)
    assert lines[1].startswith("    WOULD Thu 08 Jan 17:56-19:30 Hyroxness")
    assert lines[2].startswith("    WOULD Thu 08 Jan 19:30-20:36 BodyPump")
    assert lines[3].startswith("    SKIP  Thu 08 Jan 20:36-21:10 ")


def test_stages_copy_of_an_activity_does_not_take_a_title_part():
    # 2 Jan: Cyclone in intervals.icu (from Stages) and the same ride in Stages Cloud, then Pilates
    t0 = datetime(2026, 1, 2, 10, 33, tzinfo=UTC)
    s = _hr_session("m", t0, [(48, 140), (69, 89)], "Cyclone (Kelly), Pilates (Louise)")
    s.activity_type = "Indoor Cycling"
    cyclone = Activity("i1", t0, 48 * 60, "VirtualRide", "UPLOAD", None, False, True, "CYCLONE")
    ride = RideFile("s1", t0, 48 * 60)
    out = merge.plan([s], [ride], [cyclone], z2=135)
    assert [a.kind for a in out] == ["add_hr", "upload_hr_only"]
    pilates = out[1].session
    assert pilates.activity == "Pilates (Louise)" and pilates.start == t0 + timedelta(minutes=48)
    assert fitwriter.icu_label(*fitwriter.sport_for_session(pilates)) == "Pilates"


def _day_tt(day, classes):
    from app.timetable import Timetable

    return Timetable(
        {day: [{"start": st, "minutes": m, "name": n, "instructors": [i], "type": ""} for st, m, n, i in classes]},
        tz="UTC",
    )


def test_session_abroad_is_read_in_local_time():
    # Venice, 25 Oct: Myzone says 09:41 (Italian time); read as UK time it ends an hour late
    from zoneinfo import ZoneInfo

    uk = ZoneInfo("Europe/London")
    s = _hr_session("m", datetime(2026, 10, 25, 9, 41, tzinfo=uk), [(236, 150), (5, 80)], "Venice Marathon")
    run = Activity("i1", datetime(2026, 10, 25, 8, 41, tzinfo=UTC), 236 * 60, "Run", "COROS", None, True, True)
    run.timezone = "Europe/Rome"
    out = merge.plan([s], [], [run], z2=135)
    assert [a.kind for a in out] == ["skip"]
    assert out[0].origin.start.utcoffset() == timedelta(hours=1)
    home = Activity("i2", datetime(2026, 10, 25, 8, 41, tzinfo=UTC), 236 * 60, "Run", "COROS", None, True, True)
    home.timezone = "Europe/London"  # a day at home: times stay as they are
    assert merge.localise([s], [home])[0].start == s.start


def test_parse_activity_keeps_timezone():
    a = parse_activity({"id": 1, "start_date": "2026-10-25T08:41:31Z", "timezone": "Europe/Rome"})
    assert a is not None and a.timezone == "Europe/Rome"


def test_session_abroad_found_from_local_start_time():
    # the activities list gives no timezone, but start_date_local is an hour ahead of start_date
    from zoneinfo import ZoneInfo

    run = parse_activity(
        {
            "id": "i1",
            "start_date": "2026-10-25T08:41:31Z",
            "start_date_local": "2026-10-25T09:41:31",
            "elapsed_time": 236 * 60,
            "type": "Run",
            "source": "COROS",
            "average_heartrate": 140,
        }
    )
    assert run is not None and run.utc_offset == timedelta(hours=1)
    uk = ZoneInfo("Europe/London")
    s = _hr_session("m", datetime(2026, 10, 25, 9, 41, tzinfo=uk), [(236, 150), (5, 80)], "Venice Marathon")
    assert [a.kind for a in merge.plan([s], [], [run], z2=135)] == ["skip"]
    home = parse_activity({"id": "i2", "start_date": "2026-07-05T08:00:00Z", "start_date_local": "2026-07-05T09:00:00"})
    assert home is not None
    s2 = _hr_session("m2", datetime(2026, 7, 5, 9, 0, tzinfo=uk), [(30, 150)], "Run")
    assert merge.localise([s2], [home])[0].start == s2.start  # BST is home, not abroad


def test_class_names_go_to_the_gap_the_timetable_puts_them_in():
    # 4 Apr: belt on 09:19-13:32, one Coros workout 09:55-10:26; Rhythm and Yoga come after it
    t0 = datetime(2026, 4, 4, 9, 19, tzinfo=UTC)
    s = _hr_session(
        "m", t0, [(36, 140), (31, 130), (79, 140), (15, 80), (52, 75)], "Blaze (Demi), Rhythm (Jess), Yoga (Sarah)"
    )
    coros = Activity("i1", t0 + timedelta(minutes=36), 31 * 60, "Workout", "COROS", None, True, True, "Morning Workout")
    tt = _day_tt(
        "2026-04-04",
        [("09:15", 45, "Blaze", "Demi O"), ("10:30", 45, "RHYTHM", "Jessica"), ("11:45", 60, "Yoga", "Sarah")],
    )
    new = [a for a in merge.plan([s], [], [coros], tt, z2=135) if a.kind == "upload_hr_only"]
    got = [(a.session.activity, f"{a.session.start:%H:%M}-{a.session.end:%H:%M}") for a in new]
    assert got == [("Blaze (Demi)", "09:19-09:55"), ("Rhythm (Jess)", "10:30-11:45"), ("Yoga (Sarah)", "11:45-12:52")]


def test_unplaced_class_name_prefers_the_gap_that_looks_like_a_workout():
    # 29 Aug, no timetable: waiting before Pilates, then Rhythm (hard) between Pilates and Yoga
    t0 = datetime(2026, 8, 29, 8, 36, tzinfo=UTC)
    s = _hr_session(
        "m",
        t0,
        [(50, 70), (59, 75), (5, 90), (50, 145), (28, 80), (60, 65)],
        "Pain Cave Double (Julia), Rhythm (Jess), Yoga (Sarah)",
    )
    pilates = Activity(
        "i1", t0 + timedelta(minutes=50), 59 * 60, "Pilates", "COROS", None, True, True, "Morning Pilates"
    )
    yoga = Activity("i2", t0 + timedelta(minutes=192), 60 * 60, "Yoga", "COROS", None, True, True, "Lunch Yoga")
    out = merge.plan([s], [], [pilates, yoga], z2=135)
    new = [a for a in out if a.kind == "upload_hr_only"]
    assert [(a.session.activity, f"{a.session.start:%H:%M}") for a in new] == [("Rhythm (Jess)", "10:25")]


def test_ride_part_does_not_pair_with_a_run():
    # 8 Dec: Rhythm class (no recording) then a 9-minute treadmill run on the watch
    t0 = datetime(2026, 12, 8, 18, 34, tzinfo=UTC)
    s = _hr_session("m", t0, [(73, 145), (9, 160), (11, 90)], "Rhythm (Chania)")
    run = Activity("i1", t0 + timedelta(minutes=73), 9 * 60, "Run", "COROS", None, True, True, "Evening Run")
    new = [a for a in merge.plan([s], [], [run], z2=135) if a.kind == "upload_hr_only"]
    assert [(a.session.activity, a.session.start, a.session.end) for a in new] == [("Rhythm (Chania)", t0, run.start)]
    # a class logged on the watch under the wrong sport still pairs (Rhythm as Badminton)
    bad = Activity("i2", t0, 73 * 60, "Badminton", "COROS", None, True, True, "Evening Badminton")
    new = [a for a in merge.plan([s], [], [bad], z2=135) if a.kind == "upload_hr_only"]
    assert all(a.session.activity != "Rhythm (Chania)" for a in new)


def test_warm_up_before_the_watch_started_is_not_a_workout():
    # 6 Oct: belt on 18:21, watch started 18:43; 9 minutes of warm-up just before it
    t0 = datetime(2026, 10, 6, 18, 21, tzinfo=UTC)
    s = _hr_session("m", t0, [(13, 85), (9, 140), (46, 140)], "Rhythm (Chania) bonkers time!")
    coros = Activity("i1", t0 + timedelta(minutes=22), 51 * 60, "Badminton", "COROS", None, True, True, "Badminton")
    out = merge.plan([s], [], [coros], z2=135)
    assert not [a for a in out if a.kind == "upload_hr_only"]
    assert any("just before a matched activity" in a.reason for a in out)


def test_first_keyword_decides_the_type():
    lab = lambda n: fitwriter.icu_label(*fitwriter.sport_for(n))
    assert lab("Fresh Bodypump (Yuliya) no cyclone before!") == "WeightTraining"
    assert lab("PT Tom Front Squat, Bulgarians, Farmers, Run Lunges Sled x 4") == "WeightTraining"
    assert lab("Wattbike Trainerroad empty legs attempt") == "Ride (indoor)"  # "empty" is not PT
    assert lab("Rhythm not Blaze #philfail (Jess)") == "Ride (indoor)"
    assert lab("Hyrox ish (500m runs and crap wall balls)") == "Crossfit"


def test_split_uses_each_title_part_once():
    # 7 Jul: the estimated timetable has a second Blaze at 19:30, but the title says Yoga
    t0 = datetime(2026, 7, 7, 17, 50, tzinfo=UTC)
    s = _hr_session("m", t0, [(40, 140), (60, 140), (48, 70)], "Blaze (Tom), Rhythm (Chania), Yoga (Sarah)")
    tt = _day_tt(
        "2026-07-07", [("17:45", 45, "Blaze", "Tom"), ("18:30", 45, "RHYTHM", "Chania"), ("19:30", 45, "Blaze", "Tom")]
    )
    out = merge.plan([s], [], [], tt)
    assert [a.session.activity for a in out] == ["Blaze (Tom)", "Rhythm (Chania)", "Yoga (Sarah)"]
    assert fitwriter.icu_label(*fitwriter.sport_for_session(out[2].session)) == "Yoga"


def test_myzone_blaze_tag_is_dropped_from_titles():
    from app.myzone_csv import clean_title

    assert clean_title("Yoga (Sarah) (BLAZE 45)") == "Yoga (Sarah)"
    assert clean_title("Stiff Back Blaze Turbo (Sam) (BLAZE TURBO") == "Stiff Back Blaze Turbo (Sam)"
    assert clean_title("(BLAZE 45)") == "Blaze" and clean_title("6.15am Demi BLAZE !") == "6.15am Demi BLAZE !"


def test_library_debug_lines_are_quiet():
    import logging

    from app.main import quiet_libraries

    quiet_libraries()
    assert not logging.getLogger("urllib3.connectionpool").isEnabledFor(logging.DEBUG)
    assert not logging.getLogger("asyncio").isEnabledFor(logging.INFO)
    assert logging.getLogger("urllib3").isEnabledFor(logging.WARNING)


def test_long_belt_on_time_is_trimmed_to_the_named_class():
    # 1 Feb: belt on 11:21-13:23 for a 60-minute BodyPump at 11:30
    t0 = datetime(2026, 2, 1, 11, 21, tzinfo=UTC)
    s = _hr_session("m", t0, [(9, 70), (60, 100), (53, 65)], "BodyPump (Yuliya)")
    tt = _day_tt("2026-02-01", [("11:30", 60, "BODYPUMP", "Yuliya")])
    [a] = merge.plan([s], [], [], tt)
    assert (f"{a.session.start:%H:%M}", f"{a.session.end:%H:%M}") == ("11:25", "12:35")
    assert "trimmed from 122 min to the class" in a.reason and a.session.activity == "BodyPump (Yuliya)"
    short = _hr_session("m2", t0, [(75, 100)], "BodyPump (Yuliya)")  # a few minutes either side: kept whole
    [b] = merge.plan([short], [], [], tt)
    assert b.session.start == t0 and "trimmed" not in b.reason


def test_truncated_blaze_tag_with_odd_spacing_is_dropped():
    from app.myzone_csv import clean_title

    nbsp = chr(160)
    assert clean_title(f"Stiff Back Blaze Turbo (Sam) (BLAZE{nbsp}TURBO") == "Stiff Back Blaze Turbo (Sam)"
    assert clean_title("Blaze (Sam) (BLAZE  45)") == "Blaze (Sam)"


def test_split_skips_changeover_and_last_class_ends_with_the_belt():
    # 30 Jan: Spirit on the watch 17:35-18:17; then Pilates 18:30 and Sound Bath 19:00, belt off 19:26.
    # The timetable is guessed from December, when Sound Bath was at 19:25.
    t0 = datetime(2026, 1, 30, 17, 20, tzinfo=UTC)
    s = _hr_session(
        "m",
        t0,
        [(15, 56), (42, 70), (13, 75), (30, 70), (26, 58)],
        "Spirit (Elena), Pilates (Elena), Sound Bath (Elena)",
    )
    spirit = Activity(
        "i1", t0 + timedelta(minutes=15), 42 * 60, "Workout", "COROS", None, True, True, "Afternoon Workout"
    )
    tt = _day_tt(
        "2026-12-18",
        [
            ("17:35", 45, "SPIRIT", "Elena W"),
            ("18:30", 45, "Pilates", "Elena W"),
            ("19:25", 30, "SPIRIT Sound Bath", "Elena W"),
        ],
    )
    out = merge.plan([s], [], [spirit], tt, z2=135)
    new = [
        (a.session.activity, f"{a.session.start:%H:%M}-{a.session.end:%H:%M}")
        for a in out
        if a.kind == "upload_hr_only"
    ]
    assert new == [("Pilates (Elena)", "18:30-18:56"), ("Sound Bath (Elena)", "18:56-19:26")]
    assert any("changeover before 'Pilates (Elena)'" in a.reason for a in out)


def test_short_untitled_low_hr_session_is_skipped():
    t0 = datetime(2026, 1, 30, 19, 55, tzinfo=UTC)
    [a] = merge.plan([_hr_session("m", t0, [(12, 56)], "Workout")], [], [])
    assert a.kind == "skip" and "average HR 56" in a.reason
    assert merge.plan([_hr_session("m", t0, [(12, 56)], "Meditation")], [], [])[0].kind == "upload_hr_only"
    assert merge.plan([_hr_session("m", t0, [(12, 120)], "Workout")], [], [])[0].kind == "upload_hr_only"
    assert merge.plan([_hr_session("m", t0, [(50, 65)], "Workout")], [], [])[0].kind == "upload_hr_only"


def test_guessed_class_time_does_not_trim_real_effort():
    t0 = datetime(2026, 3, 26, 18, 3, tzinfo=UTC)
    # only the instructor matches (Zumba with Yuliya): not trimmed
    s = _hr_session("m", t0, [(27, 70), (55, 120), (66, 75)], "BodyPump (Yuliya)")
    zumba = _day_tt("2026-03-26", [("18:30", 45, "Zumba", "Yuliya")])
    [a] = merge.plan([s], [], [], zumba)
    assert a.session.start == t0 and "trimmed" not in a.reason
    # the class matches, but there's hard effort outside the guessed slot: not trimmed either
    busy = _hr_session("m2", t0, [(27, 140), (55, 120), (66, 75)], "BodyPump (Yuliya)")
    pump = _day_tt("2026-03-26", [("18:30", 45, "BODYPUMP", "Yuliya")])
    [b] = merge.plan([busy], [], [], pump)
    assert b.session.start == t0 and "trimmed" not in b.reason


def test_on_screen_class_does_not_place_a_part_naming_an_instructor():
    t0 = datetime(2026, 4, 1, 17, 53, tzinfo=UTC)
    s = _hr_session(
        "m", t0, [(7, 100), (49, 140), (11, 100), (30, 140), (49, 70)], "Blaze numero deux (Sam), Pilates (Cindy)"
    )
    blaze = Activity("i1", t0 + timedelta(minutes=7), 49 * 60, "Workout", "COROS", None, True, True, "Evening Workout")
    tt = _day_tt("2026-04-01", [("19:00", 45, "BLAZE on Screen", "Virtual"), ("19:30", 45, "Pilates", "laura")])
    new = [a.session.activity for a in merge.plan([s], [], [blaze], tt, z2=135) if a.kind == "upload_hr_only"]
    # the Coros workout is the Blaze: not the 19:00 on-screen slot, nor the 7 minutes before it
    assert new == ["Pilates (Cindy)"]


def test_failed_changes_are_retried_after_the_backfill(tmp_path):
    from app.state import State

    cfg, st = _cfg(tmp_path), State(str(tmp_path / "state.json"))
    st.data["backfilled_from"] = "2026-01-01"
    today = date(2026, 12, 13)
    assert sync._window(cfg, st, today) == (date(2026, 12, 10), False)
    st.data["retry_from"] = "2026-01-12"  # a Hevy entry that failed on 12 Jan
    assert sync._window(cfg, st, today) == (date(2026, 1, 12), False)


def test_class_inside_a_long_hevy_entry_becomes_its_own_workout():
    # 14 Jan: one 95-minute Hevy entry (17:59-19:34) for weights, but Yoga was 18:45-19:30
    t0 = datetime(2026, 1, 14, 17, 50, tzinfo=UTC)
    s = _hr_session("m", t0, [(9, 73), (46, 95), (49, 60), (9, 58)], "Weights Cycling Str 2/9, Yoga (Sarah)")
    hevy = Activity(
        "i5", t0 + timedelta(minutes=9), 95 * 60, "WeightTraining", "MANUAL", None, False, False, "Weights cycling str"
    )
    tt = _day_tt("2026-01-14", [("18:45", 45, "Yoga", "Sarah J")])
    out = merge.plan([s], [], [hevy], tt, z2=135)
    [m] = [a for a in out if a.kind == "add_hr_manual"]
    assert (f"{m.session.start:%H:%M}", f"{m.session.end:%H:%M}") == ("17:59", "18:45")
    [y] = [a for a in out if a.kind == "upload_hr_only"]
    assert y.session.activity == "Yoga (Sarah)" and (f"{y.session.start:%H:%M}", f"{y.session.end:%H:%M}") == (
        "18:45",
        "19:30",
    )


def test_failed_change_is_retried_then_given_up(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    t0 = datetime(2026, 12, 11, 18, 0, tzinfo=UTC)
    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess("m1", start=t0, label="Weights")])
    hevy = act("i3", t0, 40, source="MANUAL", has_hr=False, has_streams=False)
    icu = WindowIcu([hevy])
    icu.streams_status = 500  # intervals.icu error: not a refusal, so worth retrying
    cfg = _cfg(tmp_path)
    for n in range(1, 4):
        st = State(cfg.state_file)
        st.data["backfilled_from"] = "2026-01-01"
        sync.run_once(cfg, icu, None, st, today=date(2026, 12, 12))
        saved = State(cfg.state_file)
        if n < 3:
            assert saved.data["failures"] and saved.data["retry_from"] == "2026-12-11"
            assert not any(k.startswith("myzone:") and "i3" in k for k in saved.data["done"])
    assert any("gave up" in v.get("result", "") for v in saved.data["done"].values())
    assert "retry_from" not in saved.data


def test_on_demand_run_skips_the_settle(tmp_path, monkeypatch):
    from app import myzone
    from app.state import State

    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess(label="Blaze"), sess("m2", label="Move")])
    cfg = _cfg(tmp_path, dry_run=True)
    just_ended = sess().end + timedelta(minutes=5)
    out = sync.run_once(cfg, WindowIcu(), None, State(cfg.state_file), today=T0.date(), now=just_ended)
    assert out == []  # scheduled run: 3 h settle
    out = sync.run_once(
        cfg, WindowIcu(), None, State(cfg.state_file), today=T0.date(), now=just_ended, settle=timedelta(0)
    )
    assert [a.session.activity for a in out] == ["Blaze"]  # the unnamed one still waits for a name
    out = sync.run_once(
        cfg, WindowIcu(), None, State(cfg.state_file), today=T0.date(), now=just_ended, settle=timedelta(minutes=10)
    )
    assert out == []


def test_parse_on_demand_request():
    from app.main import parse_request

    assert parse_request(b"") is None and parse_request(b"  \n") is None
    assert parse_request(b'"sync"').settle == timedelta(0)
    assert parse_request(b"sync\n").settle == timedelta(0)
    assert parse_request(b'{"settle_minutes": 20}').settle == timedelta(minutes=20)
    assert parse_request(b'{"settle_minutes": "x"}').settle == timedelta(0)
    assert parse_request(b"{}").settle == timedelta(0)


def test_triggers_read_from_a_pipe_and_coalesce():
    import os
    import time

    from app.main import Triggers

    r, w = os.pipe()
    t = Triggers(r)
    t.start()
    assert t.wait(0.05) is None
    os.write(w, b'{"settle_minutes": 30}')
    first = t.wait(2)
    assert first is not None and first.settle == timedelta(minutes=30)
    os.write(w, b'{"settle_minutes": 30}')
    time.sleep(0.1)  # arrives while a sync is running
    os.write(w, b'"sync"')
    time.sleep(0.1)
    req = t.wait(1)
    assert req is not None and req.settle == timedelta(0)  # two requests, one run, shortest settle
    assert t.wait(0.05) is None
    os.close(w)


class LateIcu(WindowIcu):
    """intervals.icu holding the add-on's own Myzone upload (i100) plus whatever arrived."""

    def __init__(self, acts, detail=None, comments=()):
        super().__init__(acts)
        self.detail = {"name": "Blaze", "type": "HighIntensityIntervalTraining", "tags": [], **(detail or {})}
        self.comments = list(comments)

    def activity(self, aid):
        return self.detail

    def messages(self, aid):
        return self.comments

    def delete(self, aid):
        self.calls.append(("delete", aid))
        self.acts = [a for a in self.acts if a.id != aid]


def _own_upload(tmp_path, monkeypatch, label="Blaze"):
    from app import myzone
    from app.state import State

    monkeypatch.setattr(myzone, "fetch_sessions", lambda *a, **k: [sess(label=label)])
    st = State(str(tmp_path / "state.json"))
    st.record(
        "myzone:m1:new", result="uploaded i100", activity_id="i100", name=label, type="HighIntensityIntervalTraining"
    )
    st.save()
    mine = act("i100", T0, 45, source="UPLOAD")
    mine.name = label
    return mine


def test_late_manual_entry_replaces_own_upload_and_gets_the_hr(tmp_path, monkeypatch):
    from app.state import State

    mine = _own_upload(tmp_path, monkeypatch)
    hevy = act("i200", T0 + timedelta(minutes=2), 40, source="MANUAL", has_hr=False, has_streams=False)
    icu = LateIcu([mine, hevy])
    cfg = _cfg(tmp_path)
    out = sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=5))
    assert ("delete", "i100") in icu.calls
    assert [(a.kind, a.activity.id) for a in out] == [("add_hr_manual", "i200")]
    assert ("streams", "i200") in icu.calls
    st = State(cfg.state_file)
    assert "myzone:m1:new" not in st.data["done"] and "i100" in st.data["replaced"]


def test_late_coros_with_hr_replaces_own_upload_and_keeps_its_own_hr(tmp_path, monkeypatch):
    from app.state import State

    mine = _own_upload(tmp_path, monkeypatch)
    icu = LateIcu([mine, act("i200", T0, 46)])
    cfg = _cfg(tmp_path)
    out = sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=5))
    assert ("delete", "i100") in icu.calls
    assert kinds(out) == ["skip"] and not [c for c in icu.calls if c[0] in ("upload", "replace", "streams")]


def test_touched_own_upload_is_kept_and_notified(tmp_path, monkeypatch):
    from app import notify
    from app.state import State

    told = []
    monkeypatch.setattr(notify, "notify", lambda *a, **k: told.append(a) or True)
    mine = _own_upload(tmp_path, monkeypatch)
    for detail, comments in (({"icu_rpe": 7}, ()), ({"name": "Blaze with Demi"}, ()), ({}, [{"content": "hi"}])):
        (tmp_path / "state.json").unlink()
        _own_upload(tmp_path, monkeypatch)
        icu = LateIcu([mine, act("i200", T0, 46)], detail, comments)
        cfg = _cfg(tmp_path)
        sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=5))
        assert ("delete", "i100") not in icu.calls
        assert "i100" in State(cfg.state_file).data["kept_duplicates"]
    assert len(told) == 3
    told.clear()  # told once, not every run
    sync.run_once(cfg, icu, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=6))
    assert told == []


def test_own_upload_left_alone_when_not_late_or_too_old_or_dry_run(tmp_path, monkeypatch):
    from app.state import State

    mine = _own_upload(tmp_path, monkeypatch)
    cfg = _cfg(tmp_path)
    earlier = LateIcu([mine, act("i050", T0, 46)])  # already there when the add-on uploaded
    sync.run_once(cfg, earlier, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=5))
    old = LateIcu([mine, act("i200", T0, 46)])
    sync.run_once(cfg, old, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=50))
    dry = LateIcu([mine, act("i200", T0, 46)])
    sync.run_once(
        _cfg(tmp_path, dry_run=True), dry, None, State(cfg.state_file), today=T0.date(), now=T0 + timedelta(hours=5)
    )
    assert not [c for icu in (earlier, old, dry) for c in icu.calls if c[0] == "delete"]
    assert "myzone:m1:new" in State(cfg.state_file).data["done"]


def test_notify_without_home_assistant_only_logs(monkeypatch):
    from app.notify import notify

    monkeypatch.delenv("SUPERVISOR_TOKEN", raising=False)
    assert notify("t", "m") is False


def test_sigterm_exits_cleanly():
    """Home Assistant stops the add-on with SIGTERM; it must exit 0 while waiting for the next run."""
    import signal
    import subprocess
    import sys
    import time as _time
    from pathlib import Path

    root = Path(__file__).resolve().parents[2] / "myzone_intervals_sync"
    code = (
        "import queue, sys\n"
        "from app.main import exit_on_sigterm\n"
        "exit_on_sigterm()\n"
        "print('ready', flush=True)\n"
        "queue.Queue().get(timeout=30)\n"
        "sys.exit(3)\n"
    )
    p = subprocess.Popen([sys.executable, "-c", code], cwd=root, stdout=subprocess.PIPE, text=True)
    assert p.stdout is not None and p.stdout.readline().strip() == "ready"
    start = _time.monotonic()
    p.send_signal(signal.SIGTERM)
    assert p.wait(timeout=10) == 0
    assert _time.monotonic() - start < 5
