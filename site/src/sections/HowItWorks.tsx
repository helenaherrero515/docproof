import { useRef } from 'react';
import { Head, Label } from '../components/ui';
import { gsap, prefersReducedMotion, ScrollTrigger, useGSAP } from '../lib/motion';

interface Step {
  title: string;
  body: string;
  tag: string;
  llm?: boolean;
  branch?: string[];
}

const STEPS: Step[] = [
  { title: 'Ingest', body: 'Markdown, RST and PDF eBooks. A PDF is turned into Markdown first.', tag: 'SIE docling for PDF' },
  { title: 'Extract', body: 'Each code block becomes a record: language, placeholders, prerequisites, expected output and target version.', tag: 'Parsers' },
  { title: 'Run', body: 'Each command runs in a locked-down container: networking off at V1, only the Moto emulator at V2.', tag: 'Docker sandbox' },
  {
    title: 'Triage',
    body: 'Rules that read the AWS service models settle most failures. SIE settles the rest.',
    tag: 'Rules · SIE',
    branch: ['doc bug: repair', 'not a doc bug: report', 'unsure: a person'],
  },
  { title: 'Retrieve', body: 'A hybrid dense and sparse index finds the current API. A reranker keeps the best three chunks.', tag: 'SIE' },
  { title: 'Repair', body: 'A Gemini agent with four tools and no shell proposes a minimal diff and cites its evidence. Three attempts at most.', tag: 'Gemini', llm: true },
  { title: 'Verify', body: 'An independent rerun sets the level. SIE checks the fix still matches what the prose says.', tag: 'Sandbox · SIE' },
  { title: 'Report', body: 'JSON, Markdown and a static HTML page. A PR opens in a fork only after a person types “yes”.', tag: 'A person' },
];

export default function HowItWorks() {
  const ref = useRef<HTMLElement>(null);
  const grid = useRef<HTMLOListElement>(null);
  const bar = useRef<HTMLSpanElement>(null);
  const counter = useRef<HTMLSpanElement>(null);

  // Scroll: the record moves through the stages; each one lights up as the grid scrolls past.
  useGSAP(
    () => {
      const steps = gsap.utils.toArray<HTMLElement>('.step');
      const setBar = gsap.quickSetter(bar.current, 'scaleX');
      let shown = -1;
      const show = (p: number) => {
        setBar(p);
        const idx = Math.min(steps.length - 1, Math.floor(p * steps.length));
        // Restyle the grid only when the stage changes, not on every scroll event.
        if (idx === shown) return;
        shown = idx;
        steps.forEach((s, i) => {
          s.dataset.state = i < idx ? 'done' : i === idx ? 'current' : 'todo';
        });
        if (counter.current) counter.current.textContent = String(idx + 1).padStart(2, '0');
      };
      if (prefersReducedMotion()) {
        show(1);
        steps.forEach((s) => (s.dataset.state = 'done'));
        return;
      }
      show(0);
      ScrollTrigger.create({
        trigger: grid.current,
        start: 'top 72%',
        end: 'bottom 55%',
        onUpdate: (st) => show(st.progress),
      });
    },
    { scope: ref },
  );

  return (
    <section ref={ref} id="how" className="sec" aria-labelledby="how-h">
      <Label>How it works</Label>
      <Head id="how-h" title="From Page To Pull Request">
        One record per snippet moves through eight stages. Rules and small models handle every snippet. The repair agent only sees what triage confirmed as a doc bug.
      </Head>

      <div className="mb-3 flex items-center gap-4" aria-hidden="true">
        <span className="mono-s hidden sm:inline">One record, eight stages</span>
        <span className="relative h-px flex-1 bg-line">
          <span ref={bar} className="absolute inset-0 origin-left bg-blue" style={{ transform: 'scaleX(0)' }} />
        </span>
        <span className="mono-s">
          Stage <span ref={counter} className="text-blue">01</span> / 08
        </span>
      </div>

      <ol ref={grid} className="cells sm:grid-cols-2 xl:grid-cols-4">
        {STEPS.map((s, i) => (
          <li key={s.title} className={`step${s.llm ? ' step--llm' : ''}`}>
            <span className="n">{String(i + 1).padStart(2, '0')}</span>
            <h3>{s.title}</h3>
            <p>{s.body}</p>
            {s.branch && (
              <ul className="branch">
                {s.branch.map((b) => (
                  <li key={b}>{b}</li>
                ))}
              </ul>
            )}
            <span className="tag">{s.tag}</span>
          </li>
        ))}
      </ol>
    </section>
  );
}
