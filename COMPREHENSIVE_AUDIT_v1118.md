# Kayock CodeRaven 1.1.18 RC9 release qualification

**Supported-installation verdict: recommended for a fresh, isolated Ubuntu Portable installation on CPython 3.12 with writable local storage and one scheduler per database.** Optional inference and specialist qualification remain separate.

RC9 preserves RC8 and fixes its six reproduced defects. The RC8 qualification archive retains the original reproductions, the seven-order matrix, Firefox checks and matched workload measurements. RC9 used targeted controls and one complete CPython 3.12.14 suite after the freeze.

## Repairs

| Finding | Verified change |
|---|---|
| MALFORMED-EXPERIMENT-MEASUREMENTS | Trial and group diagnostics accept finite numeric measurements. Invalid values remain unknown and explicit zero contributes as a measurement. |
| CORPUS-CONCURRENT-PUBLICATION | A local process lease serializes corpus writers. The prior corpus survives staging failures and is restored after an interrupted promotion. |
| REPORT-SCRATCH-RECOVERY | Recovery removes abandoned private work under the database transaction. It checks an export's live lease and preserves registered artifacts. |
| TRUNCATED-EVIDENCE-LABEL | Output assertions record completeness. A marker absent from a captured prefix yields an inconclusive result, and the verifier does not treat it as proof. |
| EMPTY-FILE-PATCH-VALIDATION | The canonical zero old-start insertion into an existing empty file passes both validation and Git application. |
| NESTED-JUNIT-DOUBLE-COUNT | Each nested testcase has one result. Failures, errors and skips retain separate counts. |

## Qualification

The single complete final suite recorded **1,137 passed, 0 failed, 0 errors, and 10 skipped**. All six repair tests passed again. The skips cover unavailable provider and kernel-namespace conditions. The source manifest verified before and after the run.

The frozen archive SHA-256 is e73b8ff51b2652b93ed79353694b749ee57099ea6524e6564e4cc702e97361fa. The delivery process verifies all 574 archived checksums and compares the delivery payload with the tested input, allowing only qualification documents, registers and their manifest to differ.

A fresh isolated installation reused the verified offline wheelhouse. Its core workflow imported and indexed a disposable Python repository, built the expected dependency edge, completed a native analyzer audit, persisted a finding, preserved suspected status under provider-free re-verification, and generated and downloaded all six report formats. A benign patch drill checked concurrent application, interrupted registration, preservation of the pinned snapshot and retry. The benchmark drill verified scoring and unknown propagation. A separate freshly isolated runtime exercised both pause/cancel orders, scheduler ownership and abandoned work recovery. Shutdown, rollback and non-purge uninstall passed.

The existing successful RC8 Firefox and performance evidence was retained. No live inference authorization was supplied. All RC9 provider calls used local fixtures. Daybreak denied access and the handoff was preserved.

## Examination scope

The updated register records 85 deep application reviews and three focused reviews, including the new lease module in the application inventory. The three focused rows describe analyzer adapters, functional path and archive handling, and subprocess supervision. Their supported functional paths were examined. Optional tools, specialist containment and adversarial review remain limited. Generated files and disposable fixtures were not promoted solely to increase coverage.
