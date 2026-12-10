/**
 * 纯 TS UI 通知事件总线。
 *
 * 允许底层 Store（如 chat / chat-stream）向 UI 壳层发出提示事件，
 * 而不反向依赖 sonner 或任何 React 组件。
 */

import type { BlockUpdateOp } from "@/lib/api";

export type UiEvent =
  | { type: "warning"; message: string }
  | {
      type: "adaptation";
      explanation: string;
      operations: BlockUpdateOp[];
      onUndo?: () => void;
      interventionIds?: Record<string, string>;
    };

type UiEventListener = (event: UiEvent) => void;

const listeners = new Set<UiEventListener>();

/** 订阅 UI 通知事件，返回取消订阅函数（兼容 React StrictMode 双次挂载）。 */
export function subscribeUiEvents(listener: UiEventListener): () => void {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
}

export function emitWarningToast(message: string): void {
  for (const listener of listeners) {
    listener({ type: "warning", message });
  }
}

export function emitAdaptationToast(
  explanation: string,
  operations: BlockUpdateOp[],
  onUndo?: () => void,
  interventionIds?: Record<string, string>,
): void {
  for (const listener of listeners) {
    listener({
      type: "adaptation",
      explanation,
      operations,
      onUndo,
      interventionIds,
    });
  }
}
