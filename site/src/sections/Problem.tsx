import { useEffect, useRef } from 'react';
import { CircleCheck, Funnel, Layers, MessageSquareWarning } from 'lucide-react';
import { Label, NumberedList, Split } from '../components/ui';
import { WaffleChart, WaffleLegend, useWaffleFocus } from '../components/Waffle';
import { gsap, prefersReducedMotion, useGSAP } from '../lib/motion';

const ICON = { size: 15, strokeWidth: 1.5 } as const;

const MARKS = [
  ['AWS CLI', '1.46.3'],
  ['AWS CLI', '2.43.2'],
  ['Moto', 'emulator'],
  ['Docker', 'sandbox'],
  ['Superlinked SIE', 'small models'],
  ['Gemini', 'repair'],
] as const;

function Marks({ hidden }: { hidden?: boolean }) {
  return (
    <ul aria-hidden={hidden || undefined}>
      {MARKS.map(([name, sub]) => (
        <li key={name + sub} className="inline-flex items-baseline gap-2 text-[clamp(18px,1.7vw,22px)] font-semibold tracking-[-0.035em] whitespace-nowrap">
          {name}
          <small className="font-mono text-[11px] font-medium tracking-[0.02em] text-ink-3">{sub}</small>
        </li>
      ))}
    </ul>
  );
}

export function RunsAgainst() {
  const marquee = useRef<HTMLDivElement>(null);

  // The marks loop only while they are on screen, so the page goes idle once they scroll away.
  useEffect(() => {
    const el = marquee.current;
    if (!el) return;
    const io = new IntersectionObserver(([e]) => el.toggleAttribute('data-run', e.isIntersecting));
    io.observe(el);
    return () => io.disconnect();
  }, []);

  return (
    <section className="sec py-9" aria-label="What it runs against">
      <Label className="mx-auto mb-6">Runs against</Label>
      <div ref={marquee} className="marquee" data-reveal>
        <div className="marquee__track">
          <Marks />
          <Marks hidden />
        </div>
      </div>
    </section>
  );
}

export default function Problem() {
  const ref = useRef<HTMLElement>(null);
  const { pinned, setPinned, setPreview, focus } = useWaffleFocus();

  // Scroll: the two headline numbers count up once they come into view.
  useGSAP(
    () => {
      if (prefersReducedMotion()) return;
      gsap.utils.toArray<HTMLElement>('[data-count]').forEach((el) => {
        const to = Number(el.dataset.count);
        const pre = el.dataset.prefix ?? '';
        const suf = el.dataset.suffix ?? '';
        const o = { v: 0 };
        el.textContent = `${pre}0${suf}`;
        gsap.to(o, {
          v: to,
          duration: 1.4,
          ease: 'power2.out',
          scrollTrigger: { trigger: el, start: 'top 88%', once: true },
          onUpdate: () => {
            el.textContent = `${pre}${Math.round(o.v)}${suf}`;
          },
        });
      });
    },
    { scope: ref },
  );

  return (
    <section ref={ref} id="problem" className="sec" aria-labelledby="problem-h">
      <Label tone="o">The problem</Label>
      <Split>
        <div>
          <h2 className="h2" id="problem-h" data-reveal>
            Docs Rot Quietly
          </h2>
          <p className="p mt-[18px]" data-reveal>
            Code in tutorials, labs and eBooks breaks when the tools under it change. The fix is rarely hard. Finding it, and proving it works, is the slow part.
          </p>
        </div>
        <NumberedList
          items={[
            { title: "Tools Move, Docs Don't", body: 'CLIs and SDKs ship new versions every few months. The commands in the docs stay as they were written.', icon: <Layers {...ICON} /> },
            { title: 'Readers Find It First', body: 'Authors usually learn a snippet broke when a reader complains, then rerun commands and dig through changelogs by hand.', icon: <MessageSquareWarning {...ICON} /> },
            { title: "Most Failures Aren't Doc Bugs", body: 'In our pilot, 65 of 73 failures came from missing files, placeholders or the environment. “Fixing” those would break correct docs.', icon: <Funnel {...ICON} /> },
            { title: 'A Fix Nobody Ran Is A Guess', body: 'A reviewer needs to see the patched command pass, not a model saying it should.', icon: <CircleCheck {...ICON} /> },
          ]}
        />
      </Split>

      <div className="cells mt-[clamp(40px,6vw,72px)] lg:grid-cols-[minmax(0,7fr)_minmax(0,5fr)]">
        <div className="flex flex-col gap-5 p-[clamp(20px,2.6vw,32px)]">
          <p className="mono-s">800 of 7,049 example commands in aws/aws-cli · one square each · networking off</p>
          <WaffleChart focus={focus} />
        </div>
        <div className="flex flex-col gap-6 p-[clamp(20px,2.6vw,32px)]">
          <div className="grid grid-cols-2 gap-5">
            <div>
              <span className="block text-[clamp(40px,4vw,56px)] font-medium leading-[.95] tracking-[-0.05em] text-orange" data-count="70" data-prefix="≈">
                ≈70
              </span>
              <p className="mt-2 text-[13.5px] leading-[1.45] text-ink-2">broken commands across all 7,049 examples (95% interval: 36 to 138)</p>
            </div>
            <div>
              <span className="block text-[clamp(40px,4vw,56px)] font-medium leading-[.95] tracking-[-0.05em] text-blue" data-count="8" data-suffix=" of 9">
                8 of 9
              </span>
              <p className="mt-2 text-[13.5px] leading-[1.45] text-ink-2">failures are not doc bugs, so triage comes before repair</p>
            </div>
          </div>
          <WaffleLegend pinned={pinned} onPin={setPinned} onPreview={setPreview} />
        </div>
      </div>
    </section>
  );
}
