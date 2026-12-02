# DocProof docs

Everything needed to understand and build the project. Each fact has one home; other docs link to it.

| Read this | To answer |
| --- | --- |
| [TRACK_BRIEF.md](TRACK_BRIEF.md) | What does the hackathon require, and where does DocProof answer each rule? |
| [PRD.md](PRD.md) | What are we building, for whom, and what must it do? Requirements FR-1 to FR-13, SR-1 to SR-7, NFR-1 to NFR-6 |
| [RESEARCH.md](RESEARCH.md) | Why does this matter, what exists already, and what did the pilot find? |
| [ARCHITECTURE.md](ARCHITECTURE.md) | What are the pipeline steps, the verification levels, the stack and the module boundaries? |
| [DATA_MODEL.md](DATA_MODEL.md) | What does a snippet record look like, and which stage writes which field? |
| [ORCHESTRATION.md](ORCHESTRATION.md) | Who acts at each step, what are the thresholds, how does the repair agent loop, and how is the build split? |
| [SAFETY.md](SAFETY.md) | What may the agent do, what is blocked, and what needs approval? |
| [EVALUATION.md](EVALUATION.md) | How do we prove it works? Ground truth, metrics, ablation arms |
| [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) | What is built so far, and what comes next, day by day? |
| [DEMO.md](DEMO.md) | What does the video show, and what does the submission need? |
| [DECISIONS.md](DECISIONS.md) | What was decided and why, and what is still open? |
| [GLOSSARY.md](GLOSSARY.md) | What does a term mean here? |

Suggested order for a first read: PRD, ARCHITECTURE, DATA_MODEL, ORCHESTRATION, SAFETY, then IMPLEMENTATION_PLAN for where things stand.

## Keeping these current

- [IMPLEMENTATION_PLAN.md](IMPLEMENTATION_PLAN.md) holds the current state and the task checklist. Tick items as they land.
- A decision that changes a requirement, threshold, model or boundary goes in [DECISIONS.md](DECISIONS.md) and in the doc that owns the fact, in the same change.
- A change to the snippet record goes in the schema and [DATA_MODEL.md](DATA_MODEL.md) before code depends on it.
