"""Workspace delivery windows, evaluated in the same zone as the daily quota."""
import re
from datetime import datetime, time, timedelta, timezone

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from sqlalchemy.exc import IntegrityError

from app.extensions import db, workspace_key
from .models import DripCalendar, DripSettings, Sequence

bp = Blueprint("calendars", __name__, url_prefix="/s/settings/calendars")
DAYS = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")


def calendars():
    return DripCalendar.query.filter_by(workspace_id=workspace_key()).order_by(DripCalendar.name)


def parse_windows(form):
    week = {}
    for index, day in enumerate(DAYS):
        if f"open_{index}" not in form:
            continue
        starts, ends = (form.getlist(f"{field}_{index}") for field in ("start", "end"))
        if not starts or len(starts) != len(ends) or len(starts) > 12:
            raise ValueError(f"Choose between 1 and 12 time ranges for {day}.")
        ranges = sorted(zip(starts, ends))
        last = None
        for start, end in ranges:
            if not all(re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) for value in (start, end)):
                raise ValueError(f"Enter valid times for {day}.")
            if end <= start or (last and start < last):
                raise ValueError(f"Check {day}. Each range must end after it starts and cannot overlap another range.")
            last = end
        week[str(index)] = [list(pair) for pair in ranges]
    if not week:
        raise ValueError("Choose at least one sending day.")
    return week


def daily_windows(week, date, zone):
    midnight = datetime.combine(date, time.min, zone)
    if week is None:
        return [(midnight, midnight + timedelta(days=1))]
    return [(datetime.combine(date, time.fromisoformat(start), zone),
             datetime.combine(date, time.fromisoformat(end), zone))
            for start, end in week.get(str(date.weekday()), [])]


def next_open(week, instant):
    for offset in range(8):
        for start, end in daily_windows(week, instant.date() + timedelta(days=offset), instant.tzinfo):
            if instant < end:
                return max(instant, start)
    raise ValueError("No sending days configured.")


def pacing(windows, instant, pending, quota, limit):
    """Use only open seconds. Never catch up by sending a burst after a delay."""
    def seconds(a, b):
        return max(0, b.timestamp() - a.timestamp())

    total = sum(seconds(a, b) for a, b in windows)
    remaining = sum(seconds(max(a, instant), b) for a, b in windows)
    minimum = max(1, total / limit)
    interval = max(minimum, remaining / max(1, min(pending, quota)))
    if pending <= 1:
        interval = minimum
    for start, end in windows:
        cursor = max(start, instant)
        available = seconds(cursor, end)
        if interval < available:
            return datetime.fromtimestamp(cursor.timestamp() + interval, timezone.utc)
        interval -= available
    return windows[-1][1].astimezone(timezone.utc)


@bp.route("", methods=["GET", "POST"])
def page():
    key = request.values.get("id")
    item = calendars().filter_by(id=int(key)).first_or_404() if key and key.isascii() and key.isdigit() and len(key)<10 else None
    if key and not item:
        abort(404)
    zone = DripSettings.timezone_name()
    error = None
    if request.method == "POST":
        name = request.form.get("name", "").strip()
        try:
            if not 1 <= len(name) <= 100:
                raise ValueError("Enter a calendar name up to 100 characters.")
            windows = parse_windows(request.form)
            if item is None:
                item = DripCalendar(workspace_id=workspace_key())
                db.session.add(item)
            changed = item.windows != windows
            item.name = name
            item.windows = windows
            db.session.flush()
            # Re-evaluate the next open window when hours change.
            if changed:
                db.session.execute(db.update(Sequence).where(Sequence.calendar_id == item.id).values(next_slot=None))
            db.session.commit()
            flash("Calendar saved.", "success")
            return redirect(url_for(".page", id=item.id), code=303)
        except (ValueError, IntegrityError) as exc:
            db.session.rollback()
            error = str(exc) if isinstance(exc, ValueError) else "A calendar with this name already exists."
            if not key:
                item = None
    else:
        name = item.name if item else ""
    week = item.windows if item else {str(i): [["09:00", "18:00"]] for i in range(5)}
    if error:
        week = {str(i): list(zip(request.form.getlist(f"start_{i}"), request.form.getlist(f"end_{i}")))
                for i in range(7) if f"open_{i}" in request.form}
    return render_template("settings/calendars.html", title="Calendars", active="settings",
                           section="calendars", calendars=calendars().all(), current=item,
                           name=name, days=DAYS, week=week, zone=zone, error=error), 400 if error else 200
