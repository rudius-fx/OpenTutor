import { describe, expect, it, vi, beforeEach } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { LocaleProvider } from "@/lib/i18n-context";
import { DashboardEmptyState } from "@/app/_components/dashboard-spaces";
import { MountedSetsDrawer } from "./mounted-sets-drawer";
import { SectionMappingModal } from "./section-mapping-modal";
import type { MountedProblemSetItem, ProblemSetSummary } from "@/lib/api";

const mockListProblemSets = vi.fn();
const mockListCourseProblemSets = vi.fn();
const mockMountProblemSetToCourse = vi.fn();
const mockUnmountProblemSetFromCourse = vi.fn();
const mockForkCourseProblemSet = vi.fn();
const mockInitCourseChaptersFromProblemSet = vi.fn();
const mockMapProblemSetSectionsToCourseChapters = vi.fn();

vi.mock("sonner", () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

vi.mock("@/lib/api", async () => {
  const actual = await vi.importActual<typeof import("@/lib/api")>("@/lib/api");
  return {
    ...actual,
    listProblemSets: (...args: unknown[]) => mockListProblemSets(...args),
    listCourseProblemSets: (...args: unknown[]) => mockListCourseProblemSets(...args),
    mountProblemSetToCourse: (...args: unknown[]) => mockMountProblemSetToCourse(...args),
    unmountProblemSetFromCourse: (...args: unknown[]) => mockUnmountProblemSetFromCourse(...args),
    forkCourseProblemSet: (...args: unknown[]) => mockForkCourseProblemSet(...args),
    initCourseChaptersFromProblemSet: (...args: unknown[]) => mockInitCourseChaptersFromProblemSet(...args),
    mapProblemSetSectionsToCourseChapters: (...args: unknown[]) =>
      mockMapProblemSetSectionsToCourseChapters(...args),
  };
});

const sampleFeatured: ProblemSetSummary[] = [
  {
    id: "ps-feat-1",
    owner_id: "u-admin",
    owner_name: "Admin",
    title: "计算机网络 408 精选真题",
    description: "涵盖历年高频考点",
    organization_mode: "past_papers",
    visibility: "guest_public",
    is_featured: true,
    is_course_default: false,
    tags: ["408"],
    problem_count: 88,
    chapter_count: 0,
    paper_count: 4,
    mounted_course_count: 2,
    include_in_today_queue: false,
    user_answered_count: 0,
    user_wrong_count: 0,
    can_edit: false,
    can_moderate: false,
    created_at: "2026-12-22T00:00:00Z",
    updated_at: "2026-12-22T00:00:00Z",
  },
];

const sampleMounted: MountedProblemSetItem[] = [
  {
    mount_id: "m-1",
    problem_set_id: "ps-ext-1",
    title: "数据结构练习册",
    description: null,
    organization_mode: "workbook",
    visibility: "internal_public",
    is_default: false,
    sort_order: 1,
    is_owner: false,
    can_edit: false,
    owner_name: "Teacher",
    is_unavailable: false,
    active_problem_count: 20,
    hidden_problem_count: 1,
    mapped_problem_count: 10,
    section_count: 1,
    chapter_section_count: 1,
    paper_section_count: 0,
    sections: [
      {
        id: "sec-ch1",
        title: "第1章 线性表",
        description: null,
        section_type: "chapter",
        parent_id: null,
        order_index: 0,
        problem_count: 20,
        mapped_content_node_id: null,
      },
    ],
    mounted_at: "2026-12-22T00:00:00Z",
  },
];

describe("v0.45.0 P9 Light-User Home, MountedSetsDrawer & SectionMappingModal", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockListProblemSets.mockResolvedValue({ items: sampleFeatured, total: 1 });
    mockListCourseProblemSets.mockResolvedValue(sampleMounted);
  });

  it("renders P9 light-user Home empty state with featured workshop sets and dual CTAs", () => {
    const onNavigate = vi.fn();
    render(
      <LocaleProvider>
        <DashboardEmptyState
          featuredSets={sampleFeatured}
          t={(k) => k}
          tf={(k, vars) => `${k}:${JSON.stringify(vars)}`}
          onNavigate={onNavigate}
        />
      </LocaleProvider>,
    );

    expect(screen.getByText("计算机网络 408 精选真题")).toBeInTheDocument();
    fireEvent.click(screen.getByText("home.createFirstCourse"));
    expect(onNavigate).toHaveBeenCalledWith("/new");
    fireEvent.click(screen.getByText("计算机网络 408 精选真题"));
    expect(onNavigate).toHaveBeenCalledWith("/sets/ps-feat-1");
  });

  it("renders MountedSetsDrawer and triggers Fork and Mount actions", async () => {
    mockForkCourseProblemSet.mockResolvedValue({
      problem_set_id: "ps-fork-1",
      title: "数据结构练习册 (副本)",
      organization_mode: "workbook",
      visibility: "private",
      source_problem_set_id: "ps-ext-1",
      copied_sections: 1,
      copied_problems: 20,
      migrated_bindings: 20,
      replaced_old_mount: true,
      mount: null,
    });
    mockMountProblemSetToCourse.mockResolvedValue(sampleMounted[0]);
    const onRefresh = vi.fn();
    const onOpenSectionMapping = vi.fn();

    render(
      <LocaleProvider>
        <MountedSetsDrawer
          open={true}
          courseId="c-1"
          mountedSets={sampleMounted}
          onClose={vi.fn()}
          onRefresh={onRefresh}
          onOpenSectionMapping={onOpenSectionMapping}
        />
      </LocaleProvider>,
    );

    expect(screen.getByText("数据结构练习册")).toBeInTheDocument();

    fireEvent.click(screen.getByTestId("mounted-set-map-btn-ps-ext-1"));
    expect(onOpenSectionMapping).toHaveBeenCalledWith(sampleMounted[0]);

    fireEvent.click(screen.getByTestId("mounted-set-fork-btn-ps-ext-1"));
    await waitFor(() => {
      expect(mockForkCourseProblemSet).toHaveBeenCalledWith("c-1", "ps-ext-1", { replace_mount: true });
    });

    // 切换到工坊浏览页并挂载精选集
    fireEvent.click(screen.getByTestId("mounted-sets-tab-browse"));
    await waitFor(() => expect(screen.getByText("计算机网络 408 精选真题")).toBeInTheDocument());
    fireEvent.click(screen.getByTestId("mount-set-btn-ps-feat-1"));
    await waitFor(() => {
      expect(mockMountProblemSetToCourse).toHaveBeenCalledWith("c-1", "ps-feat-1");
    });
  });

  it("supports init-chapters and manual section mapping in SectionMappingModal", async () => {
    mockInitCourseChaptersFromProblemSet.mockResolvedValue({
      problem_set_id: "ps-ext-1",
      created_nodes: 1,
      reused_nodes: 0,
      mapped_problems: 20,
    });
    mockMapProblemSetSectionsToCourseChapters.mockResolvedValue({
      problem_set_id: "ps-ext-1",
      section_count: 1,
      updated_count: 20,
    });
    const onApplied = vi.fn();

    render(
      <LocaleProvider>
        <SectionMappingModal
          open={true}
          courseId="c-1"
          mountedSet={sampleMounted[0]}
          contentTree={[
            {
              id: "node-1",
              title: "课程第一章",
              type: "chapter",
              content: null,
              source_type: "manual",
              level: 1,
              order_index: 0,
              children: [],
            },
          ]}
          onOpenChange={vi.fn()}
          onApplied={onApplied}
        />
      </LocaleProvider>,
    );

    fireEvent.click(screen.getByTestId("init-chapters-from-set-btn"));
    await waitFor(() => {
      expect(mockInitCourseChaptersFromProblemSet).toHaveBeenCalledWith("c-1", "ps-ext-1");
    });

    fireEvent.change(screen.getByLabelText("第1章 线性表"), {
      target: { value: "node-1" },
    });
    fireEvent.click(screen.getByTestId("save-section-mappings-btn"));
    await waitFor(() => {
      expect(mockMapProblemSetSectionsToCourseChapters).toHaveBeenCalledWith("c-1", "ps-ext-1", {
        mappings: [{ section_id: "sec-ch1", content_node_id: "node-1" }],
        overwrite_existing: true,
      });
    });
  });
});
