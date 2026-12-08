"use client";

import { useState } from "react";
import { Trash2 } from "lucide-react";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from "@/components/ui/dialog";
import { deleteCourse } from "@/lib/api";
import { ttlCache } from "@/lib/cache";
import { getSpaceLayoutStorageKey } from "@/lib/block-system/layout-storage";
import { useT } from "@/lib/i18n-context";
import { useCourseStore } from "@/store/course";

/** Cache key the dashboard uses for the course list (see store/course.ts). */
const COURSES_CACHE_KEY = "courses:overview";

interface DeleteCourseDialogProps {
  courseId: string;
  courseName: string;
}

/**
 * Deleting a course cascades: content tree, practice problems, results, review
 * schedule and flashcard assets all go with it, and none of it can be restored
 * from the UI. The confirm button therefore stays disabled until the user types
 * the course name, and the dialog spells out what disappears.
 */
export function DeleteCourseDialog({ courseId, courseName }: DeleteCourseDialogProps) {
  const t = useT();
  const router = useRouter();
  const [open, setOpen] = useState(false);
  const [typed, setTyped] = useState("");
  const [deleting, setDeleting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const matches = typed.trim() === courseName.trim() && courseName.trim().length > 0;

  const reset = () => {
    setTyped("");
    setError(null);
    setDeleting(false);
  };

  const handleOpenChange = (next: boolean) => {
    if (deleting) return;
    setOpen(next);
    if (!next) reset();
  };

  const handleDelete = async () => {
    if (!matches || deleting) return;
    setDeleting(true);
    setError(null);
    try {
      await deleteCourse(courseId);
      // The dashboard serves the list from this cache for a minute; without
      // invalidating it the deleted course reappears for a while.
      ttlCache.invalidate(COURSES_CACHE_KEY);
      try {
        window.localStorage.removeItem(getSpaceLayoutStorageKey(courseId));
      } catch {
        /* storage disabled — nothing to clear */
      }
      useCourseStore.setState((state) => ({
        courses: state.courses.filter((course) => course.id !== courseId),
        activeCourse: state.activeCourse?.id === courseId ? null : state.activeCourse,
      }));
      setOpen(false);
      reset();
      router.push("/");
    } catch (err) {
      setError(err instanceof Error ? err.message : t("course.deleteFailed"));
      setDeleting(false);
    }
  };

  return (
    <>
      <Button
        variant="outline"
        className="border-destructive/40 text-destructive hover:bg-destructive/10 hover:text-destructive"
        data-testid="course-delete-open"
        onClick={() => setOpen(true)}
      >
        <Trash2 className="size-4" />
        {t("course.deleteAction")}
      </Button>

      <Dialog open={open} onOpenChange={handleOpenChange}>
        <DialogContent>
          <DialogHeader>
            <DialogTitle>{t("course.deleteTitle")}</DialogTitle>
            <DialogDescription>
              {t("course.deleteDescription").replace("{name}", courseName)}
            </DialogDescription>
          </DialogHeader>

          <ul className="list-disc space-y-1 pl-5 text-xs text-muted-foreground">
            <li>{t("course.deleteScopeContent")}</li>
            <li>{t("course.deleteScopeProblems")}</li>
            <li>{t("course.deleteScopeReviews")}</li>
            <li>{t("course.deleteScopeCards")}</li>
          </ul>

          <label className="block text-xs text-muted-foreground" htmlFor="delete-course-confirm">
            {t("course.deleteConfirmLabel").replace("{name}", courseName)}
          </label>
          <input
            id="delete-course-confirm"
            data-testid="course-delete-input"
            className="w-full rounded-lg border border-border bg-background px-3 py-2 text-sm text-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
            value={typed}
            onChange={(event) => setTyped(event.target.value)}
            autoComplete="off"
            disabled={deleting}
          />

          {error && (
            <p role="alert" className="text-xs text-destructive">
              {error}
            </p>
          )}

          <DialogFooter>
            <Button
              variant="outline"
              data-testid="course-delete-cancel"
              onClick={() => handleOpenChange(false)}
              disabled={deleting}
            >
              {t("general.cancel")}
            </Button>
            <Button
              variant="destructive"
              data-testid="course-delete-confirm"
              onClick={() => void handleDelete()}
              disabled={!matches || deleting}
            >
              {deleting ? t("course.deleting") : t("course.deleteConfirmAction")}
            </Button>
          </DialogFooter>
        </DialogContent>
      </Dialog>
    </>
  );
}
