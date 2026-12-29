"""Resolve public tracking addresses locally using DB-IP Country Lite."""
import os
from functools import lru_cache
from ipaddress import ip_address
from pathlib import Path

import maxminddb
from flask import request

from app.countries import country_flag


@lru_cache(maxsize=1)
def country_database():
    return maxminddb.open_database(str(Path(__file__).resolve().parents[2] / "dbip-country-lite.mmdb"))


def event_location():
    peer = request.remote_addr
    if peer and peer == os.getenv("SENDRA_IP_PROXY"):
        peer = request.headers.get("X-Real-IP")
    try:
        address = ip_address(peer)
    except ValueError:
        return {}
    address = getattr(address, "ipv4_mapped", None) or address
    if not address.is_global or address.is_multicast or "%" in str(address):
        return {}
    result = {"ip": str(address)}
    try:
        record = country_database().get(str(address)) or {}
        country = record.get("country") or {}
        code = country.get("iso_code")
        if country_flag(code):
            result.update(country_code=code, country=country.get("names", {}).get("en") or code)
    except (OSError, ValueError, maxminddb.InvalidDatabaseError):
        pass
    return result
