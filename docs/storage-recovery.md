# Storage engine upgrades and recovery

These guarantees apply to the Go LSM engine (`engine/`), not the separate PostgreSQL/SQLite control-plane database. The engine is still experimental: retain tested backups and do not use it as the sole copy of critical data.

## Upgrade procedure

1. Stop writers, the gateway, and all engine processes. Do not copy a live directory and assume it is a consistent backup.
2. Back up the **complete engine root**, including all shard directories, WALs, SSTables, and metadata. Keep a separate backup of the control-plane database using that database's backup tools.
3. Start the new engine with the same data directory and shard count as before. A single-store directory remains single-store; a sharded directory remains sharded. There is no automatic conversion or resharding.
4. On first open, the engine validates all existing live SSTable headers and adopts legacy directories into the new metadata format. Legacy sharded roots must contain exactly the expected contiguous `shard-00` through `shard-NN` directories. Missing, extra, or malformed shard directories are errors.
5. Verify known records, deleted records, scans, and engine statistics through the existing client/gateway before resuming normal traffic. Test restoring the stopped backup into a **separate** directory.

Once adopted, do not run an older engine against the upgraded directory. Older engines ignore the manifest and may reopen stale files after an interruption. To roll back, stop the new engine and restore the entire pre-upgrade backup using the matching engine/configuration. Writes made since that backup require a separate migration/export plan.

## Metadata on disk

| File | Scope | Purpose |
| --- | --- | --- |
| `MANIFEST.json` | Each single store / shard | Versioned, SHA-256-checksummed payload listing the exact live SSTable filenames in newest-first order and the next file ID. An empty live set is valid. |
| `SHARDING.json` | Sharded root | Versioned, SHA-256-checksummed shard count and routing algorithm (`fnv1a-collection-v1`). |
| `wal.log` | Each single store / shard | Existing CRC-protected durable mutation frames. Replayed in order on startup. |
| `LOCK` | Root and each shard | Advisory exclusive process lock on POSIX. File presence alone does not mean the lock is held. |

Checksums detect accidental metadata corruption; they are not authentication against an attacker with write access to the data directory. Existing WAL and KSS2 SSTable formats are unchanged. SSTable block checksums remain verified when blocks are read, not as a full startup integrity scan.

## Crash-consistent publication

Flush and compaction follow this ordering while holding the store's write lock:

1. Write new SSTables, sync their contents, rename them into place, and sync the directory.
2. Write and sync a replacement manifest to `MANIFEST.json.tmp`.
3. Atomically rename the manifest and sync the directory. This commits the complete new live set.
4. Truncate and sync the WAL, then reset the in-memory write buffer.
5. For compaction, remove obsolete input files and sync the directory.

A crash before step 3 recovers the previous manifest plus WAL. A crash after step 3 recovers the new live set; replay of a still-present WAL is safe because it contains the same latest mutations included in the new files. Obsolete files left by interrupted cleanup, and unpublished output files, are ignored regardless of filename age. They are removed best-effort on startup after the committed live set has been validated.

If manifest publication or WAL checkpointing reports an error, the engine retains the relevant files and rejects subsequent writes, deletes, batches, and compactions until close/reopen. Reads can still use the current in-memory view. Close reports the recovery error but releases resources. Do not treat an errored write as a confirmed rollback: its WAL mutation may already be durable. After recovery, inspect the record before deciding whether to retry.

These guarantees require a filesystem that honors atomic rename and file/directory `fsync`. They do not imply cross-shard batch atomicity, multi-node replication, or point-in-time recovery. The Windows lock implementation does not provide exclusive cross-process access.

## Responding to errors

- **Shard layout mismatch:** restore the original configured count and store mode. Never edit the stored count to force startup; doing so changes key routing. Export/reimport into a separate engine is required for a layout change.
- **Missing shard directory:** stop and investigate disk mounts, deployment volume configuration, and backups. Do not create empty replacements for missing data.
- **Metadata checksum/version error, invalid run name, or missing live SSTable:** preserve the complete directory for diagnosis and restore a known-good complete backup to another location. The engine deliberately refuses to guess the live set.
- **Publication/checkpoint I/O error:** fix the underlying storage/permission/capacity problem, close the store or stop the process, then reopen. Recovery selects whichever manifest was committed. If reopening fails validation, use the previous recovery procedure rather than modifying metadata.
- **Directory already locked:** stop the other process or verify that no process is using the data. Do not remove `LOCK` while a process holds it; unlinking it can allow a second process to acquire a different lock inode.

**Never delete `MANIFEST.json` or `SHARDING.json` to bypass an error.** Absence is reserved for legacy adoption. Deleting a manifest can cause obsolete files to be misinterpreted as live legacy data. A backup must include both metadata and its referenced files; metadata alone is not a backup.

## Verification

From the repository root with Go 1.22+ installed:

```bash
(cd engine && go vet ./... && go test -race ./...)
(cd gateway && go vet ./... && go test -race ./...)
```

`manifest_test.go` reconstructs persisted crash boundaries before/after manifest publication, before WAL checkpoint, and during input cleanup. It covers split/empty compactions, dropped tombstones, legacy adoption, invalid metadata, missing runs, unpublished outputs, and blocked writes after publication/checkpoint failures. `layout_test.go` and the POSIX-only `layout_lock_test.go` cover layout adoption, mismatch/corruption rejection, mode confusion, and root-lock lifecycle. These deterministic tests do not replace power-loss testing on the deployment filesystem or restore drills.

## Compatibility with the original main-branch manifest

The earlier main-branch engine wrote an unwrapped `{version: 1, runs: [...]}` manifest. On first open this format is strictly validated, its committed live set is loaded (never all files in the directory), and it is atomically upgraded to the checksummed envelope. Missing or invalid referenced runs abort the upgrade. Both empty and non-empty committed sets are supported. Metadata containing envelope fields must pass checksum validation and cannot fall back to the legacy format. Back up before upgrade and do not downgrade an upgraded directory.
