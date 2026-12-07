import { Diff, Search, SquareTerminal, UserRound } from 'lucide-react';
import { Label, NumberedList, Split } from '../components/ui';

const ICON = { size: 15, strokeWidth: 1.5 } as const;
const CHIPS = ['No network at V0–V1', 'Emulator only at V2', 'Dummy credentials', 'Read-only docs', '20 s timeout'];

export default function Safety() {
  return (
    <section id="safety" className="sec" aria-labelledby="safety-h">
      <Label>Safety</Label>
      <Split>
        <div>
          <h2 className="h2" id="safety-h" data-reveal>
            The Agent Has No Shell
          </h2>
          <p className="p mt-[18px]" data-reveal>
            Four function declarations and nothing else. Every call goes through one policy check in <code>policy.yaml</code>, every guard fails closed, and every call lands in the audit log.
          </p>
          <ul className="mt-7 flex flex-wrap gap-1.5" aria-label="Sandbox limits" data-reveal>
            {CHIPS.map((c) => (
              <li key={c} className="chip">
                {c}
              </li>
            ))}
          </ul>
        </div>
        <NumberedList
          items={[
            { title: <code>run_snippet</code>, body: 'Run code in the sandbox at a given level.', icon: <SquareTerminal {...ICON} /> },
            { title: <code>search_evidence</code>, body: 'Query the evidence index.', icon: <Search {...ICON} /> },
            { title: <code>propose_fix</code>, body: 'Submit a minimal diff. It is rerun on its own before it gets a level.', icon: <Diff {...ICON} /> },
            { title: <code>request_human</code>, body: 'Hand the case to a person instead of guessing.', icon: <UserRound {...ICON} /> },
          ]}
        />
      </Split>

      <div className="cells rules mt-[clamp(40px,6vw,72px)] lg:grid-cols-3">
        <div className="is-deny p-[22px]">
          <Label tone="o" className="mb-3.5">Denied outright</Label>
          <ul>
            <li>Recursive deletes and pipes into a shell</li>
            <li>Downloads piped into an interpreter</li>
            <li>IAM, Organizations and bucket deletes outside the emulator</li>
            <li>Dropping the endpoint override or adding real credentials</li>
          </ul>
        </div>
        <div className="p-[22px]">
          <Label className="mb-3.5">Asks a person first</Label>
          <ul>
            <li>Pushing a branch</li>
            <li>Opening a pull request</li>
            <li>Any V3 run against a real service</li>
          </ul>
        </div>
        <div className="p-[22px]">
          <Label tone="k" className="mb-3.5">Logged</Label>
          <ul>
            <li>
              Every tool call goes to <code>audit/actions.jsonl</code>
            </li>
            <li>Time, tool, argument hash, decision, approver and result</li>
          </ul>
        </div>
      </div>
    </section>
  );
}
