# CodeRaven 1.1.19 isolated installation and rollback

This candidate was qualified in disposable side-by-side directories on Ubuntu
Portable with Python 3.14.4. A separate CPython 3.12.14 environment
qualified the headless wheel and targeted tests. Use the full archive for the
dashboard. Ubuntu Station later completed a manual upgrade of an existing
1.1.9 service to this tree: schema 33 migrated to 35 and the operator
database was retained. Automated upgrade scripts and native PowerShell
execution remain unqualified. A pending specialist security assessment
was not part of either drill and has not passed.

## Fresh side-by-side installation

Verify the accompanying archive checksum, extract into an empty directory,
then verify the internal manifest from its root.

```bash
sha256sum -c --quiet SHA256SUMS.sources
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt -c constraints.txt
.venv/bin/python -m pip check
```

`constraints.txt` pins the exact dependency closure 1.1.19 was
qualified against; `requirements.txt` alone keeps only the supported
floors. Static analyzer CLIs (`ruff`, `bandit`, `radon`, `vulture`,
`semgrep`, `gitleaks`, ...) are OPTIONAL and are not installed by
`requirements.txt`: the application reports each one as `unavailable`
with its install hint, and analyzers that are present are discovered
inside the application virtualenv as well as on PATH. Install the ones
you want, e.g. `.venv/bin/python -m pip install bandit ruff radon vulture`.

The source and installers require Python 3.12 or later. In an isolated
drill, supply a fresh configuration with an unused loopback port, a dedicated
database and data path, and an empty provider list. Run the application with
that configuration and verify that its health response reports 1.1.18.

## State migration and rollback

Keep the prior source tree and its virtual environment available. Back up the
prior database using SQLite's backup mechanism after stopping its writers.
Copy the backup and any needed repository or snapshot state to separate
candidate paths. Point the candidate configuration at the copies. Startup
runs migrations automatically. Check health, database integrity, and the
retained records before switching any operator workflow.

To roll back the isolated drill, stop the candidate process and restore the
backup to a fresh path used by the retained prior archive. Recheck startup
and records. The drill qualified synthetic database restoration and independent
venvs.

The Station upgrade kept a SQLite backup and a tar of the previous tree
before the live service was replaced. Rollback is: stop the service and
its LAN proxy, unpack that tree, replace `data/coderaven.db` with the
SQLite backup, delete leftover `-wal` and `-shm` files, restore the
previous unit files, and start the service. Confirm the health version
and record counts. Service-manager scripted rollback remains unqualified.
