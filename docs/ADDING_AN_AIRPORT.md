# Adding an airport

How the KSFO data was built, written as the procedure to repeat for the next airport. An airport is a
directory `generator/airports/<icao>/` of hand-transcribed YAML plus one line in `data/airports.json`. No
code in either half is keyed on KSFO; if adding an airport needs a code change, the change is a new rule
concept and goes into the plan (Linear team CRAFT) first.

Read `docs/ARCHITECTURE.md` for the pipeline and `CLAUDE.md` for the rules of the repo. The field-level
contract is `web/src/data/schema.ts`; the loaders in `generator/src/craft_generator/sop/load.py` enforce it
on the YAML side with named errors, so the fastest way to learn a file's shape is to copy the KSFO file,
edit, and run the build.

## 0. Before starting

Confirm every source exists for the airport. Each one below was needed for KSFO; a missing one is a
plan question, not something to work around in code.

| source | check | KSFO example |
|---|---|---|
| ZOA charts API | `https://charts-api.oakartcc.org/v1/charts?apt=<FAA>` returns entries with `chart_code == "DP"` | 12 DP charts for `SFO` |
| FAA CIFP | the airport has `PD` (SID) records and a `PA` (airport) record | 210 SID rows, one airport row |
| ATCT SOP PDF | a stable URL on oakartcc.org; the departure section has a DP-by-direction table and an interim-altitude table | SOP v1.11, sections 1-7, 2-2, 2-4 |
| training material | the position's CBT deck and any published clearance worksheets | S1-SFO-0 CBT (Google Slides), seven S1-SFO-1 worksheets (Google Docs) |
| TEC/ADR routes | `https://reference.oakartcc.org/routes?dep=<FAA>&dest=<FAA>` for each NCT destination | 49 rows transcribed |
| LOAs | the center LOAs that constrain altitude or routing for the destinations the routes reach | ZOA–ZSE |
| operational notices | anything currently turning a SID off or forcing a heading | SEGUL SID off |

The FAA code is the ICAO code without the leading `K`; the CLI derives it, so `--airport KOAK` reads
`generator/airports/koak/` and asks the charts API for `OAK`.

## 1. Pull the raw material into the cache

```sh
cd generator
uv run craft-gen fetch-charts --airport <ICAO>       # cache/charts/<FAA>.json, cache/pdfs/<cycle>/*.PDF
uv run craft-gen fetch-cifp --airport <ICAO>         # cache/cifp/<cycle>/FAACIFP18
```

The cache is `generator/cache/` (gitignored) or `$CRAFT_GEN_CACHE`. Download the SOP PDF by hand into
the cache as well; `verify-sop` names the path it expects once `sop.yaml` has a `source.url`. A
procedure too long for one sheet is listed as `<NAME>` plus `<NAME>, CONT.1` (five of OAK's twelve); the
build reads the sheets as one document under the base name, so `overrides.yaml` lists the base name only.

Get the SOP text for transcription with pypdf into `.tmp/` (never `/tmp`). Tables flatten to one cell per
line; the text is for reading, not parsing. The chart PDFs are parsed by the build itself
(`chart_text.py`): top altitude, transitions, departure frequencies with sector tags, RNAV flag. Chart text
comes out as a bag of lines in scrambled order, with a box's value on the line before or after its label.

Skim the SID records before writing any YAML. For KSFO this is how the four SID kinds were discovered:

| kind | how it shows | KSFO |
|---|---|---|
| `rnav_pilot_nav` | route types 4/5/6 | most SIDs |
| `conventional_pilot_nav` | route types 1/2/3 | MOLEN9 |
| `vector_hybrid` | route types T/V, transitions not on the chart | GAPP7 |
| `radar_vectors` | **no CIFP records at all** | SFO5 |

A radar-vector SID gets every fact from `overrides.yaml`. A vector-hybrid SID has CIFP "transitions" the
chart never names; decide with the trainers whether they are spoken as transitions.

## 2. `sop.yaml`: transcribe the SOP

Start from `generator/airports/ksfo/sop.yaml`; the comments in it say which SOP section each block came
from. Every rule row has `id`, `source`, `text` because the game cites the row, so copy the SOP wording
into `text` and the section into `source`. Quote any YAML string containing a colon, or `check-yaml` in
the hooks rejects the file.

1. **`source`**: title, version, URL, `sha256` of the PDF (`Get-FileHash` on the cached copy), the date, and
   four or five **sentinels**: short strings that pin the transcription (the version string, a section
   heading, a table cell such as `3,000 or CVS x 3,000`, a sentence a rule row depends on). `verify-sop`
   fails when the hash changes and a sentinel disappears; `--allow-sop-drift` downgrades a hash-only
   change to a warning. When it fails, re-read the changed section, fix the rows, then update the hash.
2. **`secondary_sources`**: the CBT deck and anything else rows cite. Record its date. Where it and the SOP
   disagree, the SOP wins, and the row cites both. The KSFO CBT was three years older than the SOP and
   still described a SID that no longer exists; that is why the date matters.
3. **`airport`**: `icao`, `faa`, spoken name, clearance delivery frequency. Coordinates and the magnetic
   variation (which the direction-of-flight altitude checks subtract from the true course) come from the
   CIFP airport row.
4. **`runways`**: every runway the CIFP `PG` records list; the build rejects a runway CIFP does not know.
5. **`runway_configs`**: one per configuration in the SOP, with the plan (`SFOW`/`SFOE`, the SOP's flow
   name), arrival runways, and departure runways with the aircraft classes allowed on each and a `note`
   for conditional ones (KSFO: heavies on 28L/R in 28/01 for performance). Each row also carries
   `training_weight`, how often the scenario generator draws that configuration relative to the others;
   it is a training mix, not SOP data (KSFO: 28/01 at 55 of 100, the rare SFOE configs at 4 each), so
   weight the configurations a trainee meets most on the live field. The config `id` is what
   worksheets and ATIS scenarios name, so use the SOP's own labels (`28/01`, `28 RT`). Where local
   practice sends a class to a runway the SOP tables do not name (KSFO: GA props and turboprops depart
   28R at Echo in 28/01), give that runway row `default_for_classes`; the importer and the scenario
   generator use it before the turn-direction preference. Where one airline parks on the other side
   of the field from the rest of its class (OAK: PCM's props default to 28L, every other prop to 28R),
   give a row of that airline's classes `default_for_airlines: [PCM]`, read ahead of the class default
   for a flight whose callsign carries the code; the code must be one of the airport's `routes.yaml` `airlines` and
   the airport must carry a `RWY-AIRLINE-DEFAULT` row, or the build fails. Where the SOP keeps a type off a
   runway its class would take (OAK: turboprops over 17,000 lbs stay off the 28s, so the Dash 8 departs
   with the jets), give the jets' row `default_for_groups: [jets_and_dh8d]` naming an `aircraft_groups`
   id; it is read after the airline default and before the class default, and needs a
   `RWY-GROUP-DEFAULT` row. A default row is its own
   row: keep the runway's normal-use row for the other classes beside it, or the ATIS stops
   advertising the runway. A runway issued only on request (KSFO: 28L/R
   in 28/01 for oceanic, Far East and cargo flights, SOP 2-1 e) gets `on_request_for: [cargo, heavy,
   oceanic]`; cargo is decided by `cargo: true` on the shared airline row, heavy by the vNAS wake category, oceanic
   by the exit fix's gate, and the importer reads a qualifying flight that files a SID published only for
   that runway as requesting it. Every config row carries `source` (the SOP section, KSFO `SFO ATCT SOP
   1-7`) because the graded "expect runway" element cites the configuration itself. The ATIS panel
   advertises only the rows with none of `default_for_classes`, `default_for_groups`, `default_for_airlines`
   and `on_request_for` ("departing 01L, 01R"
   in 28/01); the student picks the runway and the engine explains it with one of the `RWY-*` rows (see
   step 15).
6. **`departure_sectors`**: id, name, frequency, from the ZOA positions list and the chart's DEP CON boxes.
   **`departure_staffing_fallbacks`**: the combined-sector frequencies from the CBT (not used by the engine
   yet; recorded so the data exists when a staffing scenario is added).
7. **`direction_runway_preference`**: plan → direction → runway family → runway. This encodes the "which
   parallel runway" convention (KSFO: right turn 1R, left turn 1L) that no SOP table states outright; the
   CBT had it.
   **`parking_runway_families`** (optional, default none): the runway families whose parallel follows where the aircraft is parked rather than the first turn (KSFO: `["28"]`, 28L from south of 28L, 28R from north of 28R); where the direction table or an on-request runway settles such a family, either parallel the configuration departs the class from grades correct, each family needs two runways in `runways`, and a non-empty list needs an `RWY-PARKING` row in `phraseology_rules`.
8. **`frequencies`**: the distractor pool for the frequency dropdown: clearance, ground, tower, every
   departure sector nearby, center.
9. **`gates`**: exit fix → SOP direction (`north`/`south`/`oceanic`). Seed it with every CIFP transition
   fix, then add the navaids and fixes filed after radar-vector and vector SIDs, taken from the worksheets
   and the route tool. Every fix in a route library `tail`'s first token must be in exactly one gate; the
   build fails otherwise. Expect to extend this list during validation.
10. **`no_sid`**: which runway families may depart without a DP and how it is phrased (CBT).
11. **`noise_windows`**: local-time windows with `sunday_end` where the SOP differs on Sundays.
12. **`aircraft_groups`** (optional): a named set of aircraft a row addresses at once, by class and by
    type, for a table written against "J & DH8D": `jets_and_dh8d: { classes: [J], types: [DH8D] }`. A
    row lists `groups: [jets_and_dh8d]` beside or instead of `classes`; a row must address somebody.
    **`class_words`** (optional): a map from class letter to the words a reason uses for that class, where the SOP's rows name it differently: KOAK's `J` rows are written for "J & DH8D", so `class_words: { J: jet or DH8D }`. Without it a reason uses the class's own name; it reaches the web as `classWords`.
    **`assignment_rules`**: the DP-by-direction table as ordered rows. Noise rows first, then the SOP
    table top to bottom, then CBT refinements. Fields: `plan`, `direction`, `runway_families`, `classes`
    (and `groups`; `approach_categories: [A, B]` where the SOP says "Cat A/B"; the fleet's categories come
    from the shared FAA table),
    `sid_family` (or `null` plus `non_dp_heading` for a row that clears the flight with no DP:
    `runway heading`, read "via fly runway heading, radar vectors (first fix)", or a magnetic heading
    as an integer, read "via turn left heading two seven zero" with the turn derived as the shorter way
    round from the departure runway's CIFP bearing), `sector`, and `when` with any
    of `configs`, `not_configs`, `noise_window`, `rnav`, `exit_fixes`, `forced_transition`. The engine takes
    the first row whose conditions match **and** whose SID is compatible with the runway, the aircraft's
    RNAV capability, and the filed exit fix; write rows so a fall-through exists for every combination
    (the exhaustive engine test enumerates them and reports what is unreachable). A lesson from KSFO: do
    not add `rnav: false` gates on the fallback rows; the worksheets clear RNAV-capable heavies on the
    radar-vector SID too.
13. **`altitude_rules`**: the interim-altitude table, ordered, with `sid_families` where the SOP names
    SIDs, or `non_dp_headings: [315]` / `[runway heading]` where the altitude belongs to a heading the
    SOP issues without a DP (never both; a row naming neither answers whatever the flight flies).
    `when_top_altitude_published` says what a row does when the chart publishes a top altitude:
    `interim` applies the row anyway (KSFO, on the user's reading of the SOP table), `climb_via` defers to
    the chart and the clearance becomes a plain "climb via SID". Set `expect_after_minutes` from the SOP;
    the clause is only spoken where the chart itself does not publish the expect note (see
    `phraseology.expect_altitude`).
14. **`notices`**: current operational notices that turn a SID off (`effect: {kind: sid_off}`), with
    `default_active`. The engine skips assignment rows for an off SID; scenarios drill both states. A
    notice that says what to issue instead ("SUNNE SID OFF, issue 120 HDG") carries `heading: 120` on the
    effect: the row is then read as clearing the flight on that heading, and the results cite the row and
    the notice.
15. **`phraseology`** toggles: copy the KSFO block and change a toggle only when the airport's trainers
    disagree with a default, during validation. **`phraseology_rules`**: the CRAFT rows every airport
    inherits (the route forms, climb via, maintain, expect, parity, RVSM) live in
    `generator/shared/phraseology_rules.yaml` and are FAA JO 7110.65 citations, so the airport file
    does not repeat them. The airport lists only two kinds of row: an **override** of a shared row,
    stated under the same id with the facility's own `source` and `text` (KSFO overrides `A-CLIMB-VIA`
    and `A-EXPECT` for its SOP interim-altitude table and the 3-minute expect), and the four `RWY-*`
    rows (`RWY-CLASS-DEFAULT`, `RWY-ON-REQUEST`, `RWY-DIRECTION`, `RWY-FIRST`), which every airport must
    state because the engine cites them by id to explain the departure runway: write the `source` and
    `text` for the airport's own runway-assignment practice, or make the text say the mechanism does
    not apply. An airport whose runway rows carry `default_for_airlines` or `default_for_groups` also
    states `RWY-AIRLINE-DEFAULT` or `RWY-GROUP-DEFAULT`, and the build fails without them. A file may state an id once; the build joins shared and airport rows and the airport
    row wins.

Prove it: `uv run craft-gen verify-sop --airport <ICAO>` passes and the loader accepts the file (the build
in step 6 reports loader errors by field).

## 3. `overrides.yaml`: per-SID facts the sources lack

One entry per chart name the charts API returns; the build lists the names it is missing. Each needs
`cifp_id` (the ARINC 424 procedure id, which the chart name does not carry) and `spoken`. Add:

- `kind` when CIFP cannot tell (`radar_vectors`, `vector_hybrid`).
- `runways`, `top_altitude`, `has_crossing_restrictions` for a radar-vector SID (nothing else supplies
  them) and where the SOP or CBT narrows the runways below what CIFP codes (KSFO: SSTIK 1L only, TRUKN 1R
  only off the 01s, because of turn direction).
- `crossing_restrictions_by_runway_family` when one runway's version of the SID has a restriction and
  another's does not (SFO5: the 01 side has a DME crossing, the 28 side does not), because that decides
  "climb via SID except maintain" versus "maintain".
- `restrictions`, a list of rows with `fix`, `constraint` (`at`, `at_or_above`, `at_or_below`, `between`), `feet` and, for `between` only, `feet_high`, when the CIFP codes only part of a procedure: the list replaces the CIFP's crossing restrictions outright and sets `has_crossing_restrictions` unless that is stated too. SKYLINE at KOAK is the case: the CIFP codes only its enroute transitions from WAGES, so the restrictions the chart depicts are transcribed here.
- `route_phrasing` and `transitions_spoken_as_transition` for vector SIDs.
- `climb_via_eligible` where the SOP clears a procedure "climb via SID" against the computed reading
  (OAK# is a vector SID the SOP clears "CVS x FL190"); the override replaces the computation outright.
- `note` with the reasoning and the source, every time.

`fix_spoken` is for corrections only. The build reads every navaid the routes, TEC rows, gates, SID
transitions and fixtures name out of the CIFP navaid records and speaks it as its name plus its facility
word ("Red Bluff VOR"), and pronounceable five-letter fixes are read as words, so an entry is needed only
where the CIFP spells a name badly (`MCK: McCook VOR`, because the file writes `MC COOK`). A row is
emitted exactly as written and wins over the CIFP. A navaid the CIFP does not carry at all, decommissioned
or foreign (ECA, Manteca VOR), is not an airport fact: name it once in `generator/shared/navaid_names.yaml`,
which every airport inherits and this table overrides. A navaid the airport data names that no source
names fails the build; one only a worksheet fixture names is a warning.

## 4. `routes.yaml`: the scenario library

Scenarios are drawn from this file, so its breadth is the game's variety.

What a destination, an airline or an aircraft type *is* holds at every airport, so those facts live once
under `generator/shared/` and this file lists only codes into them (never copy
airport-independent data between airports). A code the shared file lacks fails the load naming the file
to add it to; add the row there first. The route structure is shared the same way: `generator/shared/airways.yaml`
marks the airways flown one way only — the Pacific oceanic routes off the Bay — and every airport inherits
the table, so a level filed on one of them is not read against the odd/even direction-of-flight rule but
against the one-way rule (`A-ONE-WAY-AIRWAY`: any whole thousand up to FL410, odd flight levels above).
`generator/shared/common_arrivals.yaml` is the ZOA "Common ZLA Arrivals from ZOA" sheet, one row per cell
(destinations, classes, cargo mark, arrival family, entry fixes, in the sheet's order): when a flight has to be
put on another arrival of its destination, the engine tries these rows first, then the LOA's fixes, then any
published arrival the flight can fly. Each destination's published arrivals come from the CIFP at build time
(`arrivals` on the destination row: id, family, RNAV flag, enroute transitions), so a row here naming a family
the destination does not publish fails the build; correct the family (the sheet's RUUKI is the CIFP's RUKKI)
or comment the row out where a cycle dropped the procedure.

- **`destinations`**: the ICAO codes the airport's scenarios file to, in draw order. The facts sit in
  `generator/shared/destinations.yaml`: `spoken` (the FAA's name for the field in full, which the clearance
  reads: "cleared to Sacramento International airport"), `short` (the name the amendment reasons use,
  "Sacramento"; left out where it is the spoken name), `also` (every further name a typed clearance may
  give the field, "Sacramento Metro"; a typed clearance may say any of the three), `artcc` (the center, for
  LOA rules), and `lat`/`lon` only for airports outside the CIFP (foreign). Whether a field is inside NCT, which is what lets a TEC route
  to it be issued, is never stated by hand: the build ray-casts the field's coordinates against the NCT
  terminal polygons in `generator/shared/nct_boundary.yaml` (the SimAware TRACON boundary, copied from
  the `vatsim_control_recs` repository; the NCT SOP's complex tables are not the test: Napa and Santa
  Rosa are outside it, Reno inside). A field the polygons hold laterally but another facility owns down to
  the ground states `outside_nct: <reason>` (Concord: Travis Approach's shelf), and the build fails a TEC
  row to a destination outside NCT and an `outside_nct` on a field the polygons already exclude.
  The build fills US coordinates from CIFP `PA` records and fails on a destination it cannot place.
- **`airlines`**: the ICAO codes that fly out of the airport, alphabetical. `generator/shared/airlines.yaml`
  holds each code's `telephony` (the spoken callsign), `cargo: true` for an all-cargo carrier (which is
  what makes a flight a cargo flight for the runway rules) and `types`, every type it operates. An airline
  may be listed although it operates none of the airport's fleet types: it is still spoken and classified
  for the worksheet plans that file its callsign.
- **`fleet`**: the type designators the airport's scenarios draw, in draw order. `generator/shared/
  aircraft_types.yaml` holds each type's class (checked against vNAS `AircraftSpecs.json` EngineType; the
  build fails on a disagreement), wake category and the equipment suffixes it files; a fleet entry's
  airlines are the airport's airlines whose `types` list it, in the airport's airline order. No service
  ceiling: a controller does not apply aircraft performance to a filed altitude.
  The approach category comes from `generator/shared/faa_aircraft_characteristics.yaml` (the FAA Aircraft
  Characteristics Database, refreshed with `craft-gen fetch-aircraft-characteristics`), and the build fails
  naming the type when the FAA states none; an `approach_category` with a `note` on the shared type row
  overrides the table for that one type. Use the ICAO type designators pilots actually file; worksheets
  file `A32N`, which is `A20N` in vNAS, and that alias is still an open item.
- **`routes`**: keyed by `exit_fix` (where the aircraft leaves the SID), with the `tail` from that fix,
  the classes that fly it and plausible cruise altitudes. Take them from the worksheets and the route tool.
  Aim for at least one route per gate fix: a fix no route reaches never appears in a scenario.
  `craft-gen build --coverage` lists them; it is a report, not
  a warning, because the gap is ordinary while the library grows.
  A row is drawn only where it is the correctly-filed plan: the scenario generator runs the amendment
  engine over every draw and redraws one that would take any amendment, so a row that is wrong in some
  configuration, class or suffix is simply not drawn there. For a destination inside the TRACON that
  means one row per distinct tail the TEC rows issue (`OAK V6 SAC` for SFOW props, `OAK V244 ALTAM V392
  SAC` for SFOE props, and so on), with altitudes at or below the cap on the direction-of-flight parity.
  `web/src/scenario/library.test.ts` fails on a row, or an altitude, that is clean nowhere, and prints
  how often each row is clean.

## 5. `tec.yaml`, `loa.yaml` and `training.yaml` (optional files)

All three are optional; a directory without them builds with empty tables, and an airport with no `training.yaml` is open at every stage.

**`tec.yaml`**: transcribe the route tool by hand (it is a Blazor app with no JSON API; wait a few seconds
for it to render before reading). One row per printed line: `destination`, `plan`, `classes`,
`runway_families` (`(1)`/`(28)` tags on the tool; empty means every departure runway of the plan), `route`
with the SID written as `FAMILY#` so an AIRAC bump does not stale it, the trailing altitude pair as
`initial_altitude_feet` / `final_altitude_feet` (the tool prints hundreds of feet as `initial/final`: `030/090`
is 3,000 initial and 9,000 final; a single number, whether a blank final such as `100/` or a bare `060`, is the
final altitude only and the row states no initial; a row printed with no altitude carries
neither key), `kind: adr` for assigned departure routes, which are advisory, and `kind: tool` for the tool's rows to a field outside NCT (the build requires a `tec` row's destination inside NCT and a `tool` row's outside it; a tool row that states an altitude is obligatory and read like a TEC row, one with none is recommended, ARCHITECTURE.md "TEC routes"). The engine flies a TEC-routed
flight at the final altitude exactly, amending a filed altitude up or down to it with parity set aside; a row
that states an initial altitude decides what the clearance climbs the flight to in place of the SOP altitude
row, and a row without one leaves the SOP row in
charge. The web suite prints, per airport, where the SOP row and a TEC initial disagree, for the validation
loop.
Every destination must exist in `routes.yaml`; the build also checks that the DP a row begins on is
published for a runway family the row departs from.

**How a `route` is written.** A route is a head followed by fixes and airways, or by `RV` alone, or by
nothing.
- **The head** is `FAMILY#`, an initial heading `Hnnn` (001–360), `RH` (runway heading), or a fix or
  airway.
- **`RV` alone** is "radar vectors direct" to the destination, for example `RH RV`, `H090 RV` or
  `OAK# RV`.
- **Nothing after the head** is allowed only after a radar-vector SID, for example bare `GAPP#`.
- `RH` and `Hnnn` appear only as the head, and `RV` only as the whole tail. The build rejects any other
  shape and never looks `RH` or `RV` up as a navaid.
- The route box keeps `RH`, `Hnnn` and `RV` as written.
- A vectors-direct row takes its direction, and so its departure sector, from the destination's
  identifier in the gates, so add that identifier to the right gate. For example, KOAK's north gate
  lists `SFO` and `HWD`.

**The TEC route overrides the SOP's departure** (ARCHITECTURE.md "TEC routes"). The
exceptions are a SID the flight cannot fly or the SOP does not put in use from the runway in this
configuration, a noise-abatement row, and a notice. The scenario draw and the worksheet importer move a
flight to a runway its TEC departure is in use from, so every airport needs an `RWY-TEC` phraseology row
beside its other `RWY-*` rows.

**LOA rules** are inter-center agreements, not facts of one field, so they live once in
`generator/shared/loa_rules.yaml` and every airport inherits them: `sources` (title, effective date, URL)
and `rules`, each scoped by `artcc` and/or `destinations`, with `rule.kind` one of `parity_rotated`,
`even`, `odd`, `route`, and an optional `departures: [KOAK, KSFO]` for a row the LOA conditions on the
departure field (a build-time filter, never emitted). An airport's `loa.yaml` is optional and holds only
a row it overrides by id or a row only it has, joined the way the phraseology rows are. Transcribe the
LOA text into `text`, not a paraphrase: the ZOA–ZSE rule the user remembered as "even altitudes" is in
the LOA a rotated course window, and the row carries the LOA's version. An LOA's at-or-below altitude
for a handoff binds the enroute controller, not clearance delivery, so it is not a row.
A `route` rule lists the fixes one of which the route must name; a cell that routes props differently from
jets becomes two rows with `classes: [J]` and `classes: [P, T]`, and a cell whose conventional column reads
"via filed route" carries `rnav_only: true`. A cell that marks some options "(non-RNAV)" lists the fixes of those options in `non_rnav_tokens`, each also in `tokens`; leave out a fix the cell also offers on its own as an RNAV option, and an airway. A row's destinations are checked against
`generator/shared/destinations.yaml`, not the airport's `routes.yaml`, so an LOA row may name a field no
scenario files to; add the field to the shared table first.

**`training.yaml`** says what the vZOA S1 training stages lock at the airport; the stages themselves, in course order, live once in `generator/shared/training_stages.yaml`, and every value here is one of their ids. Anything not listed opens with the airport.

Keys, all optional: `configs` (rows `{plan: OAKE, at: …}` or `{id: …, at: …}`, naming a `runway_configs` plan or one configuration id of `sop.yaml`), `sids` (rows `{families: [NIMI, NUEVO], at: …}`), `other_sids` (the stage for every SID family `sids` does not name), `no_sid` (the stage for a departure cleared with no SID) and `runways` (rows `{runway: "33", at: …}`, a departure runway of some configuration). The stage the airport itself opens at is not a key here: it is the airport's row in the `airports:` list of `generator/shared/training_stages.yaml` (`{airport: KSFO, at: S1-SFO-1}`; the list is required, and an airport with no row is open at every stage). `opens:` in `training.yaml` is an unknown key.

The loader names the file and row of a stage, plan, configuration id or runway that does not exist, a `configs` row that names both or neither of `plan` and `id`, an empty `families` list, and anything named twice. The build checks each SID family against the airport's published procedures, so name the family without its version (`NIMI`, not `NIMI7`).

## 6. Build, fix, commit

```sh
uv run craft-gen build --airport <ICAO>            # writes data/<icao>.json
uv run craft-gen build --airport <ICAO> --check    # must print "unchanged"
uv run craft-gen build --airport <ICAO> --coverage # lists the gate fixes no library route reaches
```

Integrity failures stop the build with the offending id and the fix. Work through them in order:
missing override entries, DP families no procedure has, exit fixes in no gate, runways CIFP does not list,
fleet types vNAS cannot class, destinations CIFP cannot place, TEC rows on an unpublished DP. Warnings
(SIDs no rule issues, worksheet navaids with no spoken name, route tails on an arrival an LOA names for other
destinations) are allowed but list them in the plan; the gate fixes no route reaches are the `--coverage`
report, not a warning.

Then:

1. Add `{ "icao": "<ICAO>", "file": "<icao>.json" }` to `data/airports.json`.
2. Run `pnpm -C web test`. The web suite validates every file in the index against the schema.
3. Extend the web tests that are hard-wired to `@data/ksfo.json` (the exhaustive engine enumeration and
   the schema index test) to loop over the index, so the new airport gets the same coverage.
4. If any chart parsed differently from the KSFO charts, check its pypdf text into
   `generator/tests/fixtures/chart_text/` with a test, so the regex change is pinned.
5. Run `craft-gen build --airport <ICAO> --check`, then commit `data/<icao>.json` with the YAML. CI does not run `build`, so this local check is the only one.

Once the airport is listed in `data/airports.json`, the **AIRAC data refresh** workflow (`.github/workflows/airac.yml`, daily at 12:00 UTC or by hand from the Actions tab) rebuilds it every cycle with `build --skip-sop-verify` and opens or updates the PR `data: AIRAC <cycle>` on branch `airac/<cycle>`. Before merging that PR, run `uv run craft-gen verify-sop --airport <ICAO>` locally, since the runner cannot download the SOP and CPS-004 PDFs and skips their pin check. A PR the workflow opens does not trigger CI; close and reopen it, or push to its branch, to run CI. A run that fails on a 404 means the FAA has not published the cycle's CIFP yet; the next day's run retries. The workflow needs the repository setting "Allow GitHub Actions to create and approve pull requests" turned on. The generator test `test_build_matches_committed_data` builds KSFO from the checked-in fixtures, which stay on their own cycle, and compares it with `data/ksfo.json` ignoring only the AIRAC stamp (`cycle`, `effective`, `cifpSha256` and the `/d-tpp/<cycle>/` segment of chart URLs); a cycle that changes KSFO's content fails it, and the PR then needs the fixtures under `generator/tests/fixtures/` re-extracted from the new cycle with the filter each fixture's README records.

A cycle that reissues a SID (OAK6 becoming OAK7) fails the workflow's build on purpose, with `overrides.yaml sids[<old chart name>]: no CIFP records carry …`: the override keys are versioned chart names, so nothing hand-stated rides into a new cycle unchecked. Work it locally on the `airac/<cycle>` branch:

1. Run `fetch-cifp --cycle <cycle>` and `fetch-charts`, rename each override key and its `cifp_id` (and `spoken`), and leave a quote from a training module as it was.
2. Read each reissued chart's takeoff runways, top altitude, crossing restrictions and expect-filed-altitude note against every fact the entry states by hand. Then diff each SID's emitted facts against the previous cycle's `data/<icao>.json` by family.
3. Where the CIFP coding thins out (no records at all, or only enroute transitions), the build passes, but the entry comes out with no runways or fewer restrictions. State `kind`, `runways` or `restrictions` from the chart, as QUAKE, SALAD and SKYLINE at KOAK needed.
4. No fixture or unit test needs an edit for the version bump itself (the SID version stamp, `docs/ARCHITECTURE.md` "Fixture lifecycle"). A settled answer that still moves is a real data change, which goes to the owner as a ruling.

## 7. Worksheets and validation

1. `worksheets.yaml`: one row per trainer worksheet with the Google Doc id, `kind` (`phraseology` or
   `amendment`), the runway config the sheet declares, and which reading it drills.
2. `uv run craft-gen import-worksheets --airport <ICAO>` writes `fixtures/<icao>/worksheets/*.json` with
   `status: pending`, `mode` from the sheet kind, the equipment suffix the sheet filed (`null` when it
   filed none) and no `expected`. Expect stale SID versions (valid distractors), typos, and
   truncated rows in the source; record them in the plan rather than editing the fixtures. A re-import
   never overwrites a fixture you have settled: one whose scenario is unchanged is counted `kept
   (settled)`, and one whose scenario would change is left on disk and named in a non-zero exit, so
   re-validate it with the user or pass `--overwrite-settled` to downgrade it to pending. The flag
   downgrades only the fixtures whose scenario changed. A plan the user rules replaced goes under
   `corrections:` in `worksheets.yaml`, for example one written before an AIRAC change. Each correction
   names the `worksheet`, the `callsign`, the replacement `route` and `altitude`, and a `reason`. The
   importer builds the fixture from it and records the printed plan in the note. A correction whose plan
   the sheet no longer files fails the import.
3. Validation loop: `pnpm -C web propose <fixture-id>` prints the engine's clearance with citations. Go
   one fixture at a time with the trainer or trainee who owns the airport. A correction is a YAML edit
   plus a rebuild, never an engine edit; if it cannot be expressed as data, add the rule concept to the
   plan. When confidence is high, switch to the batch table for the rest. Each confirmed fixture gains
   `expected` and flips to `settled`.

## Lessons from KOAK, the second airport

KOAK was the first airport added through this runbook, and it is the proof that a new airport is a YAML
directory rather than a code change. The rule concepts below were new when it landed; each is now general
and every airport inherits it.

- **Aircraft groups.** An SOP row often addresses a named set of classes and types ("jets and the DH8D")
  rather than a class. `aircraftGroups` names the set once and the rows address it by name, so a
  type-specific rule needs no new rule kind. A type a group names also counts as defined by the local SOP for ZOA CPS-004 §3.1: it reads as the class CPS-004 proposes for it in the SOP tables and the TEC and tool rows alike, under both handlings (see "Special aircraft" in ARCHITECTURE.md). Group a CPS-004 type (SF50, C510, E50P, E55P, DH8D) only when the new SOP really addresses it.
- **Numbered heading departures.** `nonDpHeading` takes a literal heading as well as `runway heading`; the
  turn direction is derived from the shorter turn off the departure runway's magnetic bearing, which is why
  the CIFP runway bearings are emitted.
- **`climb_via_eligible` is an override, not a transcription.** A hybrid SID can be climb-via eligible
  where the chart publishes a top altitude, so the computed value is right more often than the SOP's prose.
- **Continuation charts.** A procedure's text can span a `CONT.1` sheet; merge the sheets before parsing or
  the transitions on the second page go missing.
- **Approach category** comes from the FAA Aircraft Characteristics Database, cached in `shared/`, never
  hand-assigned.
- **Noise rows may be always-active** rather than windowed, and a notice row can turn a SID off entirely
  and substitute a heading.
- **NCT membership is computed**, not declared: a destination is inside NCT when its coordinates fall
  inside the SimAware polygon *and* the row carries no `outside_nct: <reason>`. The reason field exists for
  a field another facility owns to the ground, which the polygon cannot express.
- **TEC altitude semantics**: the first number of a route-tool cell is the initial altitude and the second
  is the final; a single number is final-only. A cruise altitude is the final altitude exactly, with parity
  not consulted, and a TEC initial altitude overrides the SOP's interim table.
- **LOA documents** are reachable from the facility's procedures page dropdown; record the file id, not a
  signed URL.

## Lessons from KSFO worth carrying over

- The CBT was outdated (it described a retired SID). Date every secondary source and let the SOP win.
- The SOP's interim-altitude table applies only when the chart publishes no top altitude; a published top
  altitude means "climb via SID" (FAA Climb Via FAQ, P/CG TOP ALTITUDE, 7110.65 4-5-7). Do not encode the
  table as unconditional.
- `climbViaEligible` is computed, not transcribed: crossing restrictions **or** a published top altitude,
  and never for radar-vector or vector-hybrid SIDs. A SID with a published top and no restrictions
  (SNTNA2) is still climb-via.
- Only TEC routes and tool rows that state an altitude are obligatory. AAR/ADR routes are advisory, and a tool row with no altitude is a recommendation.
- Operational notices arrive as chat messages, not documents. Record them as `notices` rows with the date
  and who relayed them.
- Some SOP rows are unreachable as written (KSFO: the late-night southbound NIITE row names a transition
  the SID does not have). Keep the row, cite it, and put the question in the plan for the trainers.
- Radar-vector fixes filed after a SID (RBL, SAC, OAK, SGD, EUGEN) have no CIFP transition to derive a
  direction from; they are hand-assigned to gates and the list grows during validation.
