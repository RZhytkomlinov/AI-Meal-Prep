# Architecture decision records

One file per decision that was genuinely contested - where a reasonable
engineer would have chosen otherwise, or where this project *did* choose
otherwise first and the reversal is the interesting part.

`CLAUDE.md` holds the operational detail and the conventions; these hold the
reasoning.

| | Decision | Status |
|---|---|---|
| [0001](0001-sql-and-cosmos-together.md) | Azure SQL and Cosmos DB side by side | accepted |
| [0002](0002-the-allergen-guard-is-code-not-a-prompt.md) | The allergen guard is deterministic code, and it fails closed | accepted |
| [0003](0003-identity-never-travels-as-a-model-argument.md) | Identity and retrieval scope never travel as model arguments | accepted |
| [0004](0004-ingestion-is-asynchronous.md) | Ingestion is asynchronous, and OCR is a fallback inside it | accepted |
| [0005](0005-rate-limiting-is-a-dependency-keyed-on-oid.md) | Rate limiting is a dependency, keyed on the Entra `oid` | accepted |
| [0006](0006-three-terraform-layers.md) | Three Terraform layers, each named for its contents | accepted |
| [0007](0007-langfuse-on-an-isolated-tracer-provider.md) | LLM tracing is Langfuse, on a TracerProvider of its own | accepted, supersedes the plan |
| [0008](0008-readiness-makes-real-calls-but-only-sql-gates-traffic.md) | Readiness makes real calls, and only SQL gates traffic | accepted |
| [0009](0009-the-agent-eval-scripts-the-model.md) | The agent eval scripts the model, and gates every push | accepted, supersedes the plan |
| [0010](0010-the-ui-has-no-build-step.md) | The client has no build step, and MSAL is vendored | accepted |
