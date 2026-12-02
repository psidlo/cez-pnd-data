# Register reconciliation (experimental)

The module is opt-in and does not change the normal polling loop, database
schema, MQTT state or Home Assistant configuration.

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
- `audit_periods` returns period-level statuses and differences; a caller
  can use these to implement notifications without exposing raw meter data.

An observation has the fields `assembly_id`, `columns`, and `has_data`.
Column names must be normalized (remove meter suffixes locally).
The catalog is not a server-side enumeration: unobserved assemblies remain
unknown. Do not guess assembly IDs or automatically probe arbitrary ranges.

The caller supplies the tariff calendar and timezone. The default comparison
tolerance is configurable and is not a billing standard. Missing coverage,
counter resets, inconsistent registers and insufficient snapshots must not
be interpreted as zero consumption or successful reconciliation.

## Privacy and validation

Keep real identifiers, consumption, tariff calendars, authentication material,
raw HTTP captures, local filesystem paths and generated reports outside the
repository. Do not upload complete browser captures. Use synthetic fixtures
only in tests. No telemetry or automatic notification is enabled.

Before runtime integration, validate the actual assembly catalog and date
semantics in an authorized local session. Verify both daily and monthly
registers and meter selection. Register reconciliation is not equivalent to
verification of final billing data. No automatic tariff correction is allowed.

Run targeted offline tests with:

```sh
pytest --no-cov tests/test_register_audit.py
```
