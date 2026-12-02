# Register reconciliation (experimental)

The audit is off by default. It reads an existing archive and compares
registers with an explicitly configured tariff calendar.

## Interface

- `discover_assemblies(observations)` classifies sanitized observations of
  assembly IDs and normalized column names for one meter. Only a nonempty
  response containing all register columns verifies a register assembly.
- `request_registers(fetch, catalog, assembly_id, first, last)` delegates
  a bounded historical request to a caller-owned authenticated client.
  The caller must bind the catalog and client to the same meter.
- `audit_archive(db_path, meter, tariff_at, timezone_name, extra_payloads)`
  opens an existing archive read-only and compares consecutive cumulative
  snapshots with a complete quarter-hour profile. The tariff callback receives
  the UTC interval start and must return NT or VT.
- `audit_periods` returns period-level statuses and differences.
- `audit_archive(..., required_period=(start, end))` requires exact cumulative
  snapshots at both timezone-aware boundaries.

An observation has the fields `assembly_id`, `columns`, and `has_data`.
Column names must be normalized (remove meter suffixes locally).
The catalog is not a server-side enumeration: unobserved assemblies remain
unknown. Do not guess assembly IDs or automatically probe arbitrary ranges.

The caller supplies the tariff calendar and timezone. The default comparison
tolerance is configurable and is not a billing standard. Missing coverage,
counter resets, inconsistent registers and insufficient snapshots must not
be interpreted as zero consumption or successful reconciliation.

## Interactive local discovery

With Playwright and its Chromium browser installed, run from the repository root:

```sh
python -m scripts.discover_register_catalog
```

Enter the selected meter identifier at the hidden local prompt. Log in
manually in the opened browser, select the meter, then confirm in the terminal.
During the second prompt, open the relevant daily and monthly register views,
request their data through the normal UI, and wait for their responses before
confirming again.

The tool returns only observed assembly IDs and boolean schema/data flags.
By default the tool writes no files. The optional `--export-registers` flag
creates a private local file of validated snapshots outside the repository. A missing assembly or an empty catalog does not prove
that the server does not offer registers. Keep the output local.

## Local reconciliation and optional Home Assistant notification

Run `python -m scripts.audit_registers --config CONFIG` from the repository root.
Keep the JSON file private. Supply `db`, `meter`, `timezone` and `calendar`.
Each calendar entry has an offset-aware `effective_from` and an `nt` list
of quarter-hour windows (pairs of local clock times). Relative `db` and
optional `register_files` paths resolve next to the configuration file.
Use `required_period` with offset-aware `start` and `end` for one-off checks.
Use `--details` only locally.

To opt in to regular checks, set the add-on option `register_audit_config`
to the private JSON path as seen from the add-on. The audit runs after
the first poll and then at most once per 24 hours per running process.
It always checks the previous complete month in the configured time zone,
overriding the CLI's `required_period`. It reuses the archive and optional
local register exports. The audit makes no extra requests to PND.

The add-on sends only an audit status to `cez_pnd/register_audit/state`.
Install the optional [Home Assistant package](examples/register-audit-ha.yaml)
to display the status and maintain one persistent notification. This example
assumes one writer on the MQTT topic. Confirm the sensor entity ID if Home
Assistant already uses that name. Non-retained updates repeat after each poll
so Home Assistant can recover the status after restarting.

- `OK`: all comparisons passed. Clears the notification.
- `INSUFFICIENT_REGISTERS`: one or both boundary readings are missing.
- `INSUFFICIENT_PROFILE`: one or more periods lack a complete measured profile.
- `ATTENTION`: a difference, counter reset or register inconsistency was detected.
- `ERROR`: the audit could not run. Check the local configuration and inputs.

The CLI exits with 0 for `OK`, 2 for other audit results, and 1 for an error.

## Privacy and validation

Keep real identifiers, consumption, tariff calendars, authentication material,
raw HTTP captures, local filesystem paths and generated reports outside the
repository. Do not upload complete browser captures. Use synthetic fixtures
only in tests. No telemetry or automatic notification is enabled.

Before enabling scheduled reconciliation, validate the actual assembly catalog and date
semantics in an authorized local session. Verify both daily and monthly
registers and meter selection. Register reconciliation is not equivalent to
verification of final billing data. No automatic tariff correction is allowed.

Run targeted offline tests with:

```sh
pytest --no-cov tests/test_register_audit.py tests/test_register_discovery.py tests/test_audit_registers_cli.py
```
