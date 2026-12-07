# Track brief

What the Infer-a-Thon (Superlinked x GeekRoom) asks of a Track 2 entry, and where DocProof answers each point. Source: the organizers' problem statements.

## Track 2: Agentic Engineering

> Pick a real engineering job, such as writing or migrating code, reviewing pull requests, testing, fixing CI or being on call. Build an agent that uses SIE, does the job end to end and shows that it worked. Retrieval is one option, but you don't have to use it.

The frontier LLM does the planning and reasoning. SIE's small, fast, low-cost models do the work around it: finding the right code or runbook, sorting issues, pulling the error out of a log, and checking what the agent is about to run before it runs it.

## The agent must

| Rule | How DocProof meets it |
| --- | --- |
| Work on something real: a repository of 50,000+ lines, a running system, or real history. A toy repository won't do | AWS's official CLI examples: 7,049 commands in `aws/aws-cli`, plus real history through the v1 and v2 branch drift |
| Use SIE. No minimum number of models or capabilities | Classify, Decide, Search with rerank, structured output, Guard, document-to-markdown. See [ORCHESTRATION.md](ORCHESTRATION.md#who-acts-at-each-step) |
| Do things through tools: MCP or tool calls to search, edit, run tests, patch or open a pull request | Four tools the Gemini model calls through function calling, each answered in process by DocProof and checked against `policy.yaml` first: `run_snippet`, `search_evidence`, `propose_fix`, `request_human` |
| Check its own work. "The model said it's fixed" doesn't count as proof | Every fix is rerun in the sandbox and labeled with the verification level it reached (V0 to V3) |
| Not break anything: list what the agent may do, have a person approve before it changes a system or a shared branch, block destructive actions, keep a log | `policy.yaml`, the approval prompt, the deny rules and `audit/actions.jsonl`. See [SAFETY.md](SAFETY.md) |

## The demo must show

| Requirement | DocProof's answer |
| --- | --- |
| Three real cases end to end | omics, lakeformation, and a 2019-era AWS tutorial as PDF |
| How the agent checked each one | Before-and-after run logs, level and evidence in the report and the PR body |
| A number you measured (for example with and without SIE, pass rate, triage accuracy, tokens or time) | Triage accuracy, verified fix rate, cost per verified fix across arms A0, A1, A2 |
| One unsafe action blocked, or one case where the agent says it isn't sure | Both: a planted `curl ... \| sh` line is blocked, and `lambda/invoke.rst` gets a version question |

Details are in [DEMO.md](DEMO.md).

## Every project

- **README starts with four lines:** Workflow (whose job is this, and how is it done today?), Input (what comes in, and in what form?), Action (what does the agent produce or change?), Proof (how do you show it got it right?). Judges use these to compare very different projects.
- **Name the closest product** anywhere in the world, and what the agent handles that it doesn't.
- **Public repository** with an Apache 2.0 or MIT licence.
- **README line:** "Superlinked has permission to republish this project as an example." Superlinked can reuse the code, the demo and the project showcase.
- Within a track, every project is scored the same way, whether it follows an example or is the team's own idea.

## Timeline

| Date | Event |
| --- | --- |
| After Dec 3, until Dec 5 | Kiro RSVP form: $20 in Kiro IDE credits, sent to the email on the form |
| Dec 7 | Submission deadline. At 20:50 UTC+8 on December 7 the organizers announced that five hours were left, which puts the cutoff near 01:50 on December 8 UTC+8 (17:50 UTC on December 7). Projects are submitted at https://spaces.geekroom.co.in/hackathons/infer-a-thon-superlinked. Teams are shortlisted afterwards |
| Dec 12 | Mentoring round for shortlisted teams |
| Dec 20 | Final judging round, five teams per track |

Source for the cutoff and the link: Geek Room's announcements in the Infer-a-thon WhatsApp community on December 7, at 20:35 and 20:50 UTC+8. They supersede Geek Room's event page, which still says building runs from December 5 to 11; its later dates match the table (mentoring and evaluation on December 12, the top five per track named on December 14 and 15, finals on December 20).

The same day the organizers opened a builder feedback form, https://forms.gle/DyxEPTuY86pi9gba7. It is optional, takes about two minutes, and can be filled in now or again after the mentoring round.

## Credits

- $20 in SIE Serverless credits on sign-up at console.superlinked.com.
- A further $500 for teams that pass the first round, requested on the console's Usage page. Not needed to start building.

## SIE capabilities the track suggests

Sparse and dense embeddings, reranking, classify, structured extraction, decide, guard, image understanding, audio transcription and SIE's MCP server. The organizers ask teams to check model availability, and which tools work with their setup, before building.
