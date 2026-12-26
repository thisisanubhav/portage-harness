# Portage dashboard walkthrough

[Watch the 90-second captioned recording](portage.mp4)

The dashboard shows one scripted trial per task and mode. The closing
comparison uses the separate [five-trial sweep](../benchmarks/results/20261226T144036Z_scripted.json).

## Reproduce the dashboard

After the [quick start](../README.md#quick-start), start the local services
and run one sweep in a second terminal. Both processes must use the same
SQLite location. Leave storage enabled.

```bash
./scripts/dev.sh
```

```bash
uv run python -m benchmarks.runner --provider scripted --trials 1
```

Open [the dashboard](http://127.0.0.1:5173). Select the following rows.
The header counts agent completion claims. Each harness row has a separate
verification result.

| Time | Execution | Evidence |
| --- | --- | --- |
| 0–18 s | t05 baseline then harness | The only action is done. The harness detects the empty draft. |
| 18–45 s | t07 baseline then harness | The first GET returns 503. The harness retries after 100 ms and checks the saved text. |
| 45–54 s | t02 harness | The URL and heading identify Marcus Hale. |
| 54–63 s | t03 harness | One row contains the requested date, time, title and attendee. |
| 63–72 s | t04 harness | The first click dismisses the notice. |
| 72–81 s | t06 harness | The save button resolves by role and name despite the changed ID. |
| 81–90 s | t07 harness | The retry log explains the difference in saved drafts across the paired trials. |

To reproduce the comparison alone, keep mocks running and use the command below.
It writes JSON without adding rows to the demo database.

```bash
uv run python -m benchmarks.runner --provider scripted --trials 5 --tasks t07_ticket_outage --no-store
```
