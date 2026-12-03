# CodeRaven 1.1.18 cybersecurity assessment register

Daybreak Defense Factory reported access denied and marked the active workspace ineligible. Local security scanning was disabled in its setup response. No cloud scan, repository connection, or code transfer was initiated. The following entries are unassessed unless a narrower historical observation is listed.

| Reference | Area for Daybreak | Engineering evidence available |
| --- | --- | --- |
| DB-01 | Kernel enforcement and isolation boundaries for analyzers and test runners | The regression fixture uses a Bubblewrap stub. Kernel enforcement remains unverified. |
| DB-02 | Repository import, snapshot integrity, artifact confinement and link handling | Functional snapshot and artifact tests provide context. Specialized review is pending. |
| DB-03 | Local API, browser origin policy and approval boundaries | Local API, browser navigation and SSE were exercised. The evidence covers engineering behavior. |
| DB-04 | Provider routing, authorization, outbound data handling and external integration boundaries | Loopback fixtures exercise protocol and routing contracts. Live data flows remain outside the qualification. |
| DB-05 | Generated patches, reproduction plans and execution authorization | Native Git byte round trips and approval workflow regressions provide functional evidence. Specialized review is pending. |
| DB-06 | Dependency and release supply-chain assessment | A fresh extraction passed archive and source checksums. Dependency threat assessment is pending. |

The candidate and exact regression evidence identify the source revision by archive SHA-256 and retain the historical finding register.
