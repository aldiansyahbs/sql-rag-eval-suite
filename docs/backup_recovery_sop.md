# Backup and point-in-time recovery SOP

## Recovery objectives

| Service tier | RPO | RTO | Coverage |
| --- | ---: | ---: | --- |
| Production commerce database | **5 minutes** | **60 minutes** | Continuous WAL archive plus daily base backup |
| Analytics staging database | **24 hours** | **8 hours** | Daily snapshot; rebuildable from source exports |

Production objectives apply to acknowledged transactions in the primary region. The RPO is met only while WAL archiving is current; a green base-backup job alone does not prove recoverability. Backups and WAL are encrypted in transit and at rest, retained for **35 days**, and access is limited to database on-call and security administrators.

## Preconditions and controls

- Page the incident commander and database on-call for any production restore. Record incident ID, target recovery time (UTC), affected cluster, and authorized operator.
- Restore into an isolated cluster or network first. Never overwrite the only surviving primary during diagnosis.
- Confirm the latest successful base backup, WAL archive continuity, encryption key access, and sufficient storage for at least **1.5x** the source database size.
- Preserve the original cluster and its logs until application owners validate the recovered data and incident command authorizes cutover.

## PostgreSQL PITR procedure

1. Select a recovery target timestamp in UTC. For accidental data loss, choose a point immediately before the destructive transaction; confirm that timestamp with the application owner.
2. Provision a clean PostgreSQL server on the supported major version. Restore the latest base backup completed before the target time using the approved backup tool.
3. Configure `restore_command` to fetch archived WAL from the protected archive, and set `recovery_target_time` to the approved UTC timestamp with `recovery_target_action = 'promote'`. Keep the restore isolated from application writes.
4. Start PostgreSQL and follow recovery logs. If WAL is missing or decryption fails, stop and escalate; do not promote an incomplete recovery. Validate recovery reached the requested target and inspect replay errors.
5. Run integrity checks: confirm expected schema/migrations, compare row counts and newest `placed_at`/`paid_at` values with known checkpoints, and verify customer/order/payment foreign-key consistency. Ask the application owner to run critical read-only smoke queries.
6. Record the achieved data-loss window (latest recovered commit versus incident time) and elapsed recovery time. If either objective is breached, declare an SLA miss and notify incident command.
7. Obtain incident commander approval for cutover. Pause writers, update routing, validate a small write/read transaction, then resume traffic while monitoring errors, replication, and WAL archiving for **30 minutes**.
8. Retain the old primary read-only until the incident commander approves its disposal. Re-establish backups and replica coverage on the recovered primary before closing the incident.

## Verification and exercises

- Alert if the newest archived WAL is more than **5 minutes** behind the primary or the last successful production base backup is older than **26 hours**.
- Restore a production backup to an isolated environment at least **quarterly**. Demonstrate RPO <= 5 minutes and RTO <= 60 minutes; attach timestamps, logs, and validation results to the exercise record.
- A backup is considered usable only after a restore and validation. If a quarterly exercise fails, open a severity-2 reliability issue within **1 business day** and repeat the restore after remediation.
