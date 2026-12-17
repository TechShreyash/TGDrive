# Standardize channel recovery on V2 staged snapshots

Channel recovery and activation drop support for V1 inline catalog and database dictionaries and execute only V2 SQLite-staged snapshots. Supporting both formats forced `ChannelReplica` and `replica_activation` to maintain duplicate copy, verification, staging, and recovery loops alongside large in-memory decoding guards.

## Considered Options

- Keep parallel V1 inline and V2 staged copy/activation paths indefinitely.
- Standardize on V2 staged snapshots, while allowing schema-4-to-5 MongoDB startup upgrades and rejecting any stale V1 inline recovery records with an explicit owner prompt to re-inspect or re-import a V2 snapshot.

## Consequences

- `ReplicaJournal` stores metadata-only presence and phase fields so admission checks do not parse full recovery chunks.
- Pre-2.3 inline recovery kits must use tagged `v2.2.0` as documented in [backup and recovery](../backup-recovery.md) or re-inspect a fresh V2 snapshot.
