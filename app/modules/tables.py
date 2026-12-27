"""Shared ordering and column filters for the two directory views."""

import re
from decimal import Decimal

from flask import abort, jsonify, request, url_for
from sqlalchemy import Integer, String, cast, func, select

from app.extensions import db


def day_value(column):
    if db.engine.dialect.name == "postgresql":
        return func.to_char(column, "YYYY-MM-DD")
    return func.strftime("%Y-%m-%d", column)


def query_link(**changes):
    params = {**request.args.to_dict(), **(request.view_args or {})}
    params.pop("page", None)
    params.update(changes)
    return url_for(request.endpoint, **params)


def ordering(args, columns, default):
    key = args.get("sort", default)
    if key not in columns:
        key = default
    direction = args.get("direction", "asc" if key in ("name", "first_name") else "desc")
    column = columns[key]
    return (column.asc() if direction == "asc" else column.desc()).nulls_last()


def apply_filters(query, columns, args, exclude=None):
    for key, column in columns.items():
        value = args.get(key, "").strip()
        if value and key != exclude:
            if key == "industry" and args.get("industry_exact") == "1":
                query = query.where(column == value)
            elif key == "points":
                valid = re.fullmatch(r"[+-]?[0-9]{1,22}(?:\.[0-9]{1,10})?", value)
                query = query.where(column == Decimal(value) if valid else False)
            elif isinstance(column.type, Integer):
                query = query.where(column == int(value) if value.isascii() and value.isdigit() and len(value) < 16 else False)
            else:
                query = query.where(func.lower(cast(column, String)).contains(value.lower(), autoescape=True))
    return query


def suggestions(query, columns):
    field = request.args.get("field")
    if field not in columns:
        abort(400)
    column = columns[field]
    query = apply_filters(query, columns, request.args, exclude=field)
    values = query.with_only_columns(column.label("value"), maintain_column_froms=True).order_by(None).subquery()
    value = values.c.value
    statement = select(value).where(value.is_not(None), cast(value, String) != "")
    term = request.args.get(field, "").strip()
    if term:
        statement = statement.where(func.lower(cast(value, String)).contains(term.lower(), autoescape=True))
    results = db.session.scalars(statement.distinct().order_by(value).limit(25))
    if field == "points":
        return jsonify([format(item.normalize(), "f") if item else "0" for item in results])
    return jsonify([str(item) for item in results])

