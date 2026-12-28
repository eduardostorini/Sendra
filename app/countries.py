import json
import unicodedata
from pathlib import Path


def _key(value):
    text = unicodedata.normalize("NFD", value.strip().casefold())
    return "".join(char for char in text if not unicodedata.combining(char))


def _flags():
    countries = json.loads(Path(__file__).with_name("countries.json").read_text(encoding="utf-8"))
    flags = {}
    for code, names in countries.items():
        flag = "".join(chr(0x1F1E6 + ord(letter) - ord("A")) for letter in code)
        for name in [code, *names]:
            flags[_key(name)] = flag
    flags["uk"] = flags["gb"]
    flags["eua"] = flags["us"]
    return flags


FLAGS = _flags()


def country_flag(country):
    return FLAGS.get(_key(country), "") if country else ""
