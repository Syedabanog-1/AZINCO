import { Badge } from "@/components/ui";
import { letterBlocks, shortHash } from "@/lib/engagement/api";

/**
 * The engagement letter exactly as the API stored it, laid out for reading. The text is shown,
 * not rewritten; its SHA-256 identifies the version the client accepts (ADR-0025).
 */
export function LetterView({ text, sha256 }: { text: string; sha256: string }) {
  const blocks = letterBlocks(text);
  return (
    <article
      aria-label="Engagement letter"
      className="max-h-[38rem] overflow-y-auto rounded-md border border-line bg-paper px-6 py-5 text-[15px] leading-relaxed"
    >
      {blocks.map((b, i) => {
        switch (b.kind) {
          case "title":
            return (
              <h3 key={i} className="text-2xl">
                {b.text}
              </h3>
            );
          case "draft":
            return (
              <p key={i} className="mt-3 rounded-md bg-warn-tint px-3 py-2 text-sm font-medium text-warn">
                {b.text}
              </p>
            );
          case "meta":
            return (
              <p key={i} className="mt-1 text-sm text-ink-soft first-of-type:mt-3">
                {b.text}
              </p>
            );
          case "heading":
            return (
              <h4 key={i} className="mt-6 font-sans text-base font-semibold tracking-normal">
                {b.text}
              </h4>
            );
          case "list":
            return (
              <ul key={i} className="mt-2 list-disc space-y-1 pl-6">
                {b.items.map((item) => (
                  <li key={item}>{item}</li>
                ))}
              </ul>
            );
          case "rule":
            return <hr key={i} className="my-5 border-line" />;
          default:
            return (
              <p key={i} className="mt-2">
                {b.text}
              </p>
            );
        }
      })}
      <p className="mt-5 flex flex-wrap items-center gap-2 text-xs text-ink-faint">
        <Badge>Letter fingerprint</Badge>
        <span className="font-mono" title={sha256}>
          SHA-256 {shortHash(sha256)}…
        </span>
      </p>
    </article>
  );
}
