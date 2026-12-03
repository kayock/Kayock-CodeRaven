# Operator quick instructions — 1.1.8 upgrade and recovery (plain terminal)

## Upgrade

```bash
sha256sum -c SHA256SUMS                       # verify the zip you downloaded
./scripts/upgrade_to_1_1_8.sh ~/Applications/Kayock-CodeRaven \
     --archive Kayock-CodeRaven-1.1.8.zip
```

The script prints its transaction state at every step (preflight →
service_shutdown → backup_completed → staging_qualification →
installation_modification → service_restart → health_qualification →
committed). Before the install is modified, failures leave everything
untouched and restart your services. After modification, ANY failure
triggers an automatic, VERIFIED rollback; the script says so explicitly
and exits nonzero. If it ever prints MANUAL RECOVERY REQUIRED, follow the
printed steps — the backup directory named in the message is complete
(application, virtual environment, .git, data, configuration).

## If an upgrade fails

1. Read the last `[upgrade] ERROR:` line and the transaction state.
2. Before-modification failures: fix the cause (dependencies, checksums,
   disk space) and re-run — nothing was changed.
3. After-modification failures: the script already restored and verified
   your previous installation; fix the cause and re-run.
4. MANUAL RECOVERY REQUIRED: follow the numbered steps in the message
   (quiesce writers → `rsync -a --delete BACKUP/ TARGET/` → start app →
   verify `/api/health`). Keep the backup until healthy.

## Incomplete audits (unchanged from 1.1.7)

If an audit shows "Incomplete audit — N work items never reached a
model", press **Recover remaining work** on the audit page. Deferred
work items (request budget below the minimum viable fragment) also stay
recoverable; they are listed in the audit events with explicit reasons.

## Requirements

`fuser` (psmisc) or `lsof` must be installed — the upgrade refuses to
run without a way to verify no database writers are active.
