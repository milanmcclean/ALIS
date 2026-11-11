# Runbook

What to do when the installation misbehaves, and how to take it back to a known state. It assumes the topology in
[DEPLOYMENT.md](DEPLOYMENT.md): an orchestrator unit on the compute node with Redis and Qdrant in containers beside it,
and the BFF and UI units on the front-end host. Commands run on the node they name. Nothing here replays a queue,
rebuilds the vector store or touches a secret.

## Read the state first

| Question | Where |
|---|---|
| Is the orchestrator up, and what does it see? | `GET /health` on `:8200` with the service token: `status`, each service's state, `gate`, `alerts`, `queue_runner`, `queue` |
| Is new work admitted? | `GET /ready` (200 admitted, 503 not), or `gate.admitting` and `gate.refusing` on `/health` |
| Is the node in maintenance? | `ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py status` on the compute node (exit 3 while in maintenance) |
| Has a dependency been down? | `journalctl -u <orchestrator unit> | grep ALERT`, and `alerts` on `/health` |
| What do users see? | The status line in the UI: available, starting, in maintenance, degraded, unavailable |

`/health` without the token answers 401. That is the expected answer, not a fault.

## New work is refused

A submission or an upload answers HTTP 503 with a reason and a Retry-After. The UI's status line says why. Work already
accepted keeps running and stays readable.

| `gate.refusing` | Meaning | Do |
|---|---|---|
| `maintenance` | An operator set the flag | Finish the planned work, then `maintenance.py off`. The reason and who set it are in the flag file and on `/health` |
| `starting` | The service started less than `startup_ready_timeout_s` ago and a required dependency has not answered yet | Wait. If it stays `starting` past the timeout, read `services` on `/health` for what is down |
| none, but `alerts.active` lists `redis` | The queue store is unreachable | [Queue store outage](#queue-store-outage) |
| none, and `/health` itself does not answer | The orchestrator is down | `systemctl status` and `journalctl -u` for the unit; if a redeploy just happened, [roll it back](#roll-back-the-orchestrator) |

## Queue store outage

**Symptom.** One journal line, `ALERT redis outage began at <time> after 2 consecutive failures: <error>`, the status
line reading "Compute node degraded", `alerts.redis.state` `down` on `/health`, and submissions answering 503. There is no
further line while the outage lasts, so a missing `ended` line means it is still on.

**What the service does on its own.** It keeps refusing new work, keeps the process heartbeat trying every two seconds,
and keeps retrying startup claim recovery in the background. A job that was running when Redis went away is not run
again: its worker finishes or gives up, and the reconciler resolves the record once Redis is back and the fence has
lapsed. The final states and whether a retry is safe are in the
[job lifecycle table](ARCHITECTURE.md#job-lifecycle).

**Do.**

1. On the compute node, check the Redis container from `compute/containers/docker-compose.yml`: `docker compose ps` and
   `docker compose logs --tail 100 redis`. A stopped container is started with `docker compose up -d redis`; the data
   directory is a bind mount, so a restart keeps the records.
2. Do not flush, delete or rewrite keys, and do not replay the historical lanes: the lanes hold work an earlier release
   queued, and the installed release never takes it.
3. When Redis answers again the next heartbeat logs `ALERT redis outage ended after <n> s`, `/health` returns to `up`,
   and new work is admitted without a restart. Confirm with `/ready`.
4. Read `queue.statuses` on `/health` and the job records that were running at the time. An `interrupted_by_restart` or
   `execution_interrupted` job is retried by its submitter only if the table above says it is safe.

If the container will not start on its data, that is a [store restore](#restore-the-stores), not a repair in place.

## Planned maintenance

1. `ALIS_CONFIG=spark .venv/bin/python scripts/maintenance.py on --reason "<what, roughly how long>" [--until <ISO 8601>]`.
   New work is refused with that reason from the next request; `--until` sets the Retry-After.
2. Wait for `queue.statuses.running` on `/health` to reach 0 if the work needs the node quiet.
3. Do the work: a redeploy, a model change, a container update.
4. `maintenance.py off`, then confirm `/ready` answers 200. After a restart, that takes up to `startup_ready_timeout_s`.

The flag is a file at `maintenance_flag_path`, so it survives a restart and needs no token to set or clear.

## Roll back the orchestrator

Every `redeploy-orchestrator.sh --apply` writes a backup of the tree it replaced to `~/alis-backups/` and prints the
rollback command; a failed deploy rolls itself back. To roll back later, on the compute node:

```bash
bash ~/alis-orchestrator/deploy/redeploy-orchestrator.sh --rollback ~/alis-backups/orchestrator-TIMESTAMP.tgz
```

It restores the code directories, puts back the deployment-local files the backup held, restarts the unit and runs the
same verification as a deploy: health with and without the token, the schema routes off, the upload route present, and
`queue_runner.enabled` equal to `EXPECT_QUEUE_RUNNER` (default `false`). It never writes `.venv`, `data/`, `logs/`,
`.git` or the deployed config. Put the node in maintenance first if users are active; take it out once `/ready` is 200.

## Roll back the front end

`apply-to-existing.sh` keeps the previous tree beside the live one as `<tree>.prev-TIMESTAMP`. To go back, from the
staging pack on the front-end host, with `DEST` the live tree and `BACKUP` that copy:

```bash
sudo -E env DEST=<live tree> BACKUP=<live tree>.prev-TIMESTAMP APPLY_START=0 bash <pack>/frontend/deploy/dell-stage/rollback.sh
```

It stops the running units, restores application-owned code, and leaves production-owned trees and the BFF's database
alone. Set `RESTORE_DB=1` only to replace the migrated database with the backup copy, which discards every change
users made since the apply. Start the units, then run `post-install-acceptance.sh` against the host.
[frontend/deploy/dell-stage/README.md](../frontend/deploy/dell-stage/README.md#rollback) has the full sequence.

## Restore the stores

A backup set is the Redis data directory (dump and append-only files), the Qdrant storage directory, and the BFF's
SQLite database with its write-ahead log, each with recorded hashes. Restoring one replaces that store wholesale; there
is no partial import.

1. Put the node in maintenance and wait for running work to finish. Stop the orchestrator unit, then the containers.
2. Verify the copies' hashes against the record, then replace the store's data directory with the copy. For the BFF,
   stop its units and replace the database and its write-ahead log together.
3. Start the containers and check what loaded before anything else does: the Redis key count and the job records, each
   Qdrant collection's point count, and the database's integrity check. Compare with the counts recorded when the backup
   was taken.
4. Start the orchestrator. `/health` must answer 401 without the token and 200 with it, report the queue as before, and
   run no job. Read a known result through the API. Start the BFF and confirm it reaches the orchestrator.
5. Take the node out of maintenance.

This sequence has been proven once, on a workstation, from unencrypted copies of the production stores, with the
installed release's source and overlay files ([VALIDATION.md](../VALIDATION.md#restore-drill)). It has not been run on
the production hosts, and the encrypted backup set has not been decrypted and restored, so treat it as the procedure to
rehearse before it is needed, not as a claim about the production backups.

## The queue runner

The background queue runner is off in the installed release and stays off. It executes at least once, so an
interruption can run a job's side effects twice ([README, known limitations](../README.md#known-limitations)). The
service refuses to start it on a request alone: `queue_runner_enabled: true` or `ALIS_QUEUE_RUNNER_ENABLED=1` without
`queue_runner_ack: "reviewed"` or `ALIS_QUEUE_RUNNER_ACK=reviewed` logs one `ALERT queue runner` line at start, leaves the
runner off and reports the reason on `/health` under `queue_runner.enforced`.

To turn it on deliberately: review the preserved queue state first, since the runner will take what is on the lanes;
set both keys in the deployed config; redeploy with `EXPECT_QUEUE_RUNNER=true` so the verification expects the change
instead of rolling it back; and confirm `queue_runner.enabled` and `queue_runner.running` are both true on `/health`.
To turn it off, remove either key and redeploy with the default expectation.

## After a crash or a restart

Nothing is re-run automatically. On the next start the service recovers its own claims, resolves jobs whose owner is
gone, and reports each as the table in [ARCHITECTURE.md](ARCHITECTURE.md#job-lifecycle) says. An upload that was
reading when the service stopped is requeued and read again. Check `targeted_dispatch` and `queue.statuses` on `/health`
once `/ready` answers, and tell the submitters of interrupted jobs whether their job type is safe to retry.
