import { Head } from '../components/ui';

const ROWS: { job: string; model: string[]; on: string; llm?: boolean }[] = [
  { job: 'Triage what the rules leave undecided', model: ['knowledgator/gliclass-instruct-large-v1.0'], on: 'SIE Classify' },
  { job: 'Probability the doc is wrong; does a fix still match the prose', model: ['fastino/GLiNER2.5-Decide'], on: 'SIE Decide' },
  { job: 'Evidence index, dense and sparse', model: ['BAAI/bge-m3', 'prithivida/Splade_PP_en_v2'], on: 'SIE' },
  { job: 'Evidence ranking', model: ['Qwen/Qwen3-Reranker-4B'], on: 'SIE' },
  { job: 'Screen doc text for planted instructions', model: ['Qwen/Qwen3Guard-Gen-4B'], on: 'SIE Guard' },
  { job: 'PDF to Markdown', model: ['docling'], on: 'SIE' },
  { job: 'Repair, only for confirmed doc bugs', model: ['Gemini Flash'], on: 'Gemini API', llm: true },
  { job: 'Run each snippet', model: ['AWS CLI 1.46.3', '2.43.2', 'Moto'], on: 'Local Docker' },
];

export default function Models() {
  return (
    <section id="models" className="sec" aria-labelledby="models-h">
      <Head id="models-h" title="Small Models Around One Agent" label="Models">
        Small models on the Superlinked Inference Engine (SIE) do the work on every snippet. Gemini only sees confirmed doc bugs.
      </Head>
      <div className="panel px-[clamp(18px,2.6vw,32px)] py-[clamp(16px,2.2vw,26px)]" data-reveal>
      <table className="mtable">
        <thead>
          <tr>
            <th scope="col">Job</th>
            <th scope="col">Model</th>
            <th scope="col">Runs on</th>
          </tr>
        </thead>
        <tbody>
          {ROWS.map((r) => (
            <tr key={r.job} className={r.llm ? 'is-llm' : undefined}>
              <td>{r.job}</td>
              <td>
                {r.model.map((m, i) => (
                  <span key={m}>
                    {i > 0 && ' · '}
                    <code>{m}</code>
                  </span>
                ))}
              </td>
              <td>{r.on}</td>
            </tr>
          ))}
        </tbody>
      </table>
      </div>
    </section>
  );
}
