# Postgres store design

The API keeps accounts, API keys, rebuild jobs, leases, usage counters, merchandising and the query log in one SQLite
file. SQLite holds on one host only. This design adds Postgres for the same data, so several hosts can serve the same
accounts. SQLite stays the default and API behaviour does not change.

Not covered: shared rate limits (Redis, a separate item). Copying an existing SQLite file is covered by an operator command (see Copying SQLite data).

## Choosing the backend

| `DISCOVERY_DATABASE_URL` | `DISCOVERY_ACCOUNTS_DB` | Store |
| --- | --- | --- |
| unset or empty | unset | none, the catalogue API is off |
| unset or empty | a path | SQLite |
| `postgresql://…` | any | Postgres (the URL wins) |

`DISCOVERY_DATABASE_SCHEMA` (default `discovery`) and `DISCOVERY_DATABASE_POOL_SIZE` (default 10) tune it. The URL may
hold a password, so it is left out of `repr`, of the settings dump and of every validation error. Staging needs
`sslmode=require` or stronger; production needs `verify-ca` or `verify-full`, as it does for OpenSearch. If Postgres
cannot be reached within 30 seconds at start-up the process exits with an error.

## Structure

`app/storage` holds one small `Database` interface (`execute`, `session`, `transaction`, `now`) with two
implementations: `SqliteDatabase` (built-in `sqlite3`, one connection behind a lock) and `PostgresDatabase`
(`psycopg` 3 with `psycopg_pool`). Each store module keeps its protocol and has one class holding the queries, written in
SQL both engines accept. The `Sqlite…Store` classes add the SQLite schema and its old-file upgrades. What differs lives in the
`Database`: placeholders, the tie-break column (`rowid` or an identity column `seq`), locks and the clock.
`open_storage(settings)` picks the implementation for the API and for the operator commands.

One copy of the queries was chosen over two classes per module: two copies would drift, and the same tests cover both.

Details that keep behaviour equal:

- Text columns use `COLLATE "C"`, so sorting and timestamp comparison match SQLite's byte order in any database locale.
- Bodies and lists stay JSON in `TEXT`, timestamps stay ISO text. They are never queried inside, and `JSONB` would reorder them.
- Postgres text cannot hold a NUL character, which a search query can contain. It is replaced with U+FFFD.
- Reports read inside one `REPEATABLE READ` snapshot, so another host's purge cannot change the rows half way.

## Schema and migrations

Numbered SQL files in `app/storage/migrations`, recorded in `discovery_migrations`. Opening the store applies what is
missing, in one transaction under an advisory lock, so hosts that start together apply each file once. When nothing
is missing no DDL runs, so the API's role needs no DDL rights if an operator migrates first:
`python -m app.storage.migrate`. Migrations must be additive, because old and new hosts overlap in a rolling upgrade.

All tables live in their own schema. This is a safety rule: account deletion purges every table that has an
`account_id` column, so it must never see another application's tables.

**The older baseline** (`app/persistence/migrations/0001_discovery_baseline.sql` and `models.py`) is left alone. It describes
tenant-scoped catalogue, profile and interaction records from an earlier phase. Nothing runs it, it has no
accounts, keys, jobs or leases, and its tables have no `account_id`. Reusing it would create three unused tables.

## Leases across hosts

A lease is a row in `account_leases` with a holder token, a purpose and an expiry. One statement takes it:

```sql
INSERT INTO account_leases … ON CONFLICT (account_id) DO UPDATE SET …
WHERE account_leases.holder = excluded.holder OR account_leases.expires_at <= now
```

Two hosts conflict on the row; the second waits for the first, re-checks the condition and gets nothing. The holder
renews at a third of the lease time, and a host that dies loses the lease when it expires.

- **The database's clock** decides expiry, heartbeats and stale jobs. Hosts' clocks may differ by more than a lease.
- **Not session advisory locks:** they would pin a pooled connection for a whole rebuild, vanish on a network blip
  while the rebuild continues, and could not tell the caller who holds the lease.
- **Not `SKIP LOCKED`:** that is for workers sharing a queue. Here a job runs in the process that accepted it.

At most one queued or running job per account: the check and the insert run in a transaction under an advisory lock for that
account, and a partial unique index enforces it. The same lock makes the rule, synonym and rewrite limits exact.

## Deleting an account while requests are running

SQLite has one writer, so a `BEFORE INSERT` trigger that checks `accounts` is exact. Under Postgres an insert that started before the deletion
committed would still see the account, and its row would outlive it. So:

- The trigger selects the account row `FOR KEY SHARE`, and drops the insert if there is none.
- The purge first selects the account row `FOR UPDATE`, then deletes from every table in the same transaction.

An insert already in progress commits first and is purged; a later one waits, then finds no account and is dropped. This is the
lock a foreign key takes, but a foreign key would raise an error in a search that only wanted to log its query.

## Moving from SQLite at start-up

An install moves to Postgres by setting `DISCOVERY_DATABASE_URL` and nothing else: with `DISCOVERY_ACCOUNTS_DB` still
naming the old file, the API copies that file into Postgres when it starts (`app/accounts/sqlite_import.py`), after the
migrations and before it serves. It is the copy below, run by the API instead of an operator.

- **Which file.** `DISCOVERY_ACCOUNTS_DB`, not a new setting. Before this, setting the URL made the API ignore that
  variable, so an existing install already has both set at the moment it switches (the self-run package sets the SQLite
  path in `compose.yaml` and the URL in `.env`). A second variable would be one more step to forget, and forgetting it
  would start on an empty database. To start empty on purpose, unset `DISCOVERY_ACCOUNTS_DB`.
- **When.** Only when every table in the schema is empty, the file exists and holds at least one row, and no copy has
  committed before. A committed copy leaves the row `copied_from_sqlite` in `discovery_migrations`, in the same
  transaction as the data; `migrate` reads that table only for the names of migration files, so the marker needs no
  table or migration of its own. With the marker, later starts never copy again (they log that the file can be
  removed), even if every account is later deleted. A schema that already holds rows is left alone with a warning that
  names the tables. The copy command writes the same marker, so the API does not repeat a copy made by hand.
- **Roles.** `all` and `control` only. A `data` process never copies: start the control process first, since a data
  process that starts before the copy commits serves an empty database (keys do not authenticate) until it does.
- **Several hosts at once.** The copy runs inside one transaction holding the advisory lock the command takes
  (`copy_to_postgres`), with the lock wait raised to 15 minutes for that transaction. A second host blocks on the lock
  before it serves, then sees the marker and starts without copying. No host can read a half copy: other connections
  see nothing until the commit, and then everything.
- **Failure.** Any error, or a refusal (a table or column the schema lacks, for a file from a newer version), rolls the
  copy back and raises `SqliteCopyFailed`, so the API does not start. Serving an empty Postgres would look like every
  account had vanished, and keys would stop working; failing start-up makes the operator see the cause in the log
  first. The message names the file and the first line of the cause, never the URL; the cause's own traceback is
  suppressed. The operator fixes the cause and starts again, or unsets `DISCOVERY_ACCOUNTS_DB` to start empty.
- **The SQLite file** is opened read-only (`mode=ro`), never changed or removed. After the copy the log says it can be
  removed once the data is checked, with `DISCOVERY_ACCOUNTS_DB` unset. Clearing the URL goes back to the file as it was.

## Copying SQLite data

`python -m app.accounts.copy_to_postgres --sqlite PATH [--postgres-url URL] [--schema NAME] [--dry-run]` moves an existing
SQLite file into an empty Postgres schema, once. The API now runs the same copy at start-up (above), so the command is no
longer needed for a move; it stays for `--dry-run` and for a copy by hand. The URL defaults to `DISCOVERY_DATABASE_URL`
and is never printed. Stop the API that uses the SQLite file first, so nothing is written during the copy.

- **Tables are discovered, not listed.** The tables come from the SQLite file and the Postgres schema, so a table added by
  a later migration is copied without changing the command. A SQLite table or column that Postgres lacks refuses the copy
  (exit 2). A Postgres table the file lacks stays empty. Tables run in foreign-key order.
- **Never merges.** If any target table holds rows the command refuses (exit 2); there is no `--force`. It creates the
  schema through the store's own migrations first.
- **One transaction.** Any error, or any table whose count differs afterwards, rolls everything back (exit 1). The count
  check matters because the `needs_account` guard drops, without an error, a row whose account does not exist, so an
  orphan row in the SQLite file would otherwise vanish silently.
- **Values are copied as they are.** Timestamps are ISO text and key hashes are text, so both are byte-for-byte equal
  and every key authenticates as before. The one change is the NUL character, which the store replaces with U+FFFD on
  every write. Rows are read in `rowid` order so the `seq` tie-break follows the original order.
- **Identity columns.** `ubi_events.event_id` keeps its value. Last, every identity sequence is moved past the largest
  copied value, so new rows do not collide. (A sequence move survives a rollback in Postgres, so it runs only after
  every check has passed.)
- **Report.** A `table | sqlite | postgres` count table. `--dry-run` prints the SQLite counts and writes nothing; if the
  schema already has its tables it also runs the checks above, otherwise it says a real run would create them.

## Tests

A `backend` fixture runs the store, API, deletion and rebuild tests on SQLite, and again on Postgres when
`DISCOVERY_TEST_POSTGRES_URL` is set; otherwise the Postgres runs are skipped. Each Postgres test gets its own schema, dropped
afterwards. Postgres-only tests cover two-connection leases, stale-job takeover, late inserts during a deletion,
concurrent key creation and concurrent migration. CI runs both against a Postgres service container.

## Limits

- The connection settings are per session, so a PgBouncer in front must use session pooling.
- Rate limits are per process unless `DISCOVERY_RATE_LIMIT_STORAGE_URI` points at shared storage.
- A queued job is not handed to another process. If the process that holds it stops, the job is failed as
  `interrupted` once its owner's heartbeat (`rebuild_owners`, refreshed every lease period, on the database's clock) is
  three lease periods old, and it can be started again. A job's age alone never fails it, so a starting process leaves
  jobs that other live hosts hold.
