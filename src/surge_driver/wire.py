"""Typed requests and replies, checked against wire.schema.json."""

import json
from dataclasses import asdict, dataclass
from functools import cache
from importlib.resources import files
from typing import Any, Literal, NoReturn

from jsonschema import Draft202012Validator


class RequestError(ValueError):
    """The request is malformed or asks for something the effect does not have."""


@dataclass(frozen=True, slots=True)
class Setting:
    """One raw plug-in value to set."""

    index: int
    raw: float


@dataclass(frozen=True, slots=True)
class WholeNumber:
    """The choice to make on an Airwindows knob that holds a whole number."""

    index: int
    whole: int


Change = Setting | WholeNumber


@dataclass(frozen=True, slots=True)
class Request:
    """One file to render through one effect."""

    input_path: str
    output_path: str
    effect: str
    settings: tuple[Change, ...]
    tail_seconds: float


@dataclass(frozen=True, slots=True)
class EffectiveSetting:
    """One setting as the plug-in reports it."""

    index: int
    name: str
    raw: float
    text: str


@dataclass(frozen=True, slots=True)
class Rendered:
    """A finished render."""

    output_path: str
    output_sha256: str
    sample_rate_hz: int
    frames: int
    effect: str
    settings: tuple[EffectiveSetting, ...]
    load_attempts: int = 1
    ok: Literal[True] = True


@dataclass(frozen=True, slots=True)
class Failed:
    """A request that produced no output."""

    error: str
    ok: Literal[False] = False


Reply = Rendered | Failed


@cache
def _validator(definition: str) -> Draft202012Validator:
    schema = json.loads(files("surge_driver").joinpath("wire.schema.json").read_text("utf-8"))
    return Draft202012Validator({**schema, "$ref": f"#/$defs/{definition}"})


def _refuse_constant(name: str) -> NoReturn:
    raise RequestError(f"{name} is not allowed")


def _unique_keys(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    if len({key for key, _ in pairs}) != len(pairs):
        raise RequestError("an object repeats a key")
    return dict(pairs)


def _parse(line: str, definition: str) -> dict[str, Any]:
    try:
        value = json.loads(line, parse_constant=_refuse_constant, object_pairs_hook=_unique_keys)
    except json.JSONDecodeError as error:
        raise RequestError(f"not valid JSON: {error}") from error
    problem = next(iter(_validator(definition).iter_errors(value)), None)
    if problem is not None:
        raise RequestError(f"{problem.json_path}: {problem.message}")
    parsed: dict[str, Any] = value
    return parsed


def _change(value: dict[str, Any]) -> Change:
    if "whole" in value:
        return WholeNumber(int(value["index"]), int(value["whole"]))
    return Setting(int(value["index"]), float(value["raw"]))


def parse_setting(line: str) -> Setting:
    """Read one setting object."""
    value = _parse(line, "setting")
    return Setting(int(value["index"]), float(value["raw"]))


def parse_request(line: str) -> Request:
    """Read one request line."""
    value = _parse(line, "request")
    settings = tuple(_change(setting) for setting in value["settings"])
    if len({setting.index for setting in settings}) != len(settings):
        raise RequestError("a setting index appears twice")
    return Request(
        input_path=value["input_path"],
        output_path=value["output_path"],
        effect=value["effect"],
        settings=settings,
        tail_seconds=float(value.get("tail_seconds", 0)),
    )


def parse_reply(line: str) -> Reply:
    """Read one reply line."""
    value = _parse(line, "reply")
    if not value["ok"]:
        return Failed(value["error"])
    settings = tuple(EffectiveSetting(**setting) for setting in value.pop("settings"))
    return Rendered(settings=settings, **value)


def to_line(record: Request | Reply) -> str:
    """Write a record as one line of JSON."""
    return json.dumps(asdict(record), allow_nan=False)
