import { create } from "zustand";

interface UiOverlayState {
  drawerOpenCount: number;
  batchDockVisible: boolean;
  openDrawer: () => void;
  closeDrawer: () => void;
  setBatchDockVisible: (visible: boolean) => void;
}

/**
 * 全局轻量浮层协调状态（v0.47.0）：
 * 避免 CourseSubpageShell 右下角 ChatFab（z-50）遮挡详情抽屉与吸底批量操作 Dock。
 */
export const useUiOverlayStore = create<UiOverlayState>((set) => ({
  drawerOpenCount: 0,
  batchDockVisible: false,
  openDrawer: () => set((s) => ({ drawerOpenCount: s.drawerOpenCount + 1 })),
  closeDrawer: () => set((s) => ({ drawerOpenCount: Math.max(0, s.drawerOpenCount - 1) })),
  setBatchDockVisible: (visible) => set({ batchDockVisible: visible }),
}));
