import { Suspense } from "react";
import { QuestionQueuePanel } from "@/components/QuestionQueuePanel";

export default function QueuePage() {
  return (
    <Suspense fallback={<p className="mut">Loading…</p>}>
      <QuestionQueuePanel />
    </Suspense>
  );
}
