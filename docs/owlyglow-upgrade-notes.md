# OwlyGlow upgrade notes

Changes in the OwlyGlow tree that constrain how a deployment is upgraded or
rolled back. Read this before deploying a new pageserver.

## PostgreSQL 17.12 (17.8 multixact fix): no pageserver rollback once multixacts are ingested

PostgreSQL 17.8 (upstream 8ba61bc063, backpatched to 14) makes
`RecordNewMultiXact()` store the starting offset of the *next* multixid too.
The pageserver replays `XLOG_MULTIXACT_CREATE_ID` with its own redo, so it
does the same (commits 16502752c and b1ce1be3d):

- when the next multixid is on the same offsets page, it stores a new redo
  record, `NeonWalRecord::MultixactOffsetCreateWithNext`, that sets both
  entries;
- the next multixid's offset skips 0 at members wraparound, like Postgres.

This is done for every PG17 timeline, whatever the minor version of the
compute that wrote the WAL. The new record goes into delta layers, locally and
in remote storage.

**Consequence:** a pageserver built before this change cannot decode
`MultixactOffsetCreateWithNext`. Once a new pageserver has ingested a single
multixact creation (row locks shared by several transactions, `SELECT ... FOR
SHARE`, foreign key checks under concurrency, ...) on a timeline, rolling the
pageserver back to an older build breaks that timeline: reading its
`pg_multixact/offsets` pages fails, and so does a basebackup, so computes no
longer start.

What this means in practice:

- Roll the new pageserver out like a schema migration: canary first, and treat
  "roll back the binary" as unavailable after it has run on real tenants.
  Fix forward instead.
- A rollback stays possible only for tenants that the new pageserver has not
  ingested a multixact for, e.g. a canary on an idle tenant.
- Safekeepers and computes are not affected: they never store this record. A
  compute can still be rolled back to an older PG17 minor (the pageserver
  handles WAL from any PG17 minor).
- Do not run old and new pageservers on the same tenant (e.g. during a
  migration between pageservers of different builds); the old one cannot read
  layers the new one wrote.

We kept this design (rather than the community fork's jclab-oss/neon 28487c348, which
only uses existing redo records) because it keeps one record per key and LSN;
its cost is this one-way upgrade.

## PostgreSQL 18 and 19 computes

- Computes on 18 and 19 run with `io_method=sync`: Neon's storage manager reads
  pages synchronously, so asynchronous I/O workers bring nothing and are not
  supported.
- On 19, `COPY FREEZE` (and other multi-inserts that set a page all-frozen)
  sets the visibility map bits in the compute only: Neon's insert record does
  not carry them, so the pageserver's copy of the visibility map page lacks
  them until the compute evicts the page, which always writes a full-page
  image of visibility map pages. If the compute stops before that, the bits are
  lost and a later VACUUM sets them again. This only costs index-only scans and
  VACUUM work, never correctness (a missing bit is always safe).
- 19 widens multixact offsets to 64 bits. Its WAL records use separate record
  kinds in the pageserver (`*64` variants), so layer files written for 17 and
  18 keep their encoding; a pageserver must run this version before it ingests
  WAL from a 19 compute.

