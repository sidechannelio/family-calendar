"""In-memory stand-in for Google's OAuth and Calendar endpoints, used as a Transport."""

from __future__ import annotations

import copy
import itertools
from datetime import date, datetime, timedelta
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
        self.read_only: set[str] = set()
        self._new_ids = itertools.count(1)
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
        if path.startswith("/calendars/") and "/events" in path:
            if self.fail_events:
                raise OSError("network unreachable")
            cal_part, _, tail = path[len("/calendars/"):].partition("/events")
            cal = unquote(cal_part)
            if cal in self.read_only:
                if method != "GET":
                    return Response(403, {"error": {"message": "Forbidden"}})
            if not tail:
                if method == "POST":
                    return self._create(cal, json_body or {})
                return self._events(cal, params)
            event_id = unquote(tail.lstrip("/"))
            if method == "GET":
                return self._get(cal, event_id)
            if method == "PATCH":
                return self._patch(cal, event_id, json_body or {})
            if method == "DELETE":
                return self._delete(cal, event_id)
        return Response(404, {"error": {"message": "not found"}})

    # --- writes (mirroring how Google treats instance ids of recurring events) ---

    def _get(self, cal: str, event_id: str) -> Response:
        if event_id in self.events[cal]:
            return Response(200, copy.deepcopy(self.events[cal][event_id][1]))
        master = self._master_for(cal, event_id)
        if master is None:
            return Response(404, {"error": {"message": "not found"}})
        return Response(200, copy.deepcopy(self._exception_from(master, event_id)))

    def _create(self, cal: str, body: dict) -> Response:
        item = {"id": f"new{next(self._new_ids)}", **body}
        self.put(cal, item)
        return Response(200, item)

    def _patch(self, cal: str, event_id: str, body: dict) -> Response:
        if event_id in self.events[cal]:
            _, item = self.events[cal][event_id]
            if item["status"] == "cancelled":
                return Response(404, {"error": {"message": "deleted"}})
            item = {**item}
        else:
            master = self._master_for(cal, event_id)
            if master is None:
                return Response(404, {"error": {"message": "not found"}})
            item = self._exception_from(master, event_id)
        for key, value in body.items():
            if value is None:
                item.pop(key, None)
            elif key in ("start", "end"):  # a patch merges objects; null clears a field
                merged = {**item[key], **value}
                item[key] = {k: v for k, v in merged.items() if v is not None}
            else:
                item[key] = value
        self.put(cal, item)
        return Response(200, item)

    def _delete(self, cal: str, event_id: str) -> Response:
        if event_id in self.events[cal]:
            self.delete(cal, event_id)
            if not self.events[cal][event_id][1].get("recurringEventId"):
                for other_id, (_, other) in list(self.events[cal].items()):
                    if other.get("recurringEventId") == event_id:
                        self.events[cal][other_id] = (next(self._version),
                                                      {"id": other_id, "status": "cancelled"})
            return Response(204, {})
        master = self._master_for(cal, event_id)
        if master is None:
            return Response(404, {"error": {"message": "not found"}})
        item = self._exception_from(master, event_id)
        self.put(cal, {"id": event_id, "status": "cancelled",
                       "recurringEventId": item["recurringEventId"],
                       "originalStartTime": item["originalStartTime"]})
        return Response(204, {})

    def _master_for(self, cal: str, instance_id: str) -> dict | None:
        master_id = instance_id.rsplit("_", 1)[0]
        found = self.events[cal].get(master_id)
        return found[1] if found and found[1].get("recurrence") else None

    @staticmethod
    def _exception_from(master: dict, instance_id: str) -> dict:
        key = instance_id.rsplit("_", 1)[1]
        if "T" in key:
            orig = {"dateTime": f"{key[:4]}-{key[4:6]}-{key[6:8]}T{key[9:11]}:{key[11:13]}:"
                                f"{key[13:15]}Z"}
            length = _length(master)
            start_utc = datetime.fromisoformat(orig["dateTime"])
            start = {"dateTime": orig["dateTime"]}
            end = {"dateTime": (start_utc + length).isoformat().replace("+00:00", "Z")}
        else:
            day = date(int(key[:4]), int(key[4:6]), int(key[6:8]))
            orig = {"date": day.isoformat()}
            start, end = orig, {"date": (day + _length(master)).isoformat()}
        item = {k: v for k, v in master.items() if k not in ("recurrence", "id")}
        return {**item, "id": instance_id, "recurringEventId": master["id"],
                "originalStartTime": orig, "start": start, "end": end}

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


def _length(master: dict) -> timedelta:
    s, e = master["start"], master["end"]
    if "date" in s:
        return date.fromisoformat(e["date"]) - date.fromisoformat(s["date"])
    return datetime.fromisoformat(e["dateTime"]) - datetime.fromisoformat(s["dateTime"])
