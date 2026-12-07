import { useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { Label, Split } from '../components/ui';
import { REPO } from '../content';

const COMMANDS = [
  `git clone ${REPO} && cd docproof`,
  'python -m venv .venv && source .venv/bin/activate',
  'pip install -e ".[dev]"',
  'docker build -f docker/sandbox.Dockerfile -t docproof-sandbox .',
  'docproof scan path/to/docs --target awscli==1.46.3 --out scan.jsonl',
  'docproof fix scan.jsonl --docs path/to/docs --out fixes.jsonl',
  'docproof report fixes.jsonl --out-dir report',
];

export default function Start() {
  const [copied, setCopied] = useState<'idle' | 'done' | 'failed'>('idle');

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(COMMANDS.join('\n'));
      setCopied('done');
    } catch {
      setCopied('failed');
    }
    window.setTimeout(() => setCopied('idle'), 1600);
  };

  return (
    <section id="start" className="sec" aria-labelledby="start-h">
      <Label>Get started</Label>
      <Split>
        <div>
          <h2 className="h2" id="start-h" data-reveal>
            Try It On Your Docs
          </h2>
          <p className="p mt-[18px]" data-reveal>
            Needs Python 3.11 or later and Docker. <code>fix</code> needs a Gemini key and uses SIE for evidence when a key is set. Nothing is pushed until you type “yes”.
          </p>
          <div className="mt-9 border-t border-dashed border-line-2 pt-5" data-reveal>
            <Label tone="k" className="mb-3">Closest product</Label>
            <p className="max-w-[52ch] text-[14.5px] leading-[1.6] text-ink-2">
              <strong className="font-medium text-ink">Mintlify Autopilot</strong> drafts doc updates when your own merged code changes. DocProof handles what it does not: docs that break because upstream tools changed, PDF eBooks, and fixes verified by running them.
            </p>
          </div>
        </div>
        <div className="term" data-reveal>
          <div className="term__bar">
            <span>bash</span>
            <button type="button" className="copy" onClick={copy} aria-live="polite">
              {copied === 'done' ? <Check size={13} aria-hidden="true" /> : <Copy size={13} aria-hidden="true" />}
              {copied === 'done' ? 'Copied' : copied === 'failed' ? 'Select to copy' : 'Copy'}
            </button>
          </div>
          <div className="term__body">
            <code>
              {COMMANDS.map((c) => (
                <span key={c} className="cmd">
                  {c}
                </span>
              ))}
            </code>
          </div>
        </div>
      </Split>
    </section>
  );
}
