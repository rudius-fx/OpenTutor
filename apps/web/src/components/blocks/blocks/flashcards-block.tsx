"use client";

import { FlashcardView } from "@/components/sections/practice/flashcard-view";
import type { BlockComponentProps } from "@/lib/block-system/registry";

export default function FlashcardsBlock({ courseId, aiActionsEnabled }: BlockComponentProps) {
  return (
    <div role="region" aria-label="Flashcards" className="h-full flex flex-col">
      <FlashcardView
        courseId={courseId}
        aiActionsEnabled={aiActionsEnabled}
      />
    </div>
  );
}
