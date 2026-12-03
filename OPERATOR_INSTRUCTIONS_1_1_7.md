# Operator quick instructions — upgrading to 1.1.7 (plain terminal, no Cursor)

1. Stop nothing yet. From the machine hosting CodeRaven:

   ```bash
   sha256sum -c SHA256SUMS                  # verify the zip you downloaded
   ./scripts/upgrade_to_1_1_7.sh ~/Applications/Kayock-CodeRaven \
        --archive Kayock-CodeRaven-1.1.7.zip
   ```

2. The script does everything else and prints each step. If ANY step
   fails, it puts your previous installation back exactly as it was and
   exits nonzero — read the printed diagnostics, fix the cause (most
   often: a regression failure or an unreachable health URL) and re-run.

3. Verify: open the dashboard; the header/health shows 1.1.7; your
   repositories, audit history and settings are unchanged. A rollback
   backup (`coderaven-backup-<timestamp>/`) is kept next to the install —
   delete it once satisfied.

4. If an audit shows "Incomplete audit — N work items never reached a
   model", press **Recover remaining work** on the audit page: it
   continues the same audit, keeps everything already done, and processes
   only the missing pieces.
