import { useCallback, useRef, useState } from "react";

const SWIPE_THRESHOLD = 80;
const AXIS_LOCK_PX = 10;

interface SwipeGestureOptions {
  enabled: boolean;
  onSwipeRight: () => void;
  onSwipeLeft: () => void;
}

function isInsideHorizontallyScrollablePre(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  const pre = target.closest("pre");
  return Boolean(pre && pre.scrollWidth > pre.clientWidth);
}

export function useSwipeGesture({ enabled, onSwipeRight, onSwipeLeft }: SwipeGestureOptions) {
  const swipeState = useRef<{
    startX: number;
    startY: number;
    currentX: number;
    lockedAxis: "x" | "y" | null;
    captured: boolean;
  } | null>(null);
  const [swipeOffset, setSwipeOffset] = useState(0);

  const handlePointerDown = useCallback(
    (e: React.PointerEvent) => {
      if (!enabled) return;
      // 起点位于横向可滚动代码块内时放行原生滚动，避免看代码左右滑误触发评分
      if (isInsideHorizontallyScrollablePre(e.target)) return;
      swipeState.current = {
        startX: e.clientX,
        startY: e.clientY,
        currentX: e.clientX,
        lockedAxis: null,
        captured: false,
      };
    },
    [enabled],
  );

  const handlePointerMove = useCallback((e: React.PointerEvent) => {
    const st = swipeState.current;
    if (!st) return;
    const dx = e.clientX - st.startX;
    const dy = e.clientY - st.startY;

    if (st.lockedAxis === null) {
      if (Math.abs(dx) < AXIS_LOCK_PX && Math.abs(dy) < AXIS_LOCK_PX) {
        return;
      }
      if (Math.abs(dy) >= Math.abs(dx)) {
        // 纵向滚动优先，彻底放行原生滚屏
        st.lockedAxis = "y";
        return;
      }
      st.lockedAxis = "x";
      if (!st.captured && typeof (e.currentTarget as HTMLElement).setPointerCapture === "function") {
        try {
          (e.currentTarget as HTMLElement).setPointerCapture(e.pointerId);
          st.captured = true;
        } catch {
          // 忽略非活跃指针异常
        }
      }
    }

    if (st.lockedAxis !== "x") return;
    st.currentX = e.clientX;
    setSwipeOffset(dx);
  }, []);

  const resetSwipe = useCallback(() => {
    swipeState.current = null;
    setSwipeOffset(0);
  }, []);

  const handlePointerUp = useCallback(() => {
    const st = swipeState.current;
    if (!st) return;
    const dx = st.lockedAxis === "x" ? st.currentX - st.startX : 0;
    swipeState.current = null;
    setSwipeOffset(0);
    if (dx > SWIPE_THRESHOLD) {
      onSwipeRight();
    } else if (dx < -SWIPE_THRESHOLD) {
      onSwipeLeft();
    }
  }, [onSwipeRight, onSwipeLeft]);

  const swipeStyle = swipeOffset
    ? {
        transform: `translateX(${swipeOffset}px) rotate(${swipeOffset * 0.05}deg)`,
        transition: "none" as const,
      }
    : { transition: "transform 0.3s ease" as const };

  return {
    swipeOffset,
    swipeStyle,
    handlers: {
      onPointerDown: handlePointerDown,
      onPointerMove: handlePointerMove,
      onPointerUp: handlePointerUp,
      onPointerCancel: resetSwipe,
    },
  };
}
