"""课程挂载题目集管理、一键 Fork 与练习册章节映射路由（v0.45.0）。"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from schemas.problem_set import (
    CourseProblemSetForkRequest,
    CourseProblemSetMountRequest,
    CourseProblemSetReorderRequest,
    CourseSectionMappingRequest,
)
from services.auth.dependency import get_current_user
from services.problem_sets.mounting import (
    fork_problem_set,
    init_course_chapters_from_problem_set,
    list_course_mounted_problem_sets,
    map_problem_set_sections_to_course_chapters,
    mount_problem_set_to_course,
    reorder_course_problem_sets,
    unmount_problem_set_from_course,
)

router = APIRouter()


@router.get(
    "/{course_id}/problem-sets",
    summary="列出课程已挂载题目集",
    description="返回课程默认题目集及全部外部挂载题目集（含可用性、题数、映射进度与分组摘要）。",
)
async def get_course_problem_sets(
    course_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    return await list_course_mounted_problem_sets(db, course_id=course_id, user=user)


@router.post(
    "/{course_id}/problem-sets",
    summary="挂载题目集到课程",
    description="将题库工坊中任意可读且未归档的题目集动态挂载到自有课程。",
)
async def post_course_problem_set(
    course_id: uuid.UUID,
    body: CourseProblemSetMountRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    item = await mount_problem_set_to_course(
        db,
        course_id=course_id,
        problem_set_id=body.problem_set_id,
        user=user,
    )
    await db.commit()
    return item


@router.patch(
    "/{course_id}/problem-sets/reorder",
    summary="调整已挂载题目集顺序",
)
async def patch_course_problem_sets_reorder(
    course_id: uuid.UUID,
    body: CourseProblemSetReorderRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> list[dict[str, Any]]:
    items = await reorder_course_problem_sets(
        db,
        course_id=course_id,
        problem_set_ids=body.problem_set_ids,
        user=user,
    )
    await db.commit()
    return items


@router.delete(
    "/{course_id}/problem-sets/{problem_set_id}",
    summary="从课程卸载题目集",
    description="卸载非默认题目集，保留学习历史（ProblemSRS/错题）与课程章节绑定。",
)
async def delete_course_problem_set(
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    await unmount_problem_set_from_course(
        db,
        course_id=course_id,
        problem_set_id=problem_set_id,
        user=user,
    )
    await db.commit()
    return {"status": "unmounted", "course_id": str(course_id), "problem_set_id": str(problem_set_id)}


@router.post(
    "/{course_id}/problem-sets/{problem_set_id}/fork",
    summary="一键 Fork 题目集为私有副本",
    description="深拷贝题目集（含章节/真题试卷结构与题 ID 重映射）为私有副本，默认替换当前课程挂载并迁移章节映射。",
)
async def post_course_problem_set_fork(
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    body: CourseProblemSetForkRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    payload = body or CourseProblemSetForkRequest()
    result = await fork_problem_set(
        db,
        source_problem_set_id=problem_set_id,
        user=user,
        title=payload.title,
        mount_course_id=course_id,
        replace_mount=payload.replace_mount,
        focus_problem_id=payload.focus_problem_id,
    )
    await db.commit()
    return result


@router.post(
    "/{course_id}/problem-sets/{problem_set_id}/init-chapters",
    summary="按练习册目录一键初始化课程章节",
    description="仅针对 section_type='chapter' 的练习册目录幂等创建课程章节节点并批量映射题目。",
)
async def post_init_chapters_from_problem_set(
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await init_course_chapters_from_problem_set(
        db,
        course_id=course_id,
        problem_set_id=problem_set_id,
        user=user,
    )
    await db.commit()
    return result


@router.post(
    "/{course_id}/problem-sets/{problem_set_id}/map-sections",
    summary="练习册章节批量映射到课程章节",
)
async def post_map_problem_set_sections(
    course_id: uuid.UUID,
    problem_set_id: uuid.UUID,
    body: CourseSectionMappingRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    result = await map_problem_set_sections_to_course_chapters(
        db,
        course_id=course_id,
        problem_set_id=problem_set_id,
        mappings=[(m.section_id, m.content_node_id) for m in body.mappings],
        overwrite_existing=body.overwrite_existing,
        user=user,
    )
    await db.commit()
    return result
