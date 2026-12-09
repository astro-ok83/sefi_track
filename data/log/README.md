# S/V Sefi — permanent position log

Every point the inReach has sent to Garmin MapShare, one CSV file per month (UTC).
Nothing here is ever trimmed. The GitHub Action adds new points every ~5 minutes;
history from 1 Oct 2026 (this voyage) was imported from MapShare on 9 Dec 2026.

| Column | Meaning |
|---|---|
| `timestamp_utc` | Time of the fix (UTC, ISO 8601) |
| `lat`, `lon` | Position in decimal degrees (WGS84; west and south are negative) |
| `speed_kts` | Speed over ground in knots (empty if Garmin sent none) |
| `course_deg`, `course` | Course over ground in degrees and as a compass point |
| `valid_fix` | `false` if the device reported no valid GPS fix |
| `emergency` | `true` while the inReach was in SOS mode |
| `event` | Garmin's event type, e.g. "Tracking message received." |
| `text` | Message text sent from the device, if any |

Open a file in Excel or Google Sheets, or view it as a table on GitHub.
To re-import from a given date: `python scripts/fetch_garmin.py --backfill 2026-10-01`
(points already in the log are skipped).
