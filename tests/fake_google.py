"""In-memory stand-in for Google's OAuth and Calendar endpoints, used as a Transport."""

from __future__ import annotations

import copy
import itertools
from urllib.parse import unquote

from app.google.auth import API_BASE, REVOKE_URL, TOKEN_URL
from app.google.http import Response

PARENT = "parent@example.com"
FAMILY = "family123@group.calendar.google.com"


class FakeGoogle:
    def __init__(self):
        self.calendars = [
            {"id": PARENT, "summary": "Parent A", "primary": True, "accessRole": "owner",
             "backgroundColor": "#F28C28", "timeZone": "America/New_York"},
            {"id": FAMILY, "summary": "Family", "accessRole": "writer",
             "backgroundColor": "#16A3A3", "timeZone": "America/New_York"},
        ]
        self._version = itertools.count(1)
        self.events: dict[str, dict[str, tuple[int, dict]]] = {PARENT: {}, FAMILY: {}}
        self.tokens: dict[str, int] = {}  # sync token -> version when issued
        self.issue_sync_tokens = True
        self.refresh_ok = True
        self.fail_events = False
        self.reject_tokens_for: set[str] = set()
        self.calls: list[tuple[str, str, dict]] = []
        self._token_n = itertools.count(1)

    # --- test helpers ---

    def put(self, cal: str, item: dict) -> None:
        item = {"status": "confirmed", **item}
        self.events[cal][item["id"]] = (next(self._version), item)

    def delete(self, cal: str, event_id: str) -> None:
        _, item = self.events[cal][event_id]
        cancelled = {"id": event_id, "status": "cancelled"}
        if item.get("recurringEventId"):
            cancelled |= {"recurringEventId": item["recurringEventId"],
                          "originalStartTime": item["originalStartTime"]}
        self.events[cal][event_id] = (next(self._version), cancelled)

    def expire_tokens(self) -> None:
        self.tokens.clear()

    # --- transport ---

    def __call__(self, method, url, *, params=None, form=None, json_body=None, headers=None):
        params = dict(params or {})
        self.calls.append((method, url, params))
        if url == TOKEN_URL:
            return self._token(form or {})
        if url == REVOKE_URL:
            return Response(200, {})
        assert headers and headers["Authorization"].startswith("Bearer at-"), "unauthorized"
        path = url[len(API_BASE):]
        if path == "/users/me/calendarList":
            return Response(200, {"items": copy.deepcopy(self.calendars)})
        if path.startswith("/calendars/") and path.endswith("/events"):
            if self.fail_events:
                raise OSError("network unreachable")
            return self._events(unquote(path[len("/calendars/"):-len("/events")]), params)
        return Response(404, {"error": {"message": "not found"}})

    def _token(self, form: dict) -> Response:
        if form["grant_type"] == "authorization_code":
            return Response(200, {"access_token": "at-1", "refresh_token": "rt-1",
                                  "expires_in": 3599, "scope": "calendar"})
        if not self.refresh_ok:
            return Response(400, {"error": "invalid_grant"})
        return Response(200, {"access_token": f"at-{next(self._token_n) + 1}",
                              "expires_in": 3599})

    def _events(self, cal: str, params: dict) -> Response:
        token = params.get("syncToken")
        if token is not None and (token not in self.tokens or cal in self.reject_tokens_for):
            return Response(410, {"error": {"message": "Sync token is no longer valid"}})
        since = self.tokens.get(token, 0) if token else 0
        items = [copy.deepcopy(item) for ver, item in self.events[cal].values() if ver > since]
        if not token:  # full sync: Google omits deleted events (but keeps cancelled instances)
            items = [i for i in items if i["status"] != "cancelled" or i.get("recurringEventId")]
        body = {"items": items}
        if self.issue_sync_tokens:
            new = f"tok-{len(self.tokens) + 1}-{cal[:4]}"
            self.tokens[new] = max((v for v, _ in self.events[cal].values()), default=0)
            body["nextSyncToken"] = new
        return Response(200, body)
