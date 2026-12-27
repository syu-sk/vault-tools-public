---
type: reference
covers: Y1S1 (AY2026/2027 Semester 1)
tags: [schedule, academic-calendar]
---

# Academic Calendar — Y1S1 (AY2026/2027)

Source: NUS academic calendar for Semester 1, first year. Used to figure out
"what teaching week is it today" for the Weekly Timetable and daily briefs.

## Week lookup table

| Week | Period | Start Date | End Date |
| --- | --- | --- | --- |
| 0 | Orientation | 2026-08-03 | 2026-08-08 |
| 1 | Instructional | 2026-08-10 | 2026-08-14 |
| 2 | Instructional | 2026-08-17 | 2026-08-21 |
| 3 | Instructional | 2026-08-24 | 2026-08-28 |
| 4 | Instructional | 2026-08-31 | 2026-09-04 |
| 5 | Instructional | 2026-09-07 | 2026-09-11 |
| 6 | Instructional | 2026-09-14 | 2026-09-18 |
| — | Recess | 2026-09-19 | 2026-09-27 |
| 7 | Instructional | 2026-09-28 | 2026-10-03 |
| 8 | Instructional | 2026-10-05 | 2026-10-09 |
| 9 | Instructional | 2026-10-12 | 2026-10-16 |
| 10 | Instructional | 2026-10-19 | 2026-10-23 |
| 11 | Instructional | 2026-10-26 | 2026-10-30 |
| 12 | Instructional | 2026-11-02 | 2026-11-06 |
| 13 | Instructional | 2026-11-09 | 2026-11-13 |
| — | Reading | 2026-11-14 | 2026-11-20 |
| — | Examination | 2026-11-21 | 2026-12-05 |
| — | Vacation | 2026-12-06 | 2027-01-10 |

## How to find "today's week" (for Claude)

1. Take today's date.
2. Find the row where Start Date <= today <= End Date.
3. If Period = "Instructional", that row's Week number is the current teaching
   week — cross-reference it against the "Weeks Active" column in
   [[Weekly Timetable]] (odd/even rules for alternating modules).
4. If Period is Orientation / Recess / Reading / Examination / Vacation,
   there is no regular teaching week that day — the normal lecture/tutorial
   timetable does not apply.

## Odd/even week reference (for alternating modules)

- Odd weeks: 1, 3, 5, 7, 9, 11, 13
- Even weeks: 2, 4, 6, 8, 10, 12

Confirmed anchor point: as of 2026-09-01 (a Tuesday), today falls in Week 4
(even) — this matches Week 4 = IT1001 Online / no GENE1001 tutorial in
[[Weekly Timetable]]. Recompute from the table above for any other date —
don't hardcode "current week" as a fixed fact, since it changes weekly.

## Public holidays and no-class days

| Date | Name |
| --- | --- |
| 2026-11-09 | Deepavali (observed) |
