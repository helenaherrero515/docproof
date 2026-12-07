import type { ReactNode } from 'react';

/** Section label: a small square and a mono caption, as in the frame's blueprint style. */
export function Label({
  children,
  tone = 'b',
  className = 'mb-[clamp(28px,4vw,48px)]',
  reveal = true,
}: {
  children: ReactNode;
  tone?: 'b' | 'o' | 'k';
  className?: string;
  /** Off when a parent already rises in, so the label doesn't rise twice. */
  reveal?: boolean;
}) {
  const toneClass = tone === 'o' ? 'label--o' : tone === 'k' ? 'label--k' : '';
  return (
    <p className={`label ${toneClass} ${className}`} data-reveal={reveal || undefined}>
      {children}
    </p>
  );
}

/** A centred section head: the label, the heading and a short paragraph under it. */
export function Head({
  id,
  title,
  label,
  tone,
  children,
}: {
  id: string;
  title: string;
  label: string;
  tone?: 'b' | 'o' | 'k';
  children: ReactNode;
}) {
  return (
    <div className="head">
      <Label tone={tone} className="mb-6">
        {label}
      </Label>
      <h2 className="h2" id={id} data-reveal>
        {title}
      </h2>
      <p className="p" data-reveal>
        {children}
      </p>
    </div>
  );
}

/** Two columns: a narrow intro and a wider list. */
export function Split({ children }: { children: ReactNode }) {
  return <div className="grid gap-10 lg:grid-cols-[minmax(0,5fr)_minmax(0,7fr)] lg:gap-[72px]">{children}</div>;
}

export interface NumberedItem {
  title: ReactNode;
  body: ReactNode;
  icon: ReactNode;
}

export function NumberedList({ items }: { items: NumberedItem[] }) {
  return (
    <ol className="nlist">
      {items.map((it, i) => (
        <li key={i} data-reveal>
          <span className="n">{String(i + 1).padStart(2, '0')}</span>
          <div>
            <h3>{it.title}</h3>
            <p>{it.body}</p>
          </div>
          <span className="ico" aria-hidden="true">
            {it.icon}
          </span>
        </li>
      ))}
    </ol>
  );
}

export function Mark({ className = '' }: { className?: string }) {
  return (
    <svg viewBox="0 0 28 24" className={className} aria-hidden="true" fill="currentColor">
      <rect x="0" y="2" width="22" height="4" rx="2" />
      <rect x="0" y="10" width="4" height="4" rx="1" />
      <rect x="7" y="10" width="21" height="4" rx="2" />
      <rect x="0" y="18" width="15" height="4" rx="2" />
    </svg>
  );
}
