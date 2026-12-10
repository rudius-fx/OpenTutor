"use client";

import { CourseSubpageShell } from "@/components/shell/course-subpage-shell";
import { GraphView } from "@/components/sections/analytics/graph-view";

export default function GraphPage() {
  return (
    <CourseSubpageShell fallbackTitle="Knowledge Graph" logTag="Graph">
      {({ courseId }) => (
        <div className="h-[calc(100vh-8rem)]">
          <GraphView courseId={courseId} />
        </div>
      )}
    </CourseSubpageShell>
  );
}
