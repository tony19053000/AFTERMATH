"""Passive monitoring of external applications.

AFTERMATH's own traces (`core.trace`) describe *replayable* runs: they carry a
seed, an injection record and an oracle outcome, because they are produced by
the injector under controlled conditions. A monitored application gives us none
of those — there is no seed, nothing was injected, and no oracle decided the
result. Forcing live telemetry into that schema would mean inventing those
fields, which `CLAUDE.md` §3 forbids.

So this package stores what a monitoring product can honestly observe, using the
same storage pattern as the rest of AFTERMATH (indexed rows in SQLite, immutable
JSONL artifact once the run is complete) and the same step vocabulary where it
maps. Converting a completed monitored trace into a replayable `Trace` is a
later phase's job, and the mapping is deliberately left explicit rather than
assumed here.
"""
