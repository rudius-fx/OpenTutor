"""Quiz endpoints: aggregate sub-routers for import, generation, and submission."""

from fastapi import APIRouter

from routers.quiz_import import router as import_router
from routers.quiz_generation import router as generation_router
from routers.quiz_rounds import router as rounds_router
from routers.quiz_submission import router as submission_router

router = APIRouter()
router.include_router(import_router)
router.include_router(generation_router)
router.include_router(rounds_router)
router.include_router(submission_router)
