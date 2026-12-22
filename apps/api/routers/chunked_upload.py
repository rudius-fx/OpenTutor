"""v0.29.0 4MB 分片上传与课程已上传源文件复用路由（前缀 /api/uploads）。"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, File, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from database import get_db
from models.user import User
from services.auth.dependency import get_current_user
from services.chunked_upload import (
    abort_upload_session,
    complete_upload_session,
    create_upload_session,
    list_uploaded_sources,
    save_upload_chunk,
)

router = APIRouter()


class CreateUploadSessionRequest(BaseModel):
    course_id: uuid.UUID | None = None
    filename: str = Field(..., min_length=1, max_length=255)
    total_size: int = Field(..., ge=1)
    content_type: str | None = Field(default=None, max_length=120)


@router.post("/sessions", status_code=201, summary="Initialize a 4MB chunked upload session")
async def init_upload_session(
    body: CreateUploadSessionRequest,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await create_upload_session(
        db,
        user_id=user.id,
        course_id=body.course_id,
        filename=body.filename,
        total_size=body.total_size,
        content_type=body.content_type,
    )


@router.put("/sessions/{session_id}/chunks/{chunk_index}", summary="Upload one 4MB chunk")
async def upload_chunk(
    session_id: uuid.UUID,
    chunk_index: int,
    file: UploadFile = File(...),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await save_upload_chunk(
        db,
        user_id=user.id,
        session_id=session_id,
        chunk_index=chunk_index,
        file=file,
    )


class CompleteUploadSessionRequest(BaseModel):
    sha256: str | None = Field(default=None, max_length=128)


@router.post("/sessions/{session_id}/complete", summary="Merge chunks and inspect uploaded source")
async def finish_upload_session(
    session_id: uuid.UUID,
    body: CompleteUploadSessionRequest | None = None,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await complete_upload_session(
        db,
        user_id=user.id,
        session_id=session_id,
        expected_sha256=body.sha256 if body else None,
    )


@router.delete("/sessions/{session_id}", summary="Abort an in-progress upload session")
async def delete_upload_session(
    session_id: uuid.UUID,
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await abort_upload_session(
        db,
        user_id=user.id,
        session_id=session_id,
    )


@router.get("/sources", summary="List uploaded large source files for a course or standalone workshop")
async def get_uploaded_sources(
    course_id: uuid.UUID | None = Query(default=None),
    limit: int = Query(default=30, ge=1, le=100),
    user: User = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await list_uploaded_sources(
        db,
        user_id=user.id,
        course_id=course_id,
        limit=limit,
    )
