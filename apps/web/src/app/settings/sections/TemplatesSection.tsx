"use client";

import { useEffect, useState } from "react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { toast } from "sonner";
import { useLocale, useT } from "@/lib/i18n-context";
import { applyTemplate, listTemplates, type LearningTemplate } from "@/lib/api";

const BUILTIN_TEMPLATE_ZH: Record<
  string,
  { name: string; description: string; tags: Record<string, string> }
> = {
  "STEM Student": {
    name: "理工科学习者",
    description:
      "面向数学、物理、计算机与工程类课程，强化公式推导、例题演练与分步解题反馈，兼顾练习与概念巩固。",
    tags: {
      math: "数学",
      physics: "物理",
      cs: "计算机",
      engineering: "工程",
      problem_solving: "解题训练",
      step_by_step: "分步推导",
      stem: "理工科",
      science: "科学",
    },
  },
  "Humanities Scholar": {
    name: "人文社科学者",
    description:
      "面向文学、历史、哲学与社科课程，提供主题串联与因果梳理的深度笔记摘要，并采用启发式对话引导思辨写作。",
    tags: {
      literature: "文学",
      history: "历史",
      philosophy: "哲学",
      arts: "艺术",
      social_science: "社会科学",
      critical_thinking: "批判思维",
      essay: "论文写作",
      analysis: "文本分析",
    },
  },
  "Language Learner": {
    name: "语言学习者",
    description:
      "围绕词汇、语法与阅读理解设计，侧重间隔重复闪卡、例句对话练习与高频回顾，适合外语备考与日常积累。",
    tags: {
      language: "语言学习",
      vocabulary: "词汇积累",
      grammar: "语法",
      reading_comprehension: "阅读理解",
      spaced_repetition: "间隔重复",
      flashcards: "记忆闪卡",
      conversation: "对话练习",
    },
  },
  "Visual Learner": {
    name: "可视化学习者",
    description:
      "突出知识图谱、思维导图与结构化图示，优先以图表与对比表呈现概念联系，帮助建立全局知识网络。",
    tags: {
      visual: "视觉化",
      diagrams: "图表图示",
      mind_maps: "思维导图",
      graphic_organizer: "结构化图解",
      knowledge_graph: "知识图谱",
      charts: "图表梳理",
    },
  },
  "Quick Reviewer": {
    name: "高效考前速览",
    description:
      "面向考前冲刺与快速回顾，优先展示精简要点、高频错题与高密度刷题面板，节省时间直击薄弱考点。",
    tags: {
      exam_prep: "考前冲刺",
      quick_review: "快速回顾",
      concise: "精简要点",
      quiz: "刷题强化",
      cramming: "考前速记",
      summary: "要点速览",
    },
  },
};

const TAG_ZH_FALLBACK: Record<string, string> = {
  spaced_repetition: "间隔重复",
  critical_thinking: "批判思维",
  social_science: "社会科学",
  reading_comprehension: "阅读理解",
  mind_maps: "思维导图",
  graphic_organizer: "结构化图解",
  problem_solving: "解题训练",
  step_by_step: "分步推导",
  exam_prep: "考前冲刺",
  quick_review: "快速回顾",
  knowledge_graph: "知识图谱",
  pronunciation: "发音训练",
  translation: "翻译练习",
  exam: "考试冲刺",
  review: "复习巩固",
  flashcard: "闪卡",
  flashcards: "闪卡",
  chemistry: "化学",
  biology: "生物",
  flowchart: "流程图",
  flowcharts: "流程图",
  memorization: "记忆强化",
  practice: "练习刷题",
  summary: "摘要速览",
  fast: "高效速览",
  concepts: "概念梳理",
  writing: "写作",
  reading: "阅读",
  speaking: "口语",
  listening: "听力",
  quick: "快速回顾",
  cram: "考前突击",
  finals: "期末备考",
  midterm: "期中备考",
  derivation: "公式推导",
  proof: "证明推导",
  algorithm: "算法",
  infographic: "信息图",
  spatial: "空间思维",
};

export function TemplatesSection() {
  const t = useT();
  const { locale } = useLocale();
  const [templates, setTemplates] = useState<LearningTemplate[]>([]);
  const [applying, setApplying] = useState<string | null>(null);

  useEffect(() => {
    void loadTemplates();
  }, []);

  async function loadTemplates(): Promise<void> {
    try {
      const data = await listTemplates();
      setTemplates(data);
    } catch {
      // Templates may not be seeded yet
    }
  }

  async function handleApplyTemplate(templateId: string): Promise<void> {
    setApplying(templateId);
    try {
      await applyTemplate(templateId);
      toast.success(t("settings.templateApplied"));
    } catch {
      toast.error(t("settings.templateApplyFailed"));
    } finally {
      setApplying(null);
    }
  }

  return (
    <section>
      <h2 className="font-medium text-foreground mb-3">
        {t("settings.templates")}
      </h2>
      <p className="text-sm text-muted-foreground mb-4">
        {t("settings.templatesDescription")}
      </p>
      <div className="grid gap-3">
        {templates.map((template) => {
          const zhEntry = locale === "zh" ? BUILTIN_TEMPLATE_ZH[template.name] : undefined;
          const displayName = zhEntry?.name ?? template.name;
          const displayDesc = zhEntry?.description ?? template.description;
          const formatTag = (tag: string) => {
            if (locale === "zh") {
              return zhEntry?.tags[tag] ?? TAG_ZH_FALLBACK[tag] ?? tag.replace(/_/g, " ");
            }
            return tag.replace(/_/g, " ");
          };
          return (
          <div
            key={template.id}
            className="border border-border rounded-lg p-4 flex items-start justify-between gap-3"
          >
            <div className="flex-1 min-w-0">
              <div className="flex items-center gap-2 mb-1">
                <span className="font-medium text-sm text-foreground">
                  {displayName}
                </span>
                {template.is_builtin && (
                  <Badge variant="secondary" className="text-xs">
                    {t("settings.builtin")}
                  </Badge>
                )}
              </div>
              <p className="text-xs text-muted-foreground mb-2">
                {displayDesc}
              </p>
              <div className="flex flex-wrap gap-1">
                {template.tags?.map((tag: string) => (
                  <Badge key={tag} variant="outline" className="text-xs text-muted-foreground">
                    {formatTag(tag)}
                  </Badge>
                ))}
              </div>
            </div>
            <Button
              size="sm"
              variant="outline"
              onClick={() => handleApplyTemplate(template.id)}
              disabled={applying === template.id}
              className="shrink-0"
            >
              {applying === template.id
                ? t("settings.applying")
                : t("settings.apply")}
            </Button>
          </div>
          );
        })}
        {templates.length === 0 && (
          <p className="text-sm text-muted-foreground py-4 text-center">
            {t("settings.templatesEmpty")}
          </p>
        )}
      </div>
    </section>
  );
}
