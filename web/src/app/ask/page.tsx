import { Suspense } from "react";
import { AskView } from "@/components/AskView";

export default function AskPage() {
  return (
    <Suspense fallback={<p className="mut">Loading…</p>}>
      <AskView />
    </Suspense>
  );
}
