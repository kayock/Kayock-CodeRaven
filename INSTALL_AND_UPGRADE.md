# Installation and upgrades — 1.1.19

Automated upgrade scripts are discontinued and unqualified.
`scripts/upgrade_to_1_1_8.sh` is kept for reference only. It is not a
release gate and must not be used on a running deployment.

The supported procedure is manual. Details and the isolated-drill steps
are in `MANUAL_INSTALLATION.md`.

## Fresh installation

```bash
sha256sum -c SHA256SUMS
unzip Kayock-CodeRaven-1.1.19.zip -d ~/Applications
cd ~/Applications/Kayock-CodeRaven-1.1.19
sha256sum -c --quiet SHA256SUMS.sources
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt -c constraints.txt
.venv/bin/python -m pip check
cp config.sample.yaml coderaven.yaml   # edit host, port, and providers
.venv/bin/python -m coderaven.main
curl -s http://127.0.0.1:8420/api/health    # "version": "1.1.19"
```

Python 3.12 or later is required. The Station install used Python 3.14.4.
Optional analyzer tools (`ruff`, `bandit`, and the others listed in the
README) are detected at runtime.

## Upgrade an existing installation

1. Record the running version, `coderaven.yaml`, database path, and
   service unit.
2. Stop writers, then take a SQLite backup of the database and a copy of
   the source tree, virtualenv, and service units.
3. Extract RC9 into an empty directory. Verify `SHA256SUMS.sources`.
   Install dependencies into a new virtualenv.
4. Copy the backup database to a disposable path. Point an isolated
   configuration at that copy, an unused loopback port, and empty data
   directories. Start it and confirm health reports 1.1.18, schema
   migration, integrity, and the original record counts.
5. Stop the isolated candidate. Stop the live service. Overlay the RC9
   source onto the installation, leaving `.git`, `data/`, `coderaven.yaml`,
   and the virtualenv in place. Reinstall requirements into the existing
   virtualenv.
6. Start the service. Confirm health, record counts, and the LAN proxy
   if one fronts the loopback bind.

On Ubuntu Station this migrated schema 33 to 35 and preserved the
operator database. Keep the backup until the new service has been
checked. Restore it by stopping the service, unpacking the previous
tree, replacing `data/coderaven.db` with the SQLite backup, removing
any `-wal` and `-shm` files, and starting the previous unit.

## Not covered

Service-managed upgrade scripts, native Windows, and a specialist
security assessment are outside this procedure. Do not treat a
successful Station startup as that assessment.
