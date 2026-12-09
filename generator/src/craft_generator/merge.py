"""The join: CIFP records, chart text, vNAS classes and the hand-authored YAML into one document.

:func:`build_airport` produces the camelCase ``data/<icao>.json`` document that
``data/schema/airport.schema.json`` describes. Three sources meet here and the precedence between
them is always the same: ``overrides.yaml`` wins over the chart text, which wins over the CIFP,
because the overrides are the only place a human states a fact the two machine sources get wrong or
do not carry at all. SAN FRANCISCO FIVE is the extreme case - the FAA codes no CIFP records for a
radar-vector SID, so its kind, runways and top altitude come entirely from the override.

What the sources disagree about is a build failure, not a silent choice: a SID whose chart publishes
a different set of transition fixes than the CIFP codes stops the build, as does a rule naming a DP
family no procedure has, an exit fix in no gate, a runway no runway record lists, a fleet type whose
wake turbulence category contradicts the FAA table's, or a fleet type the vNAS specs cannot class. A
TEC row is checked the same way: the DP its route begins on must be
published for at least one runway family the row departs from. The arrival a route tail ends on is
the same bargain read the other way: the tail names the family with the ``#`` placeholder and the
build substitutes the revision the CIFP publishes, so no revision number is ever transcribed. A
family the destination does not publish stops the build, as does one whose destination publishes no
arrival at all, and so does a literal revision written for a destination the FAA file carries. The
literal form survives only for a destination the file does not carry - every foreign one, where
nothing can be resolved and the identifier stays hand-maintained. Two conditions only warn, because each is ordinary while the data is
being built up: a SID no assignment rule ever issues, and a route tail that ends on an arrival an LOA row names for other destinations.
A gate fix no route in the library uses is a known coverage gap rather than a warning; :func:`gate_coverage` lists those fixes and
``craft-gen build --coverage`` prints them. The route-tail one only warns because it cannot be proved: an arrival may serve several airports, so
what makes one wrong for a destination is not being published there, and the FAA file carries no procedures at all for a foreign
destination. A Seattle STAR ending a Vancouver route is a smell the build reports rather than an error it can demonstrate.

``fixSpoken`` is derived, not transcribed: every two- or three-letter token the route library, the
TEC rows, the gates, the SID transitions, the shared route connections and the checked-in fixtures
name is looked up in the CIFP
navaid table, except ``RH`` and ``RV``, the runway heading and radar vectors a route writes in a
fix's place, and emitted as the name and its facility word, "Red Bluff VOR". A navaid the CIFP does
not carry, decommissioned or foreign, takes its name from the shared ``navaid_names.yaml`` table, and
a hand ``fix_spoken`` row wins over both, for the names the CIFP spells badly. A navaid the airport
data names and no source names is a build failure, because the speaker would otherwise spell it out letter by letter;
one only a worksheet fixture names is a warning, as those routes are transcribed from the sheets
rather than curated. Transitions are the exception that keeps their published name: ``spoken`` on a
transition is the bare navaid name, "Mendocino", because a controller says "Mendocino transition"
but "radar vectors Mendocino VOR".

``rnavWaypoints`` is derived from the same sources, read the other way round: every five-letter fix
those rows and the fixtures name whose CIFP waypoint type is ``W``, the RNAV-only kind. A fix the
CIFP publishes as a combined intersection and RNAV waypoint, as a named intersection or not at all
is left out, so the list holds exactly the fixes an aircraft needs RNAV to file.

Two SID facts are computed here rather than transcribed. ``climbViaEligible`` follows FAA JO 7110.65
4-3-2 c as ZOA applies it: a procedure may be cleared "climb via SID" when it publishes crossing
restrictions **or** a top altitude, and when it has no vector segment - so the radar-vector and
vector-hybrid kinds are never eligible, while SNTNA2, which publishes 3,000 as its top altitude and
no crossing restriction, is (the ZOA S1-SFO-0 CBT clears it with "climb via SID, top altitude
3000"). A ``climb_via_eligible`` override replaces that reading outright, for the procedure whose
SOP clears it "climb via SID" against the rule - the OAKLAND vector SID is one. A ``restrictions``
override replaces the CIFP's crossing restrictions outright, for a procedure whose CIFP coding omits
the legs the chart restricts, and sets ``hasCrossingRestrictions`` unless that flag is stated too.
``baseFix`` is the fix the enroute transitions of a SID all begin at - TRUKN2 starts each of
its six transitions at TRUKN - which is the fix a route may exit the procedure at without naming a
transition. It is omitted when the transitions do not agree on one fix, when the procedure codes no
transition at all, and when the fix they agree on is the airport itself, as the vector transitions
of GAPP7 are coded from KSFO.
"""

import re
import sys
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from craft_generator.aircraft_characteristics import AircraftCharacteristic
from craft_generator.chart_text import ChartFacts, TopAltitude
from craft_generator.cifp.airports import AirportRecord
from craft_generator.cifp.airways import AirwayFix, CifpAirway
from craft_generator.cifp.navaids import Navaid
from craft_generator.cifp.records import RunwayRecord
from craft_generator.cifp.sid import CifpSid, Restriction, Transition
from craft_generator.cifp.stars import CifpStar
from craft_generator.cifp.waypoints import RNAV_WAYPOINT
from craft_generator.nct_boundary import NctBoundary
from craft_generator.sop.load import (
    AIRCRAFT_CHARACTERISTICS_FILE,
    AIRCRAFT_TYPES_FILE,
    AIRLINES_FILE,
    COMMON_ARRIVALS_FILE,
    NCT_BOUNDARY_FILE,
    RUNWAY_FAMILY_LENGTH,
    SID_PLACEHOLDER,
    TRAINING_FILE,
    sid_family_of,
)
from craft_generator.sop.model import (
    AircraftClass,
    AircraftGroup,
    AirportInfo,
    AirportInputs,
    AirportTraining,
    Airway,
    AltitudeOutcome,
    AltitudeRule,
    AssignmentCondition,
    AssignmentRule,
    CommonArrival,
    DepartureRunway,
    DepartureSector,
    Destination,
    EquipmentSuffix,
    FleetEntry,
    GateDirection,
    Gates,
    LoaRule,
    LoaRuleKind,
    NoiseWindow,
    Notice,
    ParityRotatedRule,
    PhraseologyRule,
    RouteConnection,
    RouteEntry,
    RouteTokenRule,
    RunwayConfig,
    SidOverride,
    SidTopAltitude,
    SopData,
    SopSource,
    SpecialHandling,
    TecRoute,
    TrainingCourse,
)

Document = dict[str, Any]

PILOT_NAV_KINDS = frozenset({"rnav_pilot_nav", "conventional_pilot_nav"})
RNAV_KIND = "rnav_pilot_nav"
VECTOR_SEGMENT_KINDS = frozenset({"radar_vectors", "vector_hybrid"})
PUBLISHED_TOP_ALTITUDE = "published"
# How many times the shipped V and J airways widen to every V or J airway that shares a fix with one.
AIRWAY_REACH_DEPTH = 2

_CLOCK = re.compile(r"^(?P<hours>[01]\d|2[0-3]):?(?P<minutes>[0-5]\d)$")
_NAVAID_TOKEN = re.compile(r"[A-Z]{2,3}")
_FIX_TOKEN = re.compile(r"[A-Z]{5}")
_PROCEDURE_TOKEN = re.compile(r"(?P<family>[A-Z]{3,5})\d+")
_PROCEDURE_FAMILY_TOKEN = re.compile(rf"(?P<family>[A-Z]{{3,5}}){re.escape(SID_PLACEHOLDER)}")
_HEADING_TOKEN = re.compile(r"H\d{3}")
_AIRWAY_TOKEN = re.compile(r"[A-Z]\d{1,3}")
_AIRWAY_ID = re.compile(r"(?P<letters>[A-Z]+)(?P<number>\d+)")
_STRUCTURED_AIRWAY_LETTERS = frozenset("VJ")
_RNAV_FLAG_AIRWAY_LETTERS = frozenset("QT")
_HEADING_DEGREES = range(1, 361)
_RUNWAY_HEADING_TOKEN = "RH"
_RADAR_VECTORS_TOKEN = "RV"
_VECTOR_ROUTE_PHRASING = "radar_vectors_fix"


@dataclass(frozen=True, slots=True)
class ChartInput:
    """One departure chart: the facts read off its text layer and the URL its PDF came from."""

    facts: ChartFacts
    pdf_url: str


@dataclass(frozen=True, slots=True)
class Provenance:
    """Where a build's machine-read sources came from, as the document records them."""

    cycle: str
    effective: date
    cifp_sha256: str
    charts_api_url: str


@dataclass(frozen=True, slots=True)
class BuildInputs:
    """Every source :func:`build_airport` joins, already parsed.

    ``sids``, ``runways``, ``navaids``, ``waypoints``, ``airport_records`` and ``destination_stars``
    come from the CIFP - the runway records in CIFP order, the navaids and the waypoint type letter
    of every fix keyed by identifier, the airport records by
    ICAO identifier - ``charts`` from the
    charts API and the chart PDFs (keyed by chart name, in the order the API lists them),
    ``aircraft_classes`` from the vNAS specs, and ``fixture_routes`` from the filed route of every
    checked-in fixture of the airport, which name navaids the airport data itself never mentions.

    ``equipment_suffixes``, ``phraseology_rules``, ``route_connections``, ``nct_boundary`` and
    ``aircraft_characteristics`` come from ``generator/shared/``, the YAML every airport inherits;
    the airport's own ``sop.yaml`` overrides a phraseology row by id, and a fleet row that states an
    ``approach_category`` of its own overrides the category the FAA table publishes for the type.

    ``destination_stars`` is every arrival each destination publishes, keyed by ICAO identifier, in
    CIFP order. A destination the FAA file does not carry - every foreign one - is simply absent, as
    is a US airport that publishes no arrival at all; both emit an empty ``arrivals`` list.

    ``airways`` is every US airway the CIFP publishes, keyed by identifier; :func:`build_airport`
    ships the ones the airport files and the V and J airways within ``AIRWAY_REACH_DEPTH`` of them.
    """

    airport: AirportInputs
    sids: dict[str, CifpSid]
    runways: tuple[RunwayRecord, ...]
    navaids: dict[str, Navaid]
    waypoints: Mapping[str, str]
    charts: dict[str, ChartInput]
    aircraft_classes: dict[str, AircraftClass]
    aircraft_characteristics: dict[str, AircraftCharacteristic]
    airport_records: dict[str, AirportRecord]
    destination_stars: dict[str, tuple[CifpStar, ...]]
    airways: Mapping[str, CifpAirway]
    equipment_suffixes: tuple[EquipmentSuffix, ...]
    phraseology_rules: tuple[PhraseologyRule, ...]
    route_connections: tuple[RouteConnection, ...]
    nct_boundary: NctBoundary
    fixture_routes: tuple[str, ...]
    provenance: Provenance


def _with_optional(base: Document, **optional: Any) -> Document:
    base.update({key: value for key, value in optional.items() if value is not None})
    return base


def _texts(values: Sequence[str] | None) -> list[str] | None:
    return None if values is None else list(values)


def _gate_items(gates: Gates) -> Iterator[tuple[GateDirection, tuple[str, ...]]]:
    yield "north", gates.north
    yield "south", gates.south
    yield "oceanic", gates.oceanic


def _clock(value: str, where: str) -> str:
    match = _CLOCK.fullmatch(value.strip())
    if match is None:
        raise ValueError(f"{where}: {value!r} is not a local time such as 22:00 or 2200; the schema wants HHMM")
    return f"{match.group('hours')}{match.group('minutes')}"


def _airport(info: AirportInfo, airport_records: Mapping[str, AirportRecord]) -> Document:
    found = airport_records.get(info.icao)
    if found is None:
        raise ValueError(
            f"sop.yaml airport.icao {info.icao!r}: the CIFP carries no airport record for it, so the document has no reference point; "
            "correct the identifier, as the direction-of-flight rules measure the course from it"
        )
    return {
        "icao": info.icao,
        "faa": info.faa,
        "spoken": info.spoken,
        "clearanceDelivery": info.clearance_delivery,
        "lat": found.latitude,
        "lon": found.longitude,
        "magneticVariation": found.magnetic_variation,
        "elevationFeet": found.elevation_feet,
    }


def _pinned_source(source: SopSource) -> Document:
    return {"url": source.url, "version": source.version, "sha256": source.sha256, "transcribedAt": source.transcribed_at.isoformat()}


def _provenance(sop: SopData, special_handling: SpecialHandling | None, provenance: Provenance) -> Document:
    document: Document = {
        "airac": {"cycle": provenance.cycle, "effective": provenance.effective.isoformat(), "cifpSha256": provenance.cifp_sha256},
        "chartsApi": provenance.charts_api_url,
        "sop": _pinned_source(sop.source),
        "secondarySources": [
            {"id": entry.id, "title": entry.title, "dated": entry.dated.isoformat(), "url": entry.url} for entry in sop.secondary_sources
        ],
    }
    if special_handling is not None:
        document["specialHandling"] = _pinned_source(special_handling.source)
    return document


def _departure_runway(runway: DepartureRunway) -> Document:
    entry: Document = {
        "runway": runway.runway,
        "classes": list(runway.classes),
        "defaultForAirlines": list(runway.default_for_airlines),
        "defaultForGroups": list(runway.default_for_groups),
        "defaultForClasses": list(runway.default_for_classes),
        "onRequestFor": list(runway.on_request_for),
    }
    return _with_optional(entry, note=runway.note)


def _runway_config(config: RunwayConfig) -> Document:
    return {
        "id": config.id,
        "source": config.source,
        "name": config.name,
        "plan": config.plan,
        "trainingWeight": config.training_weight,
        "arrivalRunways": list(config.arrival_runways),
        "departureRunways": [_departure_runway(runway) for runway in config.departure_runways],
    }


def _training(course: TrainingCourse, training: AirportTraining) -> Document:
    document: Document = {
        "source": course.source,
        "stages": [{"id": stage.id, "title": stage.title} for stage in course.stages],
        "course": {"runway": course.runway, "amendment": course.amendment, "fullRoute": course.full_route, "night": course.night},
        "airports": [{"airport": lock.airport, "at": lock.at} for lock in course.airports],
        "configs": [{lock.key: lock.value, "at": lock.at} for lock in training.configs],
        "sids": [{"family": lock.family, "at": lock.at} for lock in training.sids],
        "runways": [{"runway": lock.runway, "at": lock.at} for lock in training.runways],
    }
    return _with_optional(document, otherSids=training.other_sids, noSid=training.no_sid)


def _sector(sector: DepartureSector) -> Document:
    return {"id": sector.id, "name": sector.name, "frequency": sector.frequency}


def _noise_window(window: NoiseWindow) -> Document:
    where = f"sop.yaml noise_windows[{window.id}]"
    entry: Document = {"id": window.id, "start": _clock(window.start, f"{where}.start"), "end": _clock(window.end, f"{where}.end")}
    if window.sunday_end is not None:
        entry["sundayEnd"] = _clock(window.sunday_end, f"{where}.sunday_end")
    return entry


def _aircraft_group(group: AircraftGroup) -> Document:
    return {"classes": list(group.classes), "types": list(group.types)}


def _condition(when: AssignmentCondition) -> Document:
    return _with_optional(
        {},
        configs=_texts(when.configs),
        notConfigs=_texts(when.not_configs),
        noiseWindow=when.noise_window,
        rnav=when.rnav,
        exitFixes=_texts(when.exit_fixes),
        forcedTransition=when.forced_transition,
        tecRouteWithoutDp=when.tec_route_without_dp,
    )


def _assignment_rule(rule: AssignmentRule) -> Document:
    entry: Document = {
        "id": rule.id,
        "source": rule.source,
        "text": rule.text,
        "plan": rule.plan,
        "direction": rule.direction,
        "runwayFamilies": list(rule.runway_families),
        "classes": list(rule.classes),
        "sidFamily": rule.sid_family,
        "sector": rule.sector,
    }
    return _with_optional(
        entry,
        groups=_texts(rule.groups),
        approachCategories=_texts(rule.approach_categories),
        nonDpHeading=rule.non_dp_heading,
        when=None if rule.when is None else _condition(rule.when),
    )


def _altitude_outcome(outcome: AltitudeOutcome, where: str) -> Document:
    if outcome.kind != "interim":
        return {"kind": outcome.kind}
    if outcome.feet is None:
        raise ValueError(f"{where}: an interim altitude outcome needs `feet`")
    return {"kind": "interim", "feet": outcome.feet}


def _altitude_rule(rule: AltitudeRule) -> Document:
    entry: Document = {
        "id": rule.id,
        "source": rule.source,
        "text": rule.text,
        "plan": rule.plan,
        "runwayFamilies": list(rule.runway_families),
        "classes": list(rule.classes),
        "outcome": _altitude_outcome(rule.outcome, f"sop.yaml altitude_rules[{rule.id}].outcome"),
        "whenTopAltitudePublished": rule.when_top_altitude_published,
        "expectAfterMinutes": rule.expect_after_minutes,
    }
    headings = None if rule.non_dp_headings is None else list(rule.non_dp_headings)
    return _with_optional(entry, groups=_texts(rule.groups), sidFamilies=_texts(rule.sid_families), nonDpHeadings=headings)


def _notice(notice: Notice) -> Document:
    effect: Document = {"kind": notice.effect.kind, "sidFamily": notice.effect.sid_family}
    return {
        "id": notice.id,
        "source": notice.source,
        "dated": notice.dated.isoformat(),
        "text": notice.text,
        "plan": notice.plan,
        "effect": _with_optional(effect, heading=notice.effect.heading),
        "defaultActive": notice.default_active,
    }


def _equipment_suffix(suffix: EquipmentSuffix) -> Document:
    return {
        "suffix": suffix.suffix,
        "rnav": suffix.rnav,
        "gnss": suffix.gnss,
        "rvsm": suffix.rvsm,
        "transponderModeC": suffix.transponder_mode_c,
        "text": suffix.text,
    }


def _route_connection(connection: RouteConnection) -> Document:
    return {
        "id": f"CONN-{connection.from_fix}-{connection.to}",
        "from": connection.from_fix,
        "to": connection.to,
        "connects": connection.connects,
        "source": connection.source,
        "text": f"{connection.from_fix} {connection.connects} connects to {connection.to}",
    }


def _airway_fix(fix: AirwayFix) -> Document:
    entry: Document = {"fix": fix.fix, "navaid": fix.section == "navaid"}
    return _with_optional(entry, mea=fix.mea, maa=fix.maa, distanceNm=fix.distance_nm)


def _airway(airway: CifpAirway, *, structured: bool, one_way: bool) -> Document:
    entry = _with_optional({"id": airway.id, "rnav": airway.rnav}, level=airway.level if structured else None)
    entry["oneWay"] = one_way
    if structured:
        entry["stretches"] = [[_airway_fix(fix) for fix in stretch] for stretch in airway.stretches]
    return entry


def _airway_sort_key(airway_id: str) -> tuple[str, int]:
    match = _AIRWAY_ID.fullmatch(airway_id)
    if match is None:
        return airway_id, 0
    return match["letters"], int(match["number"])


def _reach(structured: Mapping[str, CifpAirway], seeds: set[str], depth: int) -> set[str]:
    """Return the seeds and every airway reached from them by sharing a fix, ``depth`` times over."""
    by_fix: dict[str, set[str]] = {}
    for airway in structured.values():
        for fix in {fix.fix for stretch in airway.stretches for fix in stretch}:
            by_fix.setdefault(fix, set()).add(airway.id)
    reached = set(seeds)
    frontier = set(seeds)
    for _ in range(depth):
        fixes = {fix.fix for airway_id in frontier for stretch in structured[airway_id].stretches for fix in stretch}
        frontier = {neighbour for fix in fixes for neighbour in by_fix[fix]} - reached
        reached |= frontier
    return reached


def _shipped_airways(cifp_airways: Mapping[str, CifpAirway], filed_ids: frozenset[str], one_way_rows: Sequence[Airway]) -> list[Document]:
    """Return the airways the airport data ships, sorted by letter and number.

    The V and J airways the airport files carry their structure, widened by
    :data:`AIRWAY_REACH_DEPTH` to every V or J airway sharing a fix with a shipped one. The Q and T
    airways it files carry their RNAV flag alone. A Y airway ships from neither: the CIFP codes it
    conventional, so the engine keeps reading it by its letter. A filed identifier the CIFP does not
    publish is skipped. The hand-maintained rows of ``shared/airways.yaml`` merge in by identifier and
    state ``oneWay``; one the CIFP does not ship is emitted as a conventional airway with no structure.
    """
    structured = {airway_id: airway for airway_id, airway in cifp_airways.items() if airway_id[0] in _STRUCTURED_AIRWAY_LETTERS}
    one_way = {row.id: row.one_way for row in one_way_rows}
    reached = _reach(structured, {airway_id for airway_id in filed_ids if airway_id in structured}, AIRWAY_REACH_DEPTH)
    rows = {airway_id: _airway(structured[airway_id], structured=True, one_way=one_way.get(airway_id, False)) for airway_id in reached}
    for airway_id in filed_ids:
        if airway_id in cifp_airways and airway_id[0] in _RNAV_FLAG_AIRWAY_LETTERS:
            rows[airway_id] = _airway(cifp_airways[airway_id], structured=False, one_way=one_way.get(airway_id, False))
    for row in one_way_rows:
        rows.setdefault(row.id, {"id": row.id, "rnav": False, "oneWay": row.one_way})
    return [rows[airway_id] for airway_id in sorted(rows, key=_airway_sort_key)]


def _common_arrival(arrival: CommonArrival) -> Document:
    entry: Document = {
        "id": arrival.id,
        "source": arrival.source,
        "text": arrival.text,
        "destinations": list(arrival.destinations),
    }
    _with_optional(entry, classes=_texts(arrival.classes), cargo=arrival.cargo or None)
    entry["family"] = arrival.family
    entry["transitions"] = list(arrival.transitions)
    return entry


def _phraseology_rules(
    shared: Sequence[PhraseologyRule], airport: Sequence[PhraseologyRule], special_handling: SpecialHandling | None
) -> list[Document]:
    """Join the phraseology rows every airport shares with the rows one airport states itself.

    Args:
        shared: The inherited rows, in the order ``shared/phraseology_rules.yaml`` states them.
        airport: The rows the airport's ``sop.yaml`` states, in its file order.
        special_handling: The shared ZOA CPS-004 3.1 block, whose rule row the fleet's ``handling``
            cites by id, or ``None`` when ``shared/aircraft_types.yaml`` carries none.

    Returns:
        The shared rows in shared-file order, each replaced in place by the airport row of the same
        id where the airport states one, followed by the rows only the airport has, in its file order,
        and last the CPS-004 rule row.
    """
    overrides = {rule.id: rule for rule in airport}
    shared_ids = {rule.id for rule in shared}
    rules = [overrides.get(rule.id, rule) for rule in shared]
    rules += [rule for rule in airport if rule.id not in shared_ids]
    if special_handling is not None:
        rules.append(special_handling.rule)
    return [{"id": rule.id, "source": rule.source, "text": rule.text} for rule in rules]


def _arrivals(icao: str, destination_stars: Mapping[str, tuple[CifpStar, ...]]) -> list[Document]:
    """Return the arrivals a destination publishes, sorted by identifier, empty when it publishes none."""
    published = destination_stars.get(icao, ())
    arrivals = [{"id": star.id, "family": star.family, "rnav": star.rnav, "transitions": list(star.transitions)} for star in published]
    return sorted(arrivals, key=lambda arrival: str(arrival["id"]))


def _destination(
    destination: Destination,
    airport_records: Mapping[str, AirportRecord],
    boundary: NctBoundary,
    destination_stars: Mapping[str, tuple[CifpStar, ...]],
) -> Document:
    latitude, longitude = destination.lat, destination.lon
    if latitude is None or longitude is None:
        found = airport_records.get(destination.icao)
        if found is None:
            raise ValueError(
                f"routes.yaml destinations[{destination.icao}]: the CIFP has no airport record for {destination.icao!r} and the row gives no "
                "lat/lon; add hand coordinates to that row, as the FAA file carries US airports only"
            )
        latitude, longitude = found.latitude, found.longitude
    return {
        "icao": destination.icao,
        "spoken": destination.spoken,
        "short": destination.short,
        "also": list(destination.also),
        "artcc": destination.artcc,
        "nct": boundary.contains(latitude, longitude) and destination.outside_nct is None,
        "lat": latitude,
        "lon": longitude,
        "arrivals": _arrivals(destination.icao, destination_stars),
    }


def _approach_category(entry: FleetEntry, characteristics: Mapping[str, AircraftCharacteristic]) -> str:
    """Return the approach category of one fleet type: the row's own, else the FAA table's."""
    if entry.approach_category is not None:
        return entry.approach_category
    published = characteristics.get(entry.type)
    if published is None or published.aac is None:
        raise ValueError(
            f"routes.yaml fleet[{entry.type}]: no approach category: the FAA table generator/shared/{AIRCRAFT_CHARACTERISTICS_FILE} "
            f"has no AAC for {entry.type}; run craft-gen fetch-aircraft-characteristics or state approach_category on the row with a note"
        )
    return published.aac


_WTC_LETTERS: Mapping[str, frozenset[str]] = {
    "Light": frozenset({"L"}),
    "Medium": frozenset({"M"}),
    "Heavy": frozenset({"H"}),
    "Super": frozenset({"J"}),
    "Light/Medium": frozenset({"L", "M"}),
}


def _check_wtc(entry: FleetEntry, characteristics: Mapping[str, AircraftCharacteristic]) -> None:
    """Fail the build when a fleet row's ``wtc`` is not one the FAA table's category allows.

    The FAA names two categories for a type whose variants straddle them, as ``Light/Medium`` does,
    and the fleet row states the one letter the strip carries, so either is accepted.
    """
    published = characteristics.get(entry.type)
    if published is None:
        return
    letters = _WTC_LETTERS.get(published.wtc)
    if letters is None:
        raise ValueError(
            f"generator/shared/{AIRCRAFT_CHARACTERISTICS_FILE} {entry.type}: the FAA wtc {published.wtc!r} is none of "
            f"{', '.join(_WTC_LETTERS)}; re-run craft-gen fetch-aircraft-characteristics, or add the value to the mapping in merge.py"
        )
    if entry.wtc not in letters:
        raise ValueError(
            f"routes.yaml fleet[{entry.type}]: wtc {entry.wtc!r} disagrees with the FAA table's {published.wtc!r}; correct the row in "
            f"generator/shared/{AIRCRAFT_TYPES_FILE}, whose wtc the FAA states in generator/shared/{AIRCRAFT_CHARACTERISTICS_FILE}"
        )


def _handling(entry: FleetEntry, special_handling: SpecialHandling | None, local_types: frozenset[str]) -> Document | None:
    """Return the ZOA CPS-004 3.1 handling of one fleet type, ``None`` for a type the table does not list.

    The trainer proposes the jet handling and also accepts the turboprop one (user ruling
    2026-09-26), so of the type's own class and its performance class the jet one is proposed and
    the other accepted. ``localSop`` is set where the airport's SOP names the type in an aircraft
    group, which is the SOP defining the type's handling itself.
    """
    performance = entry.performance_class
    if performance is None:
        return None
    where = f"routes.yaml fleet[{entry.type}]"
    if special_handling is None:
        raise ValueError(f"{where}: the type carries a performance_class but no special_handling block was loaded to cite for it")
    pair = {entry.aircraft_class, performance}
    if "J" not in pair:
        raise ValueError(
            f"{where}: class {entry.aircraft_class!r} and performance_class {performance!r} name no jet handling to propose; "
            f"the CPS-004 ruling covers jet and turboprop handling only, so correct the row in generator/shared/{AIRCRAFT_TYPES_FILE}"
        )
    (accept,) = pair - {"J"}
    return {"proposeClass": "J", "acceptClass": accept, "ruleId": special_handling.rule.id, "localSop": entry.type in local_types}


def _fleet_entry(
    entry: FleetEntry,
    characteristics: Mapping[str, AircraftCharacteristic],
    special_handling: SpecialHandling | None,
    local_types: frozenset[str],
) -> Document:
    """Return one fleet row; ``cwt`` is the FAA category and is absent for a type their table omits.

    ``handling`` is present only for a type ZOA CPS-004 3.1 lists; ``local_types`` are the types the
    airport's SOP names in its aircraft groups. The row's ``wtc`` is checked against the FAA table's
    category for the type.
    """
    _check_wtc(entry, characteristics)
    fleet: Document = {
        "type": entry.type,
        "class": entry.aircraft_class,
        "wtc": entry.wtc,
        "suffixes": list(entry.suffixes),
        "airlines": list(entry.airlines),
        "approachCategory": _approach_category(entry, characteristics),
    }
    published = characteristics.get(entry.type)
    if published is not None:
        fleet["cwt"] = published.cwt
    handling = _handling(entry, special_handling, local_types)
    if handling is not None:
        fleet["handling"] = handling
    return fleet


def _sop_named_types(sop: SopData) -> frozenset[str]:
    """Return the types the airport's SOP names in any aircraft group's ``types`` list."""
    return frozenset(designator for group in sop.aircraft_groups.values() for designator in group.types)


def _route_where(route: RouteEntry) -> str:
    return f"routeLibrary.routes[{route.exit_fix} -> {route.destination}].tail"


def _resolved_arrival(
    family: str,
    route: RouteEntry,
    airport_records: Mapping[str, AirportRecord],
    destination_stars: Mapping[str, tuple[CifpStar, ...]],
) -> str:
    """Return the identifier of the one arrival ``family`` the destination publishes."""
    where = _route_where(route)
    destination = route.destination
    if destination not in airport_records:
        raise ValueError(
            f"{where}: the tail names arrival family {family!r} with the {SID_PLACEHOLDER} placeholder, but the FAA file carries no "
            f"procedure for {destination}, so the revision cannot be resolved; write the published identifier literally, {family} plus its "
            "revision, which is then hand-maintained from the destination's own source"
        )
    published = destination_stars.get(destination)
    if published is None:
        raise ValueError(
            f"{where}: the tail names arrival family {family!r}, but {destination} publishes no arrival at all; end the tail on a fix instead"
        )
    matching = sorted(star.id for star in published if star.family == family)
    if not matching:
        raise ValueError(
            f"{where}: the tail names arrival family {family!r}, which {destination} does not publish; it publishes "
            f"{sorted(star.id for star in published)}; correct the family, or end the tail on a fix"
        )
    if len(matching) > 1:
        raise ValueError(
            f"{where}: the tail names arrival family {family!r}, which {destination} publishes as {matching}; the build cannot choose between "
            "them, so write the identifier of the one the route files literally"
        )
    return matching[0]


def _resolved_tail(route: RouteEntry, airport_records: Mapping[str, AirportRecord], destination_stars: Mapping[str, tuple[CifpStar, ...]]) -> str:
    """Return the tail with its trailing arrival resolved to the revision the destination publishes now."""
    tokens = route.tail.split()
    if not tokens:
        return route.tail
    placeholder = _PROCEDURE_FAMILY_TOKEN.fullmatch(tokens[-1])
    if placeholder is not None:
        tokens[-1] = _resolved_arrival(placeholder.group("family"), route, airport_records, destination_stars)
        return " ".join(tokens)
    literal = _PROCEDURE_TOKEN.fullmatch(tokens[-1])
    if literal is not None and route.destination in airport_records:
        raise ValueError(
            f"{_route_where(route)}: the tail ends on the literal arrival {tokens[-1]!r}, but the FAA file carries {route.destination}, so the "
            f"build resolves the published revision itself; write {literal.group('family')}{SID_PLACEHOLDER} instead and let the CIFP supply "
            "the number, which keeps the row current across AIRAC cycles"
        )
    return route.tail


def _route_entry(route: RouteEntry, airport_records: Mapping[str, AirportRecord], destination_stars: Mapping[str, tuple[CifpStar, ...]]) -> Document:
    return {
        "exitFix": route.exit_fix,
        "tail": _resolved_tail(route, airport_records, destination_stars),
        "destination": route.destination,
        "classes": list(route.classes),
        "altitudes": list(route.altitudes),
    }


def _tec_route(route: TecRoute, source: str) -> Document:
    entry: Document = {
        "id": route.id,
        "source": source,
        "kind": route.kind,
        "destination": route.destination,
        "plan": route.plan,
        "runwayFamilies": list(route.runway_families),
        "classes": list(route.classes),
        "route": route.route,
    }
    return _with_optional(entry, initialAltitudeFeet=route.initial_altitude_feet, finalAltitudeFeet=route.final_altitude_feet)


def _tec_routes(inputs: BuildInputs) -> list[Document]:
    tec = inputs.airport.tec
    if tec is None:
        return []
    source = f"{tec.source.title}, {tec.source.url}"
    return [_tec_route(route, source) for route in tec.routes]


def _loa_effect(rule: LoaRuleKind) -> Document:
    if isinstance(rule, ParityRotatedRule):
        return {"kind": rule.kind, "oddCourseFrom": rule.odd_course_from, "oddCourseTo": rule.odd_course_to}
    if isinstance(rule, RouteTokenRule):
        non_rnav_tokens = rule.tokens if rule.non_rnav_tokens is None else rule.non_rnav_tokens
        entry: Document = {"kind": rule.kind, "tokens": list(rule.tokens), "nonRnavTokens": list(non_rnav_tokens)}
        return _with_optional(entry, classes=_texts(rule.classes), rnavOnly=rule.rnav_only or None)
    return {"kind": rule.kind}


def _loa_rule(rule: LoaRule) -> Document:
    entry: Document = {"id": rule.id, "source": rule.source, "text": rule.text, "rule": _loa_effect(rule.rule)}
    return _with_optional(entry, artcc=rule.artcc, destinations=_texts(rule.destinations))


def _loa_rules(inputs: BuildInputs) -> list[Document]:
    """Emit the LOA rows of the airport, the shared rows it inherits joined with its own by the loader."""
    return [_loa_rule(rule) for rule in inputs.airport.loa.rules]


def _route_library(inputs: BuildInputs) -> Document:
    routes = inputs.airport.routes
    return {
        "destinations": [
            _destination(destination, inputs.airport_records, inputs.nct_boundary, inputs.destination_stars) for destination in routes.destinations
        ],
        "telephony": dict(routes.telephony),
        "cargoAirlines": list(routes.cargo_airlines),
        "fleet": [
            _fleet_entry(entry, inputs.aircraft_characteristics, inputs.airport.special_handling, _sop_named_types(inputs.airport.sop))
            for entry in routes.fleet
        ],
        "routes": [_route_entry(route, inputs.airport_records, inputs.destination_stars) for route in routes.routes],
    }


def _transition_spoken(fix: str, navaids: Mapping[str, Navaid], fix_spoken: Mapping[str, str]) -> str:
    navaid = navaids.get(fix)
    if navaid is not None:
        return navaid.name
    spoken = fix_spoken.get(fix)
    return spoken if spoken else fix.capitalize()


def _transition(transition: Transition, override: SidOverride, navaids: Mapping[str, Navaid], fix_spoken: Mapping[str, str], where: str) -> Document:
    if not transition.fixes:
        raise ValueError(f"{where}: transition {transition.name!r} sequences no fix, so it has no terminal fix to speak")
    fix = transition.fixes[-1]
    spoken_as_transition = override.transitions_spoken_as_transition
    if spoken_as_transition is None:
        spoken_as_transition = transition.kind == "enroute"
    return {
        "fix": fix,
        "spoken": _transition_spoken(fix, navaids, fix_spoken),
        "kind": transition.kind,
        "spokenAsTransition": spoken_as_transition,
    }


def _transitions(cifp: CifpSid | None, override: SidOverride, navaids: Mapping[str, Navaid], fix_spoken: Mapping[str, str]) -> list[Document]:
    if cifp is None:
        return []
    where = f"CIFP {cifp.id}"
    transitions = [_transition(transition, override, navaids, fix_spoken, where) for transition in cifp.transitions]
    return sorted(transitions, key=lambda entry: str(entry["fix"]))


def _restriction(restriction: Restriction) -> Document:
    entry: Document = {"fix": restriction.fix, "altitudeDescription": restriction.constraint}
    return _with_optional(entry, altitudeOneFeet=restriction.feet_low, altitudeTwoFeet=restriction.feet_high)


def _top_altitude(override: SidTopAltitude | None, published: TopAltitude, where: str) -> Document:
    kind = override.kind if override is not None else published.kind
    feet = override.feet if override is not None else published.feet
    if kind != "published":
        return {"kind": kind}
    if feet is None:
        raise ValueError(f"{where}: the top altitude is published but carries no feet; state `feet` in the override or fix the chart parser")
    return {"kind": "published", "feet": feet}


def _required(value: Any, where: str, key: str) -> Any:
    if value is None:
        raise ValueError(f"{where}: no CIFP records carry {key!r} for this procedure, so the override must state it")
    return value


def _check_chart_transitions(sid_id: str, chart: ChartInput, transitions: Sequence[Document]) -> None:
    charted = set(chart.facts.transitions.values())
    coded = {str(transition["fix"]) for transition in transitions}
    if not charted or not coded or charted == coded:
        return
    raise ValueError(
        f"{sid_id} ({chart.facts.chart_name}): the chart publishes transitions to {sorted(charted)} but the CIFP codes {sorted(coded)}; "
        "one of the two is stale, so re-capture the chart text or the CIFP rows for this cycle"
    )


def _base_fix(cifp: CifpSid | None, icao: str) -> str | None:
    if cifp is None:
        return None
    first_fixes = {transition.fixes[0] for transition in cifp.transitions if transition.fixes}
    if len(first_fixes) != 1:
        return None
    fix = first_fixes.pop()
    return None if fix == icao else fix


def _climb_via_eligible(kind: str, top_altitude: Document, *, has_restrictions: bool) -> bool:
    if kind in VECTOR_SEGMENT_KINDS:
        return False
    return has_restrictions or top_altitude["kind"] == PUBLISHED_TOP_ALTITUDE


def _restrictions(override: SidOverride, cifp: CifpSid | None) -> tuple[Sequence[Restriction], bool]:
    """The crossing restrictions a SID emits and whether it has any: a stated list wins over the CIFP's, an explicit flag over both."""
    if override.restrictions is not None:
        restrictions: Sequence[Restriction] = override.restrictions
        derived = bool(override.restrictions)
    elif cifp is not None:
        restrictions = cifp.restrictions
        derived = cifp.has_crossing_restrictions
    else:
        restrictions = ()
        derived = False
    flag = override.has_crossing_restrictions
    return restrictions, derived if flag is None else flag


def _sid(
    chart_name: str,
    chart: ChartInput,
    override: SidOverride,
    cifp: CifpSid | None,
    fix_spoken: Mapping[str, str],
    *,
    navaids: Mapping[str, Navaid],
    icao: str,
) -> Document:
    where = f"overrides.yaml sids[{chart_name}]"
    kind = override.kind if override.kind is not None else _required(None if cifp is None else cifp.kind, where, "kind")
    runways = override.runways if override.runways is not None else _required(None if cifp is None else cifp.runways, where, "runways")
    restrictions, has_restrictions = _restrictions(override, cifp)
    transitions = _transitions(cifp, override, navaids, fix_spoken)
    _check_chart_transitions(override.cifp_id, chart, transitions)
    top_altitude = _top_altitude(override.top_altitude, chart.facts.top_altitude, where)
    entry: Document = {
        "id": override.cifp_id,
        "family": sid_family_of(override.cifp_id, where),
        "chartName": chart_name,
        "spoken": _required(override.spoken, where, "spoken"),
        "kind": kind,
        "rnavRequired": kind == RNAV_KIND,
        "runways": list(runways),
        "transitions": transitions,
        "topAltitude": top_altitude,
        "chartExpectFiledAltitudeMinutes": override.expect_filed_altitude_minutes
        if override.expect_filed_altitude_minutes is not None
        else chart.facts.expect_filed_altitude_minutes,
        "hasCrossingRestrictions": has_restrictions,
        "restrictions": [_restriction(restriction) for restriction in restrictions],
        "climbViaEligible": override.climb_via_eligible
        if override.climb_via_eligible is not None
        else _climb_via_eligible(kind, top_altitude, has_restrictions=has_restrictions),
        "routePhrasing": override.route_phrasing if override.route_phrasing is not None else _route_phrasing(kind),
        "chartFrequencies": [_with_optional({"frequency": frequency.frequency}, note=frequency.note) for frequency in chart.facts.dep_frequencies],
        "chart": {"pdfUrl": chart.pdf_url},
    }
    return _with_optional(
        entry,
        baseFix=_base_fix(cifp, icao),
        crossingRestrictionsByRunwayFamily=None
        if override.crossing_restrictions_by_runway_family is None
        else dict(override.crossing_restrictions_by_runway_family),
        note=override.note,
    )


def _route_phrasing(kind: str) -> str:
    return "transition" if kind in PILOT_NAV_KINDS else "radar_vectors_fix"


def _sids(inputs: BuildInputs) -> list[Document]:
    overrides = inputs.airport.overrides
    documents: list[Document] = []
    for chart_name, chart in inputs.charts.items():
        override = overrides.sids.get(chart_name)
        if override is None:
            known = sorted(overrides.sids)
            raise ValueError(f"overrides.yaml has no `sids` entry for chart {chart_name!r}, which the charts API publishes; it carries {known}")
        documents.append(
            _sid(
                chart_name,
                chart,
                override,
                inputs.sids.get(override.cifp_id),
                overrides.fix_spoken,
                navaids=inputs.navaids,
                icao=inputs.airport.icao,
            )
        )
    return documents


def _wanted_families(document: Document) -> list[tuple[str, str]]:
    wanted = [(rule["sidFamily"], f"assignmentRules[{rule['id']}].sidFamily") for rule in document["assignmentRules"] if rule["sidFamily"]]
    wanted += [(family, f"altitudeRules[{rule['id']}].sidFamilies") for rule in document["altitudeRules"] for family in rule.get("sidFamilies", [])]
    wanted += [(notice["effect"]["sidFamily"], f"notices[{notice['id']}].effect.sidFamily") for notice in document["notices"]]
    return wanted


def _check_sid_families(document: Document) -> None:
    counts = Counter(sid["family"] for sid in document["sids"])
    for family, where in _wanted_families(document):
        if counts[family] != 1:
            ids = sorted(sid["id"] for sid in document["sids"] if sid["family"] == family)
            raise ValueError(
                f"{where}: DP family {family!r} resolves to {counts[family]} procedures {ids}, expected exactly one; "
                f"fix the family or the `cifp_id` of the charts in overrides.yaml. Known families: {sorted(counts)}"
            )


def _gate_directions(document: Document) -> dict[str, list[str]]:
    directions: dict[str, list[str]] = {}
    for direction, fixes in document["gates"].items():
        for fix in fixes:
            directions.setdefault(fix, []).append(direction)
    return directions


def _fixes_needing_a_gate(document: Document) -> list[tuple[str, str]]:
    wanted = [(transition["fix"], f"sids[{sid['id']}].transitions") for sid in document["sids"] for transition in sid["transitions"]]
    wanted += [(route["exitFix"], f"routeLibrary.routes[{route['exitFix']} -> {route['destination']}].exitFix") for route in _routes(document)]
    wanted += [
        (_fix_tokens(route["tail"])[0], f"routeLibrary.routes[{route['exitFix']} -> {route['destination']}].tail")
        for route in _routes(document)
        if _fix_tokens(route["tail"])
    ]
    return wanted


def _routes(document: Document) -> list[Document]:
    return list(document["routeLibrary"]["routes"])


def _check_gate_fixes(document: Document) -> None:
    directions = _gate_directions(document)
    missing = sorted({f"{fix} ({where})" for fix, where in _fixes_needing_a_gate(document) if len(directions.get(fix, [])) != 1})
    if missing:
        raise ValueError(
            f"{len(missing)} fix(es) are not in exactly one gate direction: {missing}; "
            "add each to gates.north, gates.south or gates.oceanic in sop.yaml so the engine can resolve its direction"
        )


def _transition_fixes_by_family(document: Document) -> dict[str, set[str]]:
    return {sid["family"]: {transition["fix"] for transition in sid["transitions"]} for sid in document["sids"]}


def _check_forced_transition(rule: Document, by_family: Mapping[str, set[str]]) -> None:
    forced = rule["when"].get("forcedTransition")
    if forced is None:
        return
    family = rule["sidFamily"]
    if family is None:
        raise ValueError(f"assignmentRules[{rule['id']}].when.forcedTransition names {forced!r} but the rule assigns no DP family")
    known = sorted(by_family.get(family, set()))
    if forced not in known:
        raise ValueError(f"assignmentRules[{rule['id']}].when.forcedTransition {forced!r} is not a transition of {family}#; it has {known}")


def _check_exit_fixes(rule: Document, by_family: Mapping[str, set[str]], gate_fixes: set[str]) -> None:
    known = gate_fixes.union(*by_family.values()) if by_family else gate_fixes
    for fix in rule["when"].get("exitFixes", []):
        if fix not in known:
            raise ValueError(
                f"assignmentRules[{rule['id']}].when.exitFixes names {fix!r}, which is neither a transition of any DP nor a gate fix; "
                "fix the spelling or add it to a gate"
            )


def _check_conditions(document: Document) -> None:
    by_family = _transition_fixes_by_family(document)
    gate_fixes = set(_gate_directions(document))
    for rule in document["assignmentRules"]:
        if "when" not in rule:
            continue
        _check_forced_transition(rule, by_family)
        _check_exit_fixes(rule, by_family, gate_fixes)


def _check_sectors(document: Document) -> None:
    known = {sector["id"] for sector in document["departureSectors"]}
    for rule in document["assignmentRules"]:
        if rule["sector"] not in known:
            raise ValueError(f"assignmentRules[{rule['id']}].sector {rule['sector']!r} is not a departureSectors id; known: {sorted(known)}")


def _config_runways(document: Document) -> list[tuple[str, str]]:
    wanted: list[tuple[str, str]] = []
    for config in document["runwayConfigs"]:
        wanted += [(runway, f"runwayConfigs[{config['id']}].arrivalRunways") for runway in config["arrivalRunways"]]
        wanted += [(runway["runway"], f"runwayConfigs[{config['id']}].departureRunways") for runway in config["departureRunways"]]
    for plan, directions in document["directionRunwayPreference"].items():
        for direction, preference in directions.items():
            wanted += [(runway, f"directionRunwayPreference.{plan}.{direction}.{family}") for family, runway in preference.items()]
    return wanted


def _check_runways(document: Document, runways: Sequence[RunwayRecord]) -> None:
    published = [record.designator for record in runways]
    for runway, where in _config_runways(document):
        if runway not in published:
            raise ValueError(f"{where}: runway {runway!r} has no CIFP runway record at this airport; it publishes {published}")


_AIRLINE_DEFAULT_RULE = "RWY-AIRLINE-DEFAULT"
_GROUP_DEFAULT_RULE = "RWY-GROUP-DEFAULT"
_PARKING_RULE = "RWY-PARKING"


def _airline_classes(document: Document) -> dict[str, set[str]]:
    """Return the aircraft classes every airline flies, read off the fleet types that name it."""
    flown: dict[str, set[str]] = {}
    for entry in document["routeLibrary"]["fleet"]:
        for code in entry["airlines"]:
            flown.setdefault(str(code), set()).add(str(entry["class"]))
    return flown


def _check_runway_defaults(document: Document) -> None:
    """Check that every airline and group a departure runway defaults can be spoken and cited."""
    telephony = document["routeLibrary"]["telephony"]
    flown = _airline_classes(document)
    rules = {rule["id"] for rule in document["phraseologyRules"]}
    for config in document["runwayConfigs"]:
        for runway in config["departureRunways"]:
            at = f"runwayConfigs[{config['id']}].departureRunways[{runway['runway']}]"
            codes = runway["defaultForAirlines"]
            if codes:
                for code in codes:
                    if code not in telephony:
                        raise ValueError(f"{at}.defaultForAirlines: {code!r} has no telephony entry in routes.yaml")
                    flies = sorted(flown.get(code, set()))
                    if not set(flies) & set(runway["classes"]):
                        raise ValueError(
                            f"{at}.defaultForAirlines: {code!r} flies {flies}, and the row's `classes` are {list(runway['classes'])}; "
                            f"a runway cannot be the default for an airline that may not use it; correct the row in sop.yaml, or the types "
                            f"the airline flies in generator/shared/{AIRLINES_FILE}"
                        )
                if _AIRLINE_DEFAULT_RULE not in rules:
                    raise ValueError(
                        f"{at}.defaultForAirlines: the airport has no {_AIRLINE_DEFAULT_RULE} phraseology row, which the engine cites "
                        f"when an airline default settles the runway; add a row with that id to sop.yaml phraseology_rules"
                    )
            if runway["defaultForGroups"] and _GROUP_DEFAULT_RULE not in rules:
                raise ValueError(
                    f"{at}.defaultForGroups: the airport has no {_GROUP_DEFAULT_RULE} phraseology row, which the engine cites when a "
                    f"group default settles the runway; add a row with that id to sop.yaml phraseology_rules"
                )


def _check_parking_rule(document: Document) -> None:
    """Check that an airport whose parallels follow the parking spot has the row the engine cites for it."""
    families = document["parkingRunwayFamilies"]
    if families and _PARKING_RULE not in {rule["id"] for rule in document["phraseologyRules"]}:
        raise ValueError(
            f"parkingRunwayFamilies {list(families)}: the airport has no {_PARKING_RULE} phraseology row, which the engine cites "
            f"when either parallel of such a family grades correct; add a row with that id to sop.yaml phraseology_rules"
        )


def _check_fleet(document: Document) -> None:
    classes = document["aircraftClasses"]
    for entry in document["routeLibrary"]["fleet"]:
        if entry["type"] not in classes:
            raise ValueError(f"routeLibrary.fleet[{entry['type']}]: no aircraft class was resolved for {entry['type']!r} from the vNAS specs")


def _check_destinations(document: Document) -> None:
    known = {destination["icao"] for destination in document["routeLibrary"]["destinations"]}
    for route in _routes(document):
        if route["destination"] not in known:
            raise ValueError(f"routeLibrary.routes[{route['exitFix']} -> {route['destination']}]: destination is not in routeLibrary.destinations")


def _runway_families(runways: Sequence[str]) -> set[str]:
    return {runway[:RUNWAY_FAMILY_LENGTH] for runway in runways}


def _plan_runway_families(document: Document) -> dict[str, set[str]]:
    families: dict[str, set[str]] = {}
    for config in document["runwayConfigs"]:
        families.setdefault(config["plan"], set()).update(_runway_families([runway["runway"] for runway in config["departureRunways"]]))
    return families


def _leading_sid_family(route: str) -> str | None:
    tokens = route.split()
    if not tokens or not tokens[0].endswith(SID_PLACEHOLDER):
        return None
    return tokens[0].removesuffix(SID_PLACEHOLDER)


def _check_tec_route_runways(row: Document, sids: Mapping[str, Document], plans: Mapping[str, set[str]]) -> None:
    family = _leading_sid_family(str(row["route"]))
    if family is None:
        return
    sid = sids.get(family)
    if sid is None:
        raise ValueError(f"tecRoutes[{row['id']}]: route begins on DP family {family!r}, which resolves to no procedure; known: {sorted(sids)}")
    wanted = set(row["runwayFamilies"]) or plans.get(row["plan"], set())
    published = _runway_families(sid["runways"])
    if not wanted & published:
        raise ValueError(
            f"tecRoutes[{row['id']}]: the row departs runway family {sorted(wanted)} of plan {row['plan']}, but {sid['id']} is published for "
            f"{sorted(published)}; correct `runway_families` in tec.yaml, or the DP the route begins on"
        )


def _check_tec_routes(document: Document) -> None:
    sids = {sid["family"]: sid for sid in document["sids"]}
    plans = _plan_runway_families(document)
    for row in document["tecRoutes"]:
        _check_tec_route_runways(row, sids, plans)


def _is_heading_token(token: str) -> bool:
    """Whether a route token is a heading the route departs on: ``RH``, the runway heading, or ``Hnnn``."""
    return token == _RUNWAY_HEADING_TOKEN or _HEADING_TOKEN.fullmatch(token) is not None


def _is_vector_token(token: str) -> bool:
    """Whether a route token is a heading or ``RV``, radar vectors, rather than a fix, an airway or a procedure."""
    return token == _RADAR_VECTORS_TOKEN or _is_heading_token(token)


def _fix_tokens(route: str) -> list[str]:
    """Return the tokens of a route that name something, leaving out ``RH``, ``RV`` and ``Hnnn``.

    ``RH`` is also the identifier of the Arsha NDB, so a navaid lookup must never see these tokens.
    """
    return [token for token in route.split() if not _is_vector_token(token)]


def _vector_sid_families(document: Document) -> frozenset[str]:
    """Return the DP families flown on radar vectors, the ones filed with the airport navaid after them."""
    return frozenset(sid["family"] for sid in document["sids"] if sid["routePhrasing"] == _VECTOR_ROUTE_PHRASING)


def _empty_tail_error(head: str, vector_families: frozenset[str]) -> str | None:
    if _is_heading_token(head):
        return f"nothing follows {head!r}; a heading is followed by fixes and airways, or by RV alone for radar vectors direct"
    family = _PROCEDURE_FAMILY_TOKEN.fullmatch(head)
    if family is not None and family.group("family") not in vector_families:
        return (
            f"nothing follows {head!r}, which is flown by the pilot rather than on radar vectors; only a radar-vector DP stands bare, "
            "so add the fixes and airways the route files, or RV alone"
        )
    return None


def _tail_error(head: str, tail: Sequence[str]) -> str | None:
    misplaced = next((token for token in tail if _is_heading_token(token)), None)
    if misplaced is not None:
        return f"route carries {misplaced!r} after its head; RH and a heading Hnnn stand only at the head of a route"
    if _RADAR_VECTORS_TOKEN not in tail:
        return None
    if len(tail) > 1:
        return "route carries 'RV' beside other tokens after its head; RV stands only alone after the head, as in 'RH RV'"
    if _is_heading_token(head) or _PROCEDURE_FAMILY_TOKEN.fullmatch(head) is not None:
        return None
    return f"route carries 'RV' after the fix or airway {head!r}; RV follows only RH, a heading Hnnn or a DP family"


def tec_route_grammar_error(route: str, vector_families: frozenset[str]) -> str | None:
    """Return why a TEC route breaks the row grammar, or None where it reads.

    A route is a head, then either fixes and airways, ``RV`` alone, or nothing. The head is a DP
    family (``TRUKN#``), a heading ``H001`` through ``H360``, ``RH`` for the runway heading, or a fix
    or an airway. ``RH`` and ``Hnnn`` stand only as the head, and ``RV`` only as the whole tail after
    a heading or a DP family, never after a fix or an airway. A heading or a DP family flown by the
    pilot is never followed by nothing; a radar-vector DP family is, and the flight is then vectored
    direct to the destination.

    Args:
        route: The route as ``tec.yaml`` writes it, e.g. ``H270 OSI`` or ``OAK# RV``.
        vector_families: The DP families whose SID is flown on radar vectors.

    Returns:
        The reason the route is malformed, or None.
    """
    tokens = route.split()
    if not tokens:
        return "the route is empty; write a head, then fixes and airways or RV"
    head, tail = tokens[0], tokens[1:]
    if head == _RADAR_VECTORS_TOKEN:
        return "route begins on 'RV', which has no head to follow; write RH, a heading Hnnn or a DP family before it"
    if _HEADING_TOKEN.fullmatch(head) and int(head[1:]) not in _HEADING_DEGREES:
        return f"route begins on {head!r}, which is no magnetic heading; write H001 through H360"
    return _tail_error(head, tail) if tail else _empty_tail_error(head, vector_families)


def _check_tec_heads(document: Document) -> None:
    """Check every TEC row against the route grammar, and the rules keyed on a row that begins on a heading."""
    vector_families = _vector_sid_families(document)
    for row in document["tecRoutes"]:
        error = tec_route_grammar_error(str(row["route"]), vector_families)
        if error is not None:
            raise ValueError(f"tecRoutes[{row['id']}]: {error}")
    for rule in document["assignmentRules"]:
        if rule.get("when", {}).get("tecRouteWithoutDp") is not True or rule["sidFamily"] is None:
            continue
        raise ValueError(
            f"assignmentRules[{rule['id']}]: the row is keyed on a TEC route without a DP, so it clears the flight on a heading and assigns no "
            f"DP family, but it names {rule['sidFamily']!r}; write `sid_family: null` with a `non_dp_heading` in sop.yaml"
        )


def _tec_destination_error(row: Document, inside_nct: bool) -> str | None:
    """Return why a row's kind does not fit whether its destination lies inside NCT, or None where it does."""
    if row["kind"] == "tec" and not inside_nct:
        return (
            f"tec.yaml routes[{row['id']}]: destination {row['destination']} lies outside the NCT terminal polygon "
            f"(generator/shared/{NCT_BOUNDARY_FILE}); a TEC route is issued only to a field inside NCT"
        )
    if row["kind"] == "tool" and inside_nct:
        return (
            f"tec.yaml routes[{row['id']}]: destination {row['destination']} lies inside NCT; "
            "a tool row is transcribed only for a field outside NCT, and a field inside it takes a tec row"
        )
    return None


def _check_tec_destinations_inside_nct(document: Document) -> None:
    """Check that every TEC route is issued to a destination inside NCT, and every tool row to one outside it.

    A TEC or tool row whose destination the route library does not hold fails first, since whether it lies inside NCT cannot be read.
    An ADR row is not checked: it is a departure route to a field outside the terminal area by definition, and the same file carries every kind.
    """
    inside = {row["icao"]: row["nct"] for row in document["routeLibrary"]["destinations"]}
    for row in document["tecRoutes"]:
        if row["kind"] in ("tec", "tool") and str(row["destination"]) not in inside:
            raise ValueError(f"tec.yaml routes[{row['id']}]: destination {row['destination']} is not in routes.yaml destinations")
        error = _tec_destination_error(row, inside.get(str(row["destination"])) is True)
        if error is not None:
            raise ValueError(error)


def _check_outside_nct(document: Document, inputs: BuildInputs) -> None:
    """Check that no destination states ``outside_nct`` where the terminal polygon already excludes it."""
    rows = {row["icao"]: row for row in document["routeLibrary"]["destinations"]}
    for destination in inputs.airport.routes.destinations:
        row = rows[destination.icao]
        if destination.outside_nct is None or inputs.nct_boundary.contains(float(row["lat"]), float(row["lon"])):
            continue
        raise ValueError(
            f"routes.yaml destinations[{destination.icao}]: outside_nct is stated but the NCT terminal polygon already excludes "
            f"{destination.icao}; drop the key"
        )


def _destination_identifiers(document: Document) -> frozenset[str]:
    """Return the FAA identifier of every route-library destination, the ICAO code without its leading ``K``.

    A gate entry that is one of these stands in for the exit fix of a route vectored direct to that
    destination; a vectors-direct phrase never speaks it, so it asks for no navaid name.
    """
    icaos = [str(row["icao"]) for row in document["routeLibrary"]["destinations"]]
    return frozenset(icao[1:] if len(icao) == 4 and icao.startswith("K") else icao for icao in icaos)


def _route_navaid_tokens(document: Document) -> list[tuple[str, str]]:
    wanted: list[tuple[str, str]] = []
    for route in _routes(document):
        wanted += [(token, f"routeLibrary.routes[{route['exitFix']} -> {route['destination']}].tail") for token in _fix_tokens(str(route["tail"]))]
    for row in document["tecRoutes"]:
        wanted += [(token, f"tecRoutes[{row['id']}].route") for token in _fix_tokens(str(row["route"]))]
    stand_ins = _destination_identifiers(document)
    for direction, fixes in document["gates"].items():
        wanted += [(fix, f"gates.{direction}") for fix in fixes if fix not in stand_ins]
    for sid in document["sids"]:
        wanted += [(transition["fix"], f"sids[{sid['id']}].transitions") for transition in sid["transitions"]]
    for connection in document["routeConnections"]:
        wanted += [(connection["from"], f"routeConnections[{connection['id']}]"), (connection["to"], f"routeConnections[{connection['id']}]")]
    return wanted


def _document_navaid_tokens(document: Document) -> dict[str, str]:
    """Return every navaid the airport data itself names, mapped to the first row that names it."""
    found: dict[str, str] = {}
    for token, where in _route_navaid_tokens(document):
        if _NAVAID_TOKEN.fullmatch(token):
            found.setdefault(token, where)
    found.pop(document["airport"]["faa"], None)
    return found


def _fixture_navaid_tokens(document: Document, inputs: BuildInputs) -> set[str]:
    """Return every navaid the checked-in fixtures file that the airport data itself does not name."""
    tokens = {token for route in inputs.fixture_routes for token in _fix_tokens(route) if _NAVAID_TOKEN.fullmatch(token)}
    return tokens - {document["airport"]["faa"]}


def _rnav_waypoints(document: Document, inputs: BuildInputs) -> list[str]:
    """Return every fix the airport data or its fixtures file that the CIFP publishes as RNAV-only."""
    tokens = {token for token, _ in _route_navaid_tokens(document)}
    tokens |= {token for route in inputs.fixture_routes for token in route.split()}
    filed = {token for token in tokens if _FIX_TOKEN.fullmatch(token)}
    return sorted(token for token in filed if inputs.waypoints.get(token) == RNAV_WAYPOINT)


def _filed_airway_ids(document: Document, inputs: BuildInputs) -> frozenset[str]:
    """Return every airway identifier the airport data, its LOA rows or its fixtures file.

    The tokens are the ones :func:`_rnav_waypoints` reads plus the route tokens of the LOA rows,
    which name airways no route writes (J92, Q174). A heading such as ``H090`` has the shape of an
    airway identifier and is dropped.
    """
    tokens = {token for token, _ in _route_navaid_tokens(document)}
    tokens |= {token for route in inputs.fixture_routes for token in route.split()}
    tokens |= {token for row in document["loaRules"] for token in row["rule"].get("tokens", [])}
    return frozenset(token for token in tokens if _AIRWAY_TOKEN.fullmatch(token) and not _is_heading_token(token))


def _fix_spoken(document: Document, inputs: BuildInputs) -> dict[str, str]:
    tokens = set(_document_navaid_tokens(document)) | _fixture_navaid_tokens(document, inputs)
    named = {token: inputs.navaids[token].spoken for token in sorted(tokens) if token in inputs.navaids}
    shared = {row.id: row.spoken for row in inputs.airport.navaid_names if row.id in tokens}
    return {**named, **shared, **inputs.airport.overrides.fix_spoken}


def _check_fix_spoken(document: Document) -> None:
    spoken = document["fixSpoken"]
    missing = sorted((token, where) for token, where in _document_navaid_tokens(document).items() if token not in spoken)
    if missing:
        listed = "; ".join(f"{token} (from {where})" for token, where in missing)
        raise ValueError(
            f"fixSpoken: navaid {listed} has no name in the CIFP and no fix_spoken override; add one to generator/shared/navaid_names.yaml "
            "for a navaid the CIFP does not carry (decommissioned or foreign), or to overrides.yaml fix_spoken to correct a CIFP spelling"
        )


def _check_common_arrivals(document: Document) -> None:
    """Check that every common-arrival row names a family its destinations really publish.

    A destination the route library does not hold, or one the CIFP publishes no arrival for - every
    foreign field - is passed over: there is nothing to hold the row against.
    """
    published = {row["icao"]: row["arrivals"] for row in document["routeLibrary"]["destinations"]}
    for row in document["commonArrivals"]:
        for icao in row["destinations"]:
            arrivals = published.get(icao)
            if not arrivals:
                continue
            families = sorted({str(arrival["family"]) for arrival in arrivals})
            if row["family"] in families:
                continue
            raise ValueError(
                f"commonArrivals[{row['id']}]: {icao} publishes no {row['family']} arrival; it publishes {families}. "
                f"Correct the family in generator/shared/{COMMON_ARRIVALS_FILE}, or comment the row out where the cycle dropped the procedure"
            )


def _check_training_sids(document: Document, training: AirportTraining) -> None:
    published = {sid["family"] for sid in document["sids"]}
    where = f"{document['airport']['icao'].lower()}/{TRAINING_FILE}"
    for lock in training.sids:
        if lock.family not in published:
            raise ValueError(
                f"{where} sids[{lock.row}].families: SID family {lock.family!r} is no procedure of this airport; it publishes "
                f"{sorted(published)}. Name the family without its version, e.g. NIMI for NIMI7, or drop it"
            )


def _check(document: Document, inputs: BuildInputs) -> None:
    _check_sid_families(document)
    _check_training_sids(document, inputs.airport.training)
    _check_gate_fixes(document)
    _check_conditions(document)
    _check_sectors(document)
    _check_runways(document, inputs.runways)
    _check_runway_defaults(document)
    _check_parking_rule(document)
    _check_fleet(document)
    _check_destinations(document)
    _check_outside_nct(document, inputs)
    _check_tec_routes(document)
    _check_tec_heads(document)
    _check_tec_destinations_inside_nct(document)
    _check_common_arrivals(document)
    _check_fix_spoken(document)


def _trailing_procedure(tail: str) -> str | None:
    """Return the procedure family the last token of a route tail names, or None when it names none."""
    tokens = tail.split()
    if not tokens:
        return None
    found = _PROCEDURE_TOKEN.fullmatch(tokens[-1])
    return None if found is None else found.group("family")


def _loa_claimed_arrivals(document: Document) -> dict[str, tuple[str, frozenset[str]]]:
    """Map every token an LOA route row names to that row and the destinations it covers."""
    destinations = document["routeLibrary"]["destinations"]
    claimed: dict[str, tuple[str, frozenset[str]]] = {}
    for rule in document["loaRules"]:
        if rule["rule"]["kind"] != "route":
            continue
        covered = set(rule.get("destinations", []))
        covered |= {entry["icao"] for entry in destinations if entry["artcc"] == rule.get("artcc")}
        for token in rule["rule"]["tokens"]:
            claimed.setdefault(token, (rule["id"], frozenset(covered)))
    return claimed


def _warn_route_arrivals(document: Document) -> None:
    claimed = _loa_claimed_arrivals(document)
    for route in _routes(document):
        family = _trailing_procedure(str(route["tail"]))
        names = claimed.get(family) if family is not None else None
        if names is not None and route["destination"] not in names[1]:
            print(
                f"warning: routeLibrary.routes[{route['exitFix']} -> {route['destination']}].tail ends on the {family} arrival, which "
                f"{names[0]} names for {sorted(names[1])}",
                file=sys.stderr,
            )


def gate_coverage(document: Document) -> list[str]:
    """Return the gate fixes no route of the route library leaves the DP at.

    A gate fix with no route is an ordinary gap while the library is being built up, so the build
    reports it on request rather than warning about it.

    Args:
        document: The airport document :func:`build_airport` produced.

    Returns:
        The gate fixes of every direction that no ``routeLibrary`` route names as its exit fix, sorted.
    """
    used = {route["exitFix"] for route in _routes(document)}
    return sorted(fix for fix in _gate_directions(document) if fix not in used)


def _warn(document: Document, inputs: BuildInputs) -> None:
    assigned = {rule["sidFamily"] for rule in document["assignmentRules"]}
    unassigned = sorted(sid["id"] for sid in document["sids"] if sid["family"] not in assigned)
    for sid_id in unassigned:
        print(f"warning: {sid_id} is issued by no assignment rule; the engine can never select it", file=sys.stderr)
    unnamed = sorted(token for token in _fixture_navaid_tokens(document, inputs) if token not in document["fixSpoken"])
    if unnamed:
        print(f"warning: {len(unnamed)} navaid(s) on worksheet routes have no spoken name: {', '.join(unnamed)}", file=sys.stderr)
    _warn_route_arrivals(document)


def build_airport(inputs: BuildInputs) -> Document:
    """Join every source into the airport document the web app loads.

    Args:
        inputs: The parsed CIFP, chart, vNAS and YAML sources of one airport.

    Returns:
        The document, shaped as ``data/schema/airport.schema.json`` describes. Integrity problems
        that only warn are printed to stderr.

    Raises:
        ValueError: Two sources disagree, or a rule, runway, fix, navaid name, fleet type or
            destination does not resolve, or a fleet type states no approach category and the FAA
            table publishes none for it. Every message names the row it came from.
    """
    sop = inputs.airport.sop
    document: Document = {
        "airport": _airport(sop.airport, inputs.airport_records),
        "provenance": _provenance(sop, inputs.airport.special_handling, inputs.provenance),
        "runways": [{"designator": record.designator, "magneticBearing": record.magnetic_bearing} for record in inputs.runways],
        "runwayConfigs": [_runway_config(config) for config in sop.runway_configs],
        "departureSectors": [_sector(sector) for sector in sop.departure_sectors],
        "departureStaffingFallbacks": [_sector(sector) for sector in sop.departure_staffing_fallbacks],
        "frequencies": [{"label": option.label, "value": option.value} for option in sop.frequencies],
        "directionRunwayPreference": {
            plan: {direction: dict(preference) for direction, preference in directions.items()}
            for plan, directions in sop.direction_runway_preference.items()
        },
        "parkingRunwayFamilies": list(sop.parking_runway_families),
        "gates": {direction: list(fixes) for direction, fixes in _gate_items(sop.gates)},
        "noSid": {"runwayFamilies": list(sop.no_sid.runway_families), "phrasing": sop.no_sid.phrasing},
        "sids": _sids(inputs),
        "fixSpoken": {},
        "rnavWaypoints": [],
        "assignmentRules": [_assignment_rule(rule) for rule in sop.assignment_rules],
        "noiseWindows": [_noise_window(window) for window in sop.noise_windows],
        "altitudeRules": [_altitude_rule(rule) for rule in sop.altitude_rules],
        "notices": [_notice(notice) for notice in sop.notices],
        "phraseology": {
            "expectAltitude": sop.phraseology.expect_altitude,
            "nonStandardInterimExpectMinutes": sop.phraseology.non_standard_interim_expect_minutes,
            "vectorHybridTransitionsSpoken": sop.phraseology.vector_hybrid_transitions_spoken,
        },
        "phraseologyRules": _phraseology_rules(inputs.phraseology_rules, sop.phraseology_rules, inputs.airport.special_handling),
        "equipmentSuffixes": [_equipment_suffix(suffix) for suffix in inputs.equipment_suffixes],
        "routeConnections": [_route_connection(connection) for connection in inputs.route_connections],
        "airways": [],
        "commonArrivals": [_common_arrival(arrival) for arrival in inputs.airport.common_arrivals],
        "tecRoutes": _tec_routes(inputs),
        "loaRules": _loa_rules(inputs),
        "aircraftClasses": dict(inputs.aircraft_classes),
        "aircraftGroups": {name: _aircraft_group(group) for name, group in sop.aircraft_groups.items()},
        **({"classWords": dict(sop.class_words)} if sop.class_words else {}),
        "routeLibrary": _route_library(inputs),
        "training": _training(inputs.airport.training_course, inputs.airport.training),
    }
    document["fixSpoken"] = _fix_spoken(document, inputs)
    document["rnavWaypoints"] = _rnav_waypoints(document, inputs)
    document["airways"] = _shipped_airways(inputs.airways, _filed_airway_ids(document, inputs), inputs.airport.airways)
    _check(document, inputs)
    _warn(document, inputs)
    return document
