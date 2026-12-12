"""Stages Cloud (stagescloud.com) class rides, exported as FIT files.

Mapped from a browser recording (Dec 2026):
- Sign-in is OpenID Connect via identity.stagescloud.com (form fields Username, Password);
  the web app then calls the API with an "Authorization: Bearer ..." header.
- GET /api/v0.1/Users/info                                   -> {"id": <user id>, ...}
- GET /api/v0.1/Users/{id}/workouts?pageNumber=N&pageSize=M  -> {"result": [{id, beginTime (UTC),
  durationInSeconds, name, avgWatt, avgHeartRate, ...}], ...}, newest first
- GET /api/v0.1/Workouts/{id}/fit                            -> the FIT file
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, date, datetime

from . import browser
from .model import RideFile

log = logging.getLogger(__name__)
SITE = "https://stagescloud.com/"
API = "https://stagescloud.com/api/v0.1"
LOGIN_URL = SITE
DISCOVERY_PAGES = ["https://stagescloud.com/home/"]
PAGE_SIZE = 50


class StagesCloud:
    def __init__(self, ctx, email: str, password: str):
        self.ctx, self.email, self.password = ctx, email, password
        self.token: str | None = None
        self.user_id: int | None = None

    def _sign_in(self) -> None:
        page = self.ctx.new_page()
        seen: dict[str, str] = {}

        def on_request(req):
            auth = req.headers.get("authorization", "")
            if req.url.startswith(API) and auth.lower().startswith("bearer "):
                seen["token"] = auth

        page.on("request", on_request)
        browser.login(page, SITE, self.email, self.password)
        for _ in range(30):  # the web app calls the API shortly after sign-in
            if "token" in seen:
                break
            page.wait_for_timeout(1000)
        page.close()
        if "token" not in seen:
            raise RuntimeError("Signed in to Stages Cloud but never saw an API token")
        self.token = seen["token"]
        log.info("Stages Cloud: signed in")

    def _get(self, path: str, **params):
        if not self.token:
            self._sign_in()
        for attempt in (1, 2):
            r = self.ctx.request.get(
                f"{API}{path}",
                params=params or None,
                headers={"Authorization": self.token, "Accept": "application/json"},
            )
            if r.status == 401 and attempt == 1:
                self._sign_in()  # token expired
                continue
            if not r.ok:
                raise RuntimeError(f"Stages Cloud {path} -> {r.status}")
            return r
        raise RuntimeError(f"Stages Cloud {path}: not authorised")

    def rides(self, oldest: date, newest: date) -> list[RideFile]:
        if self.user_id is None:
            self.user_id = self._get("/Users/info").json()["id"]
        out: list[RideFile] = []
        page_no = 1
        while True:
            items = (
                self._get(f"/Users/{self.user_id}/workouts", pageNumber=page_no, pageSize=PAGE_SIZE)
                .json()
                .get("result")
                or []
            )
            for w in items:
                start = datetime.fromisoformat(w["beginTime"].replace("Z", "+00:00"))
                if start.tzinfo is None:
                    start = start.replace(tzinfo=UTC)
                if oldest <= start.date() <= newest:
                    out.append(RideFile(str(w["id"]), start, int(w.get("durationInSeconds") or 0)))
            if len(items) < PAGE_SIZE or not items:
                break
            last = datetime.fromisoformat(items[-1]["beginTime"].replace("Z", "+00:00")).date()
            if last < oldest:
                break
            page_no += 1
            time.sleep(0.5)
        log.info("Stages Cloud: %d rides between %s and %s", len(out), oldest, newest)
        return out

    def fit(self, ride: RideFile) -> bytes:
        return self._get(f"/Workouts/{ride.source_id}/fit").body()


_clients: dict[int, StagesCloud] = {}


def client(ctx, email: str = "", password: str = "") -> StagesCloud:
    key = id(ctx)
    if key not in _clients:
        _clients[key] = StagesCloud(ctx, email, password)
    return _clients[key]


def fetch_rides(ctx, oldest: date, newest: date, email: str = "", password: str = "") -> list[RideFile]:
    return client(ctx, email, password).rides(oldest, newest)


def download_fit(ctx, ride: RideFile) -> bytes:
    if ride.fit is None:
        ride.fit = client(ctx).fit(ride)
    return ride.fit
