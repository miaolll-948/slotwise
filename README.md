# Slotwise — Correctness First for Cross-Time-Zone Scheduling

**Discipline: Precision** — Code Olympics Winter Championship 2026.

Slotwise is a deterministic, fail-explicit meeting-slot solver that finds the earliest valid overlap across one-time and recurring availability in multiple time zones, with explicit handling of DST transitions, calendar boundaries, malformed input, and explainable near-misses.

It is a verifiable temporal constraint solver, not a permissive
scheduling tool. Give it a search window, a duration, and each
participant's busy intervals (one-time and weekly, in their own time
zone); it returns the earliest common free slots, rendered in every
participant's local time. When no slot exists, it explains why: the
longest common free stretch, the longest stretch usable after
granularity alignment, how many minutes are missing, and who blocks
the window most.

Three commitments define the design:

- **Explicit semantic boundaries.** Nonexistent local times
  (spring-forward gaps), repeated local times (fall-back folds),
  half-hour DST shifts, leap years, and calendar edges each have a
  documented policy below — not an implicit default.
- **Fail-explicit input handling.** Ambiguous, malformed, or
  unsupported input within the documented input contract is refused
  with a structured error naming the field. Slotwise does not guess,
  silently normalize, silently truncate, or silently drop a busy
  block.
- **Repeatable test evidence.** Key behaviours are covered by the
  test suite in `tests/`, including a brute-force oracle cross-check
  and hostile-input cases, so judges can re-run the evidence with one
  command and attack it with inputs beyond the examples.

Slotwise has no working-hours or preference model by design: it is a
pure busy-interval solver. Encode nights and weekends as `weekly` busy
time. That is why a slot can be 22:15 for the participant in Shanghai;
the interval arithmetic follows the policies below; the social judgement is yours.

**Demo:** open [`demo.html`](demo.html) for three sections of worked
examples with CLI-generated output: a three-zone team (New York, UTC,
Tokyo; the input is shown on the page and differs from
`examples/team.json`), DST gap/fold policies plus a weekly rule
landing at 22:00Z before spring-forward and 21:00Z after it, hostile
input refusals, and a no-slot `near_miss` explanation.

## Run it

Run from the repository root. Requires Python 3.9+ (standard library
only for code). Time zone rules are not bundled with the standard
library: `zoneinfo` reads the system IANA tz database, or the
`tzdata` package where no system database is available — on Windows,
install it (`pip install tzdata`); Linux and macOS normally ship a
system database. Results therefore depend on the installed tzdb
version: the same input is byte-identical on the same tzdb, and a
tzdb update that changes a zone's rules can change the answer.
On Windows, replace `python3` with `py` if that is how Python is
installed.

```sh
python3 -m slotwise find examples/team.json
python3 -m slotwise find examples/dst-week.json
python3 -m slotwise find examples/no-slot.json
python3 -m slotwise demo
cat examples/team.json | python3 -m slotwise find -
```

Expected first slot for `examples/team.json`:

```json
{"start": "2026-12-21T14:15:00Z", "end": "2026-12-21T15:15:00Z"}
```

(09:15 in New York, 22:15 in Shanghai, 15:15 in Berlin; the full
output renders every slot in every participant's local time.)

Exit codes: `0` solved (including "no slot exists", which is an
answer), `2` request refused with a structured JSON error on stderr
(`{"error": {"code": ..., "message": ..., "path": ...}}`; `path` is
`null` when no field can be named, e.g. a JSON syntax error, which
instead carries line and column in the message), `64` usage error,
`1` the result could not be written (e.g. a full disk behind
stdout). Stdout only ever carries result JSON.

## Test it (one command)

```sh
python3 -m unittest discover -s tests
```

Expected: `Ran 87 tests` and `OK`. The suite includes a brute-force
oracle cross-check, hostile-input fuzzing, DST gap/fold policies,
calendar-edge cases (years 1 and 9999), expansion-limit checks, and
regressions from independent hostile review.

## Input format

```json
{
  "window": {"start": "2026-12-21T00:00:00Z", "end": "2026-12-23T00:00:00Z"},
  "duration_minutes": 60,
  "granularity_minutes": 15,
  "buffer_minutes": 10,
  "max_results": 5,
  "gap_policy": "reject",
  "ambiguity_policy": "reject",
  "participants": [
    {"name": "Ana", "tz": "America/New_York",
     "busy": [{"start": "2026-12-21T09:00", "end": "2026-12-21T12:00"}],
     "weekly": [{"weekday": "MO", "start": "13:00", "end": "14:00"}]},
    {"name": "Bo", "tz": "Asia/Shanghai", "busy": [], "weekly": []}
  ]
}
```

| Field | Required | Default | Range / rule |
|---|---|---|---|
| `window.start`, `window.end` | yes | — | instants with explicit offset or `Z`; end after start; window at most 366 days |
| `duration_minutes` | yes | — | integer 1–10080 |
| `granularity_minutes` | no | 15 | integer 1–1440; candidate starts align to this grid since the Unix epoch (UTC) |
| `buffer_minutes` | no | 0 | integer 0–1440; expands every busy interval on both sides |
| `max_results` | no | 10 | integer 1–100; returned slots do not overlap each other |
| `gap_policy` | no | `reject` | `reject`, `shift_forward`, `shift_backward` |
| `ambiguity_policy` | no | `reject` | `reject`, `earlier`, `later` |
| `participants` | yes | — | 1–50 people |
| `participants[].name` | yes | — | string, 1–64 chars, visible, no control/format characters, no leading/trailing whitespace, unique after NFC normalisation |
| `participants[].tz` | yes | — | IANA zone name such as `Europe/Berlin` (not a bare offset like `+08:00`; `Etc/GMT+8` is an IANA name and is accepted) |
| `participants[].busy` | no | `[]` | at most 5000 intervals |
| `participants[].weekly` | no | `[]` | at most 50 rules; `weekday` is `MO`..`SU`, times are `HH:MM` |

- Busy `start` / `end`: either an instant with offset/`Z`, or a local
  wall time (`2026-12-21T09:00`) read in the participant's `tz`.
  Seconds and microseconds are optional on instants and local times
  (`...T09:00:30.5`); durations and granularity stay whole minutes.
  Offsets must lie in the real-world range `-12:00`..`+14:00`, and
  `-00:00` (RFC 3339 "unknown offset") is refused.
- `weekly`: recurring local wall-clock busy time, expanded per local
  calendar date. A weekly 09:00 in New York stays 09:00 local across
  a DST change; its UTC instant shifts. It does not keep a fixed UTC
  time. Overnight weekly spans are not supported (`end` must be
  after `start` on the same local day, and clock times run
  `00:00`–`23:59`, so `24:00` is refused). Identical weekly rules
  for one participant are expanded once.

## Output format

```json
{
  "slots": [
    {
      "start": "2026-12-21T14:15:00Z",
      "end": "2026-12-21T15:15:00Z",
      "local": {
        "Ana": {"tz": "America/New_York",
                "start": "2026-12-21T09:15:00-05:00",
                "end": "2026-12-21T10:15:00-05:00"}
      }
    }
  ]
}
```

When `slots` is empty, a `near_miss` object is added with `reason`
(`no_common_free_time`, `insufficient_common_free_time`, or
`granularity_alignment`), `longest_common_free_minutes`,
`longest_aligned_free_minutes`, `missing_minutes` (measured against
the aligned stretch a slot could actually use), `window_minutes`, and
`blocking`: everyone whose busy time, or whose buffer reach, touches
the window, worst first (ties alphabetical), with
`busy_minutes_in_window` counting actual busy minutes inside the
window only — buffer excluded, so a buffer-only blocker reports 0.
Minute figures can be fractional when busy bounds carry seconds.
At the calendar edges a slot's local rendering can fall outside
years 1–9999; it is then reported as the UTC instant plus
`(local time outside calendar range)` rather than an invented date.

## Declared policies

| Case | Policy |
|---|---|
| Local time in a DST gap (never happened) | `gap_policy`: `reject` (default), `shift_forward` / `shift_backward` by the exact gap length |
| Weekly occurrence collapsed by a gap shift (e.g. 02:30–03:30 shifted forward to 03:30–03:30) | Refused as `invalid_interval` when it falls inside the window; never silently dropped |
| Local time in a DST fold (happened twice) | `ambiguity_policy`: `reject` (default), `earlier`, `later` |
| Leap second `23:59:60` | Rejected explicitly; leap seconds are not treated as ordinary `datetime` values and are never rolled into the next minute |
| `2026-02-29`, month 13, `24:00`, offset `+24:00` | Rejected |
| Naive window bounds, unknown fields, duplicate JSON keys, `NaN`/`Infinity`, booleans as numbers, numeric strings, trailing whitespace/newlines in time strings | Rejected; no implicit conversion |
| Busy interval with `end <= start` | Rejected; never auto-swapped. A pair reversed under every fold reading is rejected even wholly outside the window, in every instant/local format combination |
| Busy or weekly occurrence wholly outside the window | Clipped/skipped, not an error — including a DST-gap occurrence outside the window, and an interval collapsed by a gap shift whose collapsed span (buffer included) misses the window |
| No common slot | Not an error: empty `slots` plus a `near_miss` explanation |
| Oversized input | Refused: >1 MiB body, >50 participants, >5000 busy or >50 weekly rules per person, window >366 days, >100000 busy entries plus weekly occurrences counted before clipping (obvious expansion bombs are rejected from a lower-bound count before any occurrence is resolved; near-limit requests are counted exactly during the bounded expansion) |
| Error messages | Bounded and escaped: caller-supplied field names are never echoed unbounded, and errors stay encodable on an ASCII stderr |

Not handled, by declaration: monthly/yearly recurrence, overnight
weekly spans, sub-minute durations, and natural-language dates.
Historical dates before 1970 are accepted by the parser; zone rules
for them come from the installed IANA tz database as-is, so they
inherit that database's version and coverage.

## Design decisions

- **Half-open intervals** `[start, end)` everywhere, so back-to-back
  meetings neither overlap nor leave phantom gaps.
- **UTC inside, local at the edges.** All algebra happens on UTC
  instants; local wall times are resolved exactly once, at parse time,
  under the declared gap/fold policies.
- **Strictness as a feature.** Unknown keys, duplicate keys, and type
  confusion are errors with a field path (`participants[1].busy[0].end`),
  because a silently ignored typo produces a confidently wrong meeting.
- **An oracle in the test suite.** A brute-force minute-grid solver
  cross-checks the interval algebra on 300 seeded random UTC cases
  with one-off busy intervals; the fast path must agree with the dumb
  path, exactly. Weekly, DST and near-miss paths are pinned by
  targeted tests instead.
- **Standard library only** for code, so a clean checkout runs
  anywhere Python and an IANA tz database are available (see the
  tzdb note above). Deterministic output for a fixed tzdb version:
  same input, byte-identical JSON; a tzdb update can legitimately
  change results for zones whose rules changed.

## AI tools

Built with an AI coding assistant (Muse) during the 72-hour window:
the assistant drafted the implementation and tests, and separate AI
reviewers were used to attack the
design with hostile-input checklists before and during the build.
Review findings were fixed and pinned as regression tests in
`tests/test_regressions.py`.

## License

MIT — see [`LICENSE`](LICENSE).
