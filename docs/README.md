# `advanced-nlp-labs` documentation

Diagrams and contracts shared by all labs (Lab 01-04).

| File | Contents |
|---|---|
| [architecture.md](architecture.md) | Repository structure, package dependencies, common/lab layers |
| [data-contracts.md](data-contracts.md) | Data contracts: document catalog, excerpts, ES index schemas |
| [diagrams/](diagrams/) | SVG diagrams: system, components, target-use chain, and one diagram per lab |

![System overview](diagrams/pipeline.svg)

*High-level diagram: four labs as a pipeline over the shared `common/anlp_core`.*

![Target use: the action chain](diagrams/usage-chain.svg)

*The intended end-to-end path: new files → indexed corpus → on-demand search or a scheduled
topic report.*

Each lab describes its own details in its `README.md` (the main report for that lab).
