# Standardize channel recovery on V2 staged snapshots

Channel recovery and activation drop support for V1 inline catalog and database dictionaries and execute only V2 SQLite-staged snapshots. Supporting both formats forced `ChannelReplica` and `replica_activation` to maintain duplicate copy, verification, staging, and recovery loops alongside large in-memory decoding guards.

## Considered Options

- Keep parallel V1 inline and V2 staged copy/activation paths indefinitely.
- Standardize on V2 staged snapshots, while allowing schema-4-to-5 MongoDB startup upgrades and rejecting any stale V1 inline recovery records with an explicit owner prompt to re-inspect or re-import a V2 snapshot.

## Consequences

- `ReplicaJournal` stores metadata-only presence and phase fields so admission checks do not parse full recovery chunks.
- Pre-2.3 inline recovery kits must use tagged `v2.2.0` as documented in [backup and recovery](../backup-recovery.md) or re-inspect a fresh V2 snapshot.

## Update: backups from 2.0 to 2.2 open directly

The current version reads recovery files of 2.0, 2.1 and 2.2 with their original key and converts them to the staged V2 format first ([steps](../backup-recovery.md#upgrade-or-restore-an-older-drive)). The tagged `v2.2.0` is no longer needed for them. One staged recovery path remains.
