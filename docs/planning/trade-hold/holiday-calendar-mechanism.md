# Holiday Calendar Mechanism — Recommendation (Decision 13 / 13b)

**Question:** Decisions 4 and 12-R compute trade-hold windows in business
days (shift rules, holiday-cluster extension, settlement tail). Decision 13
rules the calendar is locale-aware, not US-hardcoded: weekend definition,
holiday set, and cluster detection follow the account's locale. Decision
13b adds: the same calendar governs decision-12 learning analysis (shift
classification, cadence inference, what counts as an informative
observation); the calendar is a user setting (setup + config page) with
holiday tracking ON and United States as the starting defaults. Louis's
constraints: no AI tokens on upkeep if a data source or library avoids it;
a scheduled refresh pulling from a reputable machine-readable source is
the expected shape; the app is self-hosted and may be offline.

**Method:** every candidate below was checked live on Dec 19, 2026
(source files read, APIs called), not from memory. Trap dates used as
tests: CN 2026-10-10 (a Saturday that is a working day), CN 2026-02-15→23
(Spring Festival block), AE weekend changeover (Fri/Sat → Sat/Sun, Jan
2022), AE lunar dates (confirmed vs estimated), JP 2026-05-06 (substitute
holiday inside Golden Week), RU 2026-01-08 (statutory New Year holiday).

---

## Recommendation

**A data-table architecture — "tzdata for business days." PostgreSQL
tables are the ONLY runtime source of calendar truth for both stacks;
a Python generator materializes them from the `holidays` library
(python-holidays) plus a China workday overlay from the `holiday-cn`
dataset; a snapshot of the tables ships bundled with the app; a weekly
scheduled job refreshes them from machine-readable sources when the
host has network. No AI anywhere in the loop.**

Why this shape:

1. **Parity is structural, not aspirational.** The repo doctrine requires
   identical financial math in Python and Rust. If each stack linked its
   own holiday library, parity would be a permanent test burden across
   two implementations with different release cadences. With tables,
   both stacks implement one small function (`is_business_day`) over
   identical rows; parity reduces to golden-fixture tests over shared
   vectors (see §6).
2. **The generator never runs in the hot path.** Window evaluation stays
   a stateless pure function of (now, schedule, N, calendar rows) —
   consistent with the round-1 doctrine. Library quirks, network, and
   scraping all live in the refresh job, where failure is survivable.
3. **Offline is the default state, not a degraded one.** The bundled
   baseline covers year−1 through year+2 for every supported locale at
   install time. An air-gapped host loses nothing until its coverage
   horizon runs out, and the stale rules (§5) fail in the cheap
   direction when it does.

### Sources (verified)

**Primary generator: python-holidays** (PyPI package `holidays`,
github.com/vacanza/holidays, **MIT** — license confirmed in source
headers). 250 country codes, ISO 3166-2 subdivisions, holiday categories
(PUBLIC default; BANK, GOVERNMENT, SCHOOL, OPTIONAL, HALF_DAY, WORKDAY
where a country offers them). Releases ship from `main` on the **1st and
3rd Tuesday of each month** — a real, boring, dependable cadence.

**China workday overlay: holiday-cn** (github.com/NateScarlet/holiday-cn,
**MIT**). Per-year JSON files (`2026.json`, …) scraped automatically
**daily** from State Council announcements — a scraper, not an AI
pipeline. Each entry is `{name, date, isOffDay}`; entries with
`isOffDay: false` ARE the make-up workdays. The 2026 file was verified
entry-by-entry against the official notice (国办发明电〔2025〕7号): all
six 2026 make-up workdays present (Jan 4, Feb 14, Feb 28, May 9, Sep 20,
Oct 10) and the full Spring Festival block (Feb 15–23) present as off
days. Files exist for 2007–2027. This is the CN test case, passed
exactly.

### Data model

```
business_calendars(
  id, country_code,            -- ISO 3166-1 alpha-2
  subdivision,                 -- ISO 3166-2 or NULL
  weekend_days,                -- weekday set, e.g. {5,6} Sat/Sun; {4,5} Fri/Sat
  source, source_version,      -- e.g. 'python-holidays 0.93 + holiday-cn'
  coverage_start, coverage_end,
  updated_at)

calendar_days(                 -- sparse: exceptions only
  calendar_id, date,
  kind,                        -- 'holiday' | 'workday'
  name, category,              -- PUBLIC / BANK / ...
  estimated,                   -- true for unconfirmed lunar dates
  source,
  PRIMARY KEY (calendar_id, date))

account_calendar_settings(
  account_id, calendar_id,
  track_holidays,              -- decision 13b toggle
  categories)                  -- which source sets are active (PUBLIC, BANK...)

calendar_overrides(            -- the local override layer, §4
  account_id, date,
  action,                      -- 'add_holiday' | 'remove_holiday' | 'add_workday'
  label,
  recurring_name)              -- nullable; re-applied by name at refresh
```

`is_business_day(date)` — identical pseudocode in both stacks, first
match wins:

1. user override for (account, date) → its action decides
2. `calendar_days` row kind = `workday` → **business** (CN 调休 Saturdays
   beat the weekend rule — this ordering is the whole CN test case)
3. `calendar_days` row kind = `holiday` (in an active category) → not business
4. weekday ∈ calendar's weekend set → not business
5. date > `coverage_end` → **not business** + stale flag (§5)
6. otherwise → business

If `track_holidays` is off, steps 2–3 and 5 are skipped: weekend-only
math, exactly the pre-decision-4 behavior, still locale-correct on
weekends. Half days (e.g., CN's HALF_DAY category) are treated as
business days — payments still move; recorded here as a deliberate
simplification.

The weekend set lives on the calendar row, but note the AE subtlety the
generator must handle: python-holidays models the UAE weekend
*dynamically* ({FRI,SAT} before 2022, {SAT,SUN} from 2022). Because the
generator materializes concrete years, the changeover is baked into the
rows for historical years (which the learning analysis reads) and the
current set governs the row going forward. Any locale whose weekend
definition changes gets the same treatment: materialization is
per-date, so history stays true.

---

## Coverage verdicts — AE / JP / CN / RU (all verified live)

| Locale | python-holidays | Notes |
|---|---|---|
| **AE** | **Pass** | Weekend changeover modeled (Fri/Sat pre-2022 → Sat/Sun). Islamic dates carry CONFIRMED years through 2026 in the source; later dates are computed and the library itself labels them "(estimated)" — our generator copies that into the `estimated` flag. Categories: PUBLIC / GOVERNMENT / OPTIONAL. **No subdivisions** — Sharjah's distinct public-sector week is not modeled by any candidate checked; the federal Sat/Sun banking calendar is what payments move on, and the override layer (§4) is the escape hatch. |
| **JP** | **Pass — strongest of the four** | Substitute holidays (振替休日, Sunday → next workday) and citizen's holidays (国民の休日, the sandwiched-weekday rule) are implemented natively, so Golden Week emerges from the rules rather than a date list. A BANK category adds Dec 31 and Jan 2–3 — genuinely payment-relevant and worth offering as an opt-in set (§4). |
| **CN** | **Pass with the overlay** | Days off are complete: statutory days plus the substituted days off from each year's State Council notice; the source already cites the **2027** notice (published Nov 5, 2026). BUT python-holidays has **no make-up-workday signal at all** (its CN categories are PUBLIC / HALF_DAY; the working Saturdays are simply absent). Absent is not wrong for the days-off side, but a working Saturday would be misread as a weekend day. The holiday-cn overlay supplies exactly the missing rows as kind=`workday`. Residual direction check: even without the overlay, the error over-holds (treats a business day as non-business) — the cheap direction — but with the overlay the answer is simply correct. |
| **RU** | **Pass** | The Jan 1–8 New Year block is complete in the source (Jan 1–5 multiday + Jan 6 + Jan 8 explicit, Jan 7 Julian Christmas) — see Nager below for the contrast. Transferred days off are carried per government decree in the static data. Residual gap, shared with CN's shape: a transferred working Saturday (the *source* date of a substitution, e.g. a Saturday swapped for a later weekday off) is not positively flagged as a workday. These occur 0–2 times a year, and the misread over-holds — the cheap direction under Louis's asymmetry. Documented, not hidden; the override layer covers a user who cares. |

US (the default): full federal PUBLIC set plus per-state subdivisions —
the granularity story in §4 leans on this.

**Refresh horizon.** Materialize year−1 (decision-12 analysis classifies
*past* observations, so last year's calendar is a live input, not
history) through year+2 wherever the sources publish. Two honest limits:
CN's year+2 does not exist until the State Council's November notice
(the 2026 notice landed Nov 4, 2025; the 2027 notice Nov 5, 2026), so
CN coverage_end typically sits at end of year+1 until each November;
AE lunar dates beyond the confirmed range are `estimated` until the
official announcement (usually weeks ahead). Both limits are *data*
facts the tables record, not silent gaps.

---

## The other candidates (checked, not chosen)

**Runner-up: Nager.Date** (github.com/nager/Nager.Date; code MIT).
A real, maintained, machine-readable API (200+ countries, no key for
the hosted community API) — the only other broad source. It fails this
job on its own data, verified live against its v3 API on Dec 19, 2026:

- **AE: absent entirely.** AE is not in its AvailableCountries list and
  the holidays endpoint returns an empty body. Louis's first named
  example locale is simply not there.
- **CN: fails the test case.** Its CN 2026 response contains **6
  entries** — the statutory core days only. No Spring Festival block
  (Feb 16, 18–23 missing), no make-up workdays, no substituted days
  off. Business-day math built on it would call most of Golden Week
  working days: under-holding, the expensive error.
- **RU: incomplete.** Its RU 2026 list has Jan 1–7 and **omits Jan 8**,
  a statutory holiday python-holidays carries.
- **JP: passes** (16 entries, Golden Week cluster and the May 6
  substitute date present) — the only one of the four it gets right.
- Weekend handling is a built-in per-country table ("Saturday–Sunday
  unless known otherwise") — thin next to the primary source.
- **Licensing shape:** the code is MIT, but self-hosting (Docker /
  NuGet) now requires a license key obtained via sponsorship, and the
  hosted API's terms ask commercial users to sponsor. For an AGPL
  product whose whole point is that strangers self-host it, a calendar
  dependency that needs a key or a sponsorship conversation is the
  wrong shape. (v3 is also announced as supported only until Jan 31,
  2027; v4 is current.)

Verdict: acceptable as an emergency cross-check feed for the locales it
covers well; disqualified as the primary source by AE + CN + RU.

**date-holidays** (JS; code ISC, **data CC BY-SA**). 197 countries,
subdivisions, holiday types, substitute days — a good dataset in the
wrong form for us: (a) it models holiday dates only; there is no
make-up-workday concept for CN; (b) the *data* license is Creative
Commons ShareAlike (3.0/4.0), which puts copyleft obligations on the
data layer of a shipped database — an avoidable legal wrinkle when an
MIT alternative exists; (c) it's a JavaScript library, so it could only
ever serve as generator input, never as the shared runtime (the table
design already makes runtime moot). Rejected.

**workalendar** (Python, MIT). Conceptually the best *model* of the
candidates — per-calendar WEEKEND_DAYS and first-class
`extra_working_days`, with China's shifts as the showcase example; our
table schema's `workday` row kind is borrowed from it. But as a data
source it fails the currency test today: its `china.py` on master
carries holiday/workday tables for **2018–2023 only** and raises
`CalendarError` for any later year (the file itself warns "need update
every year"). A generator that cannot answer for 2026 cannot be the
primary. Rejected as a source; credited for the schema.

**Also-rans, one line each:** chinese-days (MIT JSON for CN; its
pipeline uses AI extraction of the official notices — Louis's
no-AI-tokens constraint points to holiday-cn's plain scraper instead);
cnholidays (CN-only, single-year built-in data); holidayapi.com and
similar commercial APIs (key + paywall, wrong shape for self-hosting);
Google Calendar holiday calendars (not a redistributable dataset;
needs Google credentials).

---

## §4 — The config surface (decision 13b)

**What a user can honestly choose, per source reality:**

1. **Country/calendar** — any of the ~250 python-holidays country
   codes, plus a subdivision where the source has one (US states,
   German Länder, Indian states, Spanish communities, …). AE, CN, JP,
   RU have no subdivisions in the source, so the picker shows country
   only — no fake granularity.
2. **Track holidays: on/off** — the 13b toggle. Off = weekend-only
   business days. Default **on**.
3. **Which holidays** — sources do NOT offer per-named-holiday
   selection as data. What they offer is *sets*: the national PUBLIC
   set, a subdivision set, and category sets (BANK, GOVERNMENT,
   OPTIONAL, SCHOOL…). So the honest UI is: **set-level selection from
   the source** (e.g., US federal; US federal + your state; JP public;
   JP public + bank) **plus a local override layer** for the
   day-level control the sources can't express:
   - The config page lists the account's materialized holidays for the
     current and next year, each with a toggle. Toggling one off writes
     a `calendar_overrides` row (`remove_holiday`, that date) — it
     never edits source data.
   - Users can likewise add a one-off holiday (a company shutdown day,
     a local festival the national set misses — the Sharjah case) via
     `add_holiday`, or mark a date a working day via `add_workday`.
   - Overrides are **re-applied after every refresh**, so upstream
     updates never clobber user choices. A removal can also be stored
     against a holiday *name* (`recurring_name`) so next year's
     instance is removed when it materializes; name matching is
     best-effort (names are localized strings and can change between
     library versions), while date-specific overrides always work.
     This is stated plainly so nobody believes the name path is a
     guarantee.

**Defaults (13b):** holiday tracking **ON**, calendar **United States**
(federal PUBLIC set), for new users and new accounts, changeable at
setup and on the config page thereafter. Louis's own accounts stay US
unless he says otherwise — which decision 13 already records.

## §5 — Binding, and what happens when it changes

**Binding.** The *setting* lives in two places, deliberately:

- **User profile** holds the default: home country (+ subdivision),
  tracking on/off. Chosen at setup (defaults US/on), editable on the
  config page. New accounts inherit it.
- **Each account binds exactly one calendar** (decision 13's "the
  account's locale calendar"; 13b's "one calendar per account"). All
  window math (decisions 4, 12-R) and all learning classification
  (decision 12) for that account read that one binding. An account
  held against Dubai banking can be set to AE while the user's other
  account stays US.
- **No per-item calendar.** Decision 4 already gives each item its own
  shift rule; a per-item calendar would fork the learning analysis
  (the same observation would classify differently per item) and break
  the one-calendar rule. The override layer is the escape hatch for
  the odd local day.

**Mid-stream changes.** Changing an account's calendar (or its
tracking toggle, or its active sets) is a config change: it carries
provenance and lands in the decision-9 audit log with old/new calendar
and data version. Effects:

- **Not-yet-engaged occurrences** recompute under the new calendar on
  the next evaluation cycle. Window evaluation is stateless per cycle
  (round-1 doctrine), so this is automatic and needs no migration.
- **Engaged holds:** the amount snapshot stays frozen (round-1 rule —
  the locked amount never changes mid-window). The window's end never
  moves *earlier* than the end computed under the old calendar: a
  calendar change may lengthen an engaged hold, never shorten it.
  (Under Louis's asymmetry, a settings change must not become a way to
  accidentally under-hold a bill already being protected.) The 12-R
  settlement tail then applies as usual.
- **Learning state:** learned profiles and pending proposals are keyed
  to (calendar, data version). A calendar change stale-marks every
  facet and supersedes pending proposals — their compare-and-swap
  snapshots include the calendar id, so they fail closed rather than
  applying under the wrong calendar. The observations themselves are
  immutable snapshots (round-2 data model); classification is a
  read-time function, so history is *reinterpreted* under the new
  calendar, never rewritten. Evidence bars must be re-earned under the
  new calendar before new proposals fire — the same treatment round 2
  already gives a manual config edit, and for the same reason.
- **Data refreshes** (same calendar, newer source version) are gentler:
  engaged holds keep their snapshot and their no-earlier-end rule;
  unengaged windows and classifications pick up corrections on the
  next cycle; learned state is NOT stale-marked (a data correction is
  not a user changing their mind), but proposal snapshots carry the
  data version, so a proposal generated from superseded data fails
  its compare-and-swap and is regenerated if the evidence still
  supports it.

## §6 — Staleness, offline, and parity

**Stale failure mode (the asymmetry applied).** When window math
reaches past a locale's `coverage_end`:

- The uncovered weekday counts as **non-business** (rule 5 in §1):
  windows stretch, holds engage earlier and release later. That is
  over-holding — the cheap error. The reverse default (treat unknown
  as business) is the one failure this design refuses to have.
- A hold is **never refused** because its anchor sits past coverage;
  it computes conservatively and the occurrence is flagged
  `calendar_stale` in the audit log, with a visible notice on the item
  and in the report ("calendar data for AE ends 2027-12-31 — holding
  conservatively"). Louis's criterion applies: the user sees the
  limitation instead of discovering it via a failed bill.
- **Learning:** observations whose classification would depend on
  uncovered dates are **uninformative** — they cast no vote, teach no
  shift, feed no cadence inference. (Round-2 doctrine already refuses
  to learn from data the system cannot classify; stale-calendar
  guesses are exactly that.) Estimated lunar dates are the opposite
  case: they are real data with a flag, they DO count as holidays,
  and the flag shows in the config page's holiday list.

**Offline / air-gapped.** The bundled baseline (year−1 … year+2, all
supported locales) ships in the repo and installers, generated at
release time from the pinned sources. The weekly refresh job treats
the network as optional: pull holiday-cn year files and the project's
calendar-snapshot JSON (attached to ZenithGrid's own GitHub releases,
generated in release automation from the then-current python-holidays
— a reputable machine-readable source with a checksum in the release
manifest), merge transactionally, bump `source_version`. A failed or
absent pull changes nothing; the tables keep serving and the stale
rules govern the horizon. App upgrades also carry a fresh baseline, so
even a host that never runs the refresh stays current on the release
cadence. No step in this design spends an AI token: the upstreams are
a rule-based library, a scraper, and our own release automation.

**Parity.** Neither stack links a holiday library at runtime. Both
implement `is_business_day` over the same rows. The build adds
golden-fixture tests: a shared vector file of (calendar, date →
classification) covering the trap dates — CN 2026-10-10 = business,
CN 2026-02-23 = holiday, CN 2026-02-14 = business, AE 2021-12-31 =
weekend (Fri) vs AE 2026-01-02 = business (Fri), JP 2026-05-06 =
holiday, RU 2026-01-08 = holiday, US 2026-12-25 = holiday — asserted
identical in the Python and Rust suites, plus a generator test that
materialized rows match the pinned library's output on sampled dates
(so a bad refresh is caught before it ships, not after).

---

## Bottom line

- **Build:** PostgreSQL calendar tables as the single runtime truth;
  Python-side generator only.
- **Generator:** python-holidays (MIT, 250 locales, twice-monthly
  releases) + holiday-cn overlay (MIT, daily-scraped State Council
  JSON) for China's make-up workdays.
- **AE/JP/CN/RU:** all four pass on the primary (CN via the overlay);
  the runner-up, Nager.Date, fails three of the four on its own live
  data and needs a license key to self-host.
- **Ship:** bundled baseline in every install (offline-safe), weekly
  refresh when network exists, conservative stale behavior that
  over-holds and says so.
- **Surface:** user default (US, tracking on) → one calendar per
  account → set-level holiday selection + a per-date override layer;
  mid-stream changes never shorten an engaged hold and stale-mark
  learned state, exactly as the rest of the trade-hold design already
  treats config edits.
