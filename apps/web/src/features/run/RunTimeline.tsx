import { answerText, type TimelineItem, type TimelineState } from "./timeline.ts";

type RunTimelineProps = { state: TimelineState };

function itemText(item: TimelineItem): string {
  switch (item.kind) {
    case "state":
      return item.state;
    case "error":
      return item.message;
    case "tool":
      return `${item.tool} ${item.status}${item.summary ? ` — ${item.summary}` : ""}`;
  }
}

// Identical citations are legitimate, so a repeat gets an occurrence suffix to stay a unique key.
function keyed(citations: TimelineState["citations"]) {
  const seen = new Map<string, number>();
  return citations.map((citation) => {
    const base = `${citation.file}:${citation.snippet}`;
    const count = seen.get(base) ?? 0;
    seen.set(base, count + 1);
    return { key: `${base}#${count}`, citation };
  });
}

export function RunTimeline({ state }: RunTimelineProps) {
  const text = answerText(state);
  return (
    <div className="grid gap-4">
      <ol aria-label="Run timeline" className="grid gap-2">
        {state.items.map((item) => (
          <li key={item.seq}>{itemText(item)}</li>
        ))}
      </ol>
      <section aria-label="Answer">
        {text !== "" && <p className="whitespace-pre-wrap">{text}</p>}
      </section>
      <ul aria-label="Sources" className="grid gap-2">
        {keyed(state.citations).map(({ key, citation }) => (
          <li key={key}>
            <span>{citation.file}</span>
            <p className="whitespace-pre-wrap">{citation.snippet}</p>
          </li>
        ))}
      </ul>
    </div>
  );
}
