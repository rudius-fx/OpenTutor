"""后端轻量 AST 机械架构守卫（参考 Junction ArchitectureTest）。

仅依赖 Python 标准库 ast，执行耗时 <0.5s，用于防止以下架构退化回潮：
1. 闪卡数据边界（D10）：FLASHCARD_ASSET_TYPES 常量与 flag_modified 原地写仅限 flashcard_store.py；
2. 跨包私有导入（LoD）：采用双向棘轮基线，严禁新增跨包 `from ... import _private`；
3. 生产/测试环境污染：严禁新增 `PYTEST_CURRENT_TEST` 常量检测；
4. 重复 UTC 修补回归：禁止已收口路由与入口再定义 `_as_aware` 或 `_datetime_serializer`。
"""

import ast
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPO_ROOT / "apps" / "api"

# 冻结的历史存量跨包私有导入基线（只允许减少，禁止新增）
FROZEN_CROSS_PACKAGE_PRIVATE_IMPORTS: frozenset[tuple[str, str, str]] = frozenset(
    {
        ("routers/auth.py", "middleware.security", "_extract_client_ip"),
        ("routers/scrape.py", "services.scraper.runner", "_scrape_single"),
        ("routers/upload.py", "services.ingestion.auto_generation", "_auto_generate_learning_content"),
        ("routers/upload_processing.py", "services.ingestion.pipeline", "_set_job_phase"),
        ("services/agent/tools/notion.py", "services.export.anki_export", "_load_flashcards"),
        ("services/agent/tools/react_loop.py", "services.llm.router", "_build_openai_user_content"),
        ("services/ingestion/dispatch.py", "services.parser.pdf", "_markdown_to_tree"),
        ("services/lector.py", "services.spaced_repetition.fsrs", "_retrievability"),
        ("services/llm/router.py", "services.llm.providers.anthropic_client", "_build_anthropic_user_content"),
        ("services/llm/router.py", "services.llm.providers.openai_client", "_build_openai_user_content"),
        ("services/loom_graph.py", "services.spaced_repetition.fsrs", "_retrievability"),
        ("services/scheduler/engine_jobs_maintenance.py", "services.browser.session_manager", "_encrypt_data"),
        ("services/scraper/canvas_scraper.py", "services.ingestion.document_loader", "_try_canvas_api_deep"),
        ("services/scraper/runner.py", "services.scheduler.engine", "_push_notification"),
    }
)

# 冻结的历史 PYTEST_CURRENT_TEST 环境变量读取点（禁止新增）
FROZEN_PYTEST_ENV_FILES: frozenset[str] = frozenset(
    {
        "services/agent/code_execution.py",
        "services/app_lifecycle.py",
    }
)


def _iter_api_source_files() -> list[tuple[str, Path]]:
    files: list[tuple[str, Path]] = []
    for py_file in sorted(API_ROOT.rglob("*.py")):
        parts = set(py_file.parts)
        if ".venv" in parts or "__pycache__" in parts or "versions" in parts:
            continue
        files.append((py_file.relative_to(API_ROOT).as_posix(), py_file))
    return files


def _parse_ast(path: Path, rel: str) -> ast.Module:
    return ast.parse(path.read_text(encoding="utf-8"), filename=rel)


def _docstring_node_ids(tree: ast.AST) -> set[int]:
    """收集模块/类/函数 docstring 的 Constant 节点 id，避免注释文档文本触发误报。"""
    doc_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            if (
                node.body
                and isinstance(node.body[0], ast.Expr)
                and isinstance(node.body[0].value, ast.Constant)
                and isinstance(node.body[0].value.value, str)
            ):
                doc_ids.add(id(node.body[0].value))
    return doc_ids


def test_flashcard_data_boundary_single_source_of_truth():
    """FLASHCARD_ASSET_TYPES 与闪卡 JSON 原地写只能收口在 flashcard_store.py。"""
    const_owners: set[str] = set()
    for rel, path in _iter_api_source_files():
        tree = _parse_ast(path, rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id == "FLASHCARD_ASSET_TYPES":
                        const_owners.add(rel)

    assert const_owners == {"services/spaced_repetition/flashcard_store.py"}, (
        f"FLASHCARD_ASSET_TYPES 只能在 flashcard_store.py 定义，当前发现：{sorted(const_owners)}"
    )

    # 已收口的闪卡消费方不得直接调用 flag_modified 或硬编码 ('flashcards', 'flashcard')
    guarded_consumers = [
        "routers/flashcards.py",
        "routers/today.py",
        "services/review/queue_builder.py",
        "services/export/anki_export.py",
    ]
    for rel in guarded_consumers:
        tree = _parse_ast(API_ROOT / rel, rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.Name) and node.id == "flag_modified":
                raise AssertionError(f"{rel} 不得直接调用 flag_modified，请走 flashcard_store")
            if isinstance(node, ast.Tuple):
                elts = [e.value for e in node.elts if isinstance(e, ast.Constant) and isinstance(e.value, str)]
                if set(elts) == {"flashcards", "flashcard"}:
                    raise AssertionError(f"{rel} 不得硬编码 ('flashcards', 'flashcard')，请复用 FLASHCARD_ASSET_TYPES")


def test_no_new_cross_package_private_imports():
    """双向棘轮：禁止新增跨包 `from ... import _private`，已清理项须移出冻结基线。"""
    found: set[tuple[str, str, str]] = set()
    for rel, path in _iter_api_source_files():
        rel_path = path.relative_to(API_ROOT)
        file_pkg = (
            ".".join(rel_path.parts[:-1])
            if path.name == "__init__.py"
            else ".".join(rel_path.with_suffix("").parts[:-1])
        )
        tree = _parse_ast(path, rel)
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                mod_pkg = node.module.rsplit(".", 1)[0] if "." in node.module else ""
                if mod_pkg == file_pkg or node.module == file_pkg:
                    continue
                for alias in node.names:
                    if alias.name.startswith("_") and not (
                        alias.name.startswith("__") and alias.name.endswith("__")
                    ):
                        found.add((rel, node.module, alias.name))

    added = sorted(found - FROZEN_CROSS_PACKAGE_PRIVATE_IMPORTS)
    removed = sorted(FROZEN_CROSS_PACKAGE_PRIVATE_IMPORTS - found)
    assert not added, f"检测到新增跨包私有导入，请先将目标成员公开或收口领域接口：{added}"
    assert not removed, f"恭喜清理了历史跨包私有导入，请同步从冻结基线移除：{removed}"


def test_no_new_pytest_env_leakage_in_production_code():
    """双向棘轮：禁止在新的生产模块中读取 PYTEST_CURRENT_TEST 环境变量。"""
    found: set[str] = set()
    for rel, path in _iter_api_source_files():
        tree = _parse_ast(path, rel)
        doc_ids = _docstring_node_ids(tree)
        for node in ast.walk(tree):
            if (
                isinstance(node, ast.Constant)
                and id(node) not in doc_ids
                and node.value == "PYTEST_CURRENT_TEST"
            ):
                found.add(rel)

    added = sorted(found - FROZEN_PYTEST_ENV_FILES)
    removed = sorted(FROZEN_PYTEST_ENV_FILES - found)
    assert not added, f"检测到新增生产代码依赖 PYTEST_CURRENT_TEST：{added}"
    assert not removed, f"请同步从 FROZEN_PYTEST_ENV_FILES 移除已清理文件：{removed}"


def test_no_duplicate_utc_helpers_in_cleaned_modules():
    """已收口模块必须复用 libs.datetime_utils.as_utc，不得重新定义局部 UTC 修补函数。"""
    forbidden_names = {"_as_aware", "_datetime_serializer"}
    target_files = [
        "main.py",
        "routers/flashcards.py",
        "routers/quiz_submission.py",
        "routers/today.py",
    ]
    for rel in target_files:
        tree = _parse_ast(API_ROOT / rel, rel)
        for node in ast.walk(tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and node.name in forbidden_names:
                raise AssertionError(f"{rel} 不得重新定义 {node.name}，请复用 libs.datetime_utils.as_utc")


def test_database_does_not_import_models():
    """database.py 保持底层基座职责，不得反向导入 models 形成 28 文件循环依赖。"""
    tree = _parse_ast(API_ROOT / "database.py", "database.py")
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                if alias.name == "models" or alias.name.startswith("models."):
                    raise AssertionError("database.py 不得导入 models，请在 app_lifecycle / sqlite_migrations 按需注册")
        elif isinstance(node, ast.ImportFrom) and node.module:
            if node.module == "models" or node.module.startswith("models."):
                raise AssertionError("database.py 不得导入 models，请在 app_lifecycle / sqlite_migrations 按需注册")


def test_concept_mastery_single_writer_boundary():
    """M1c §9.7：ConceptMastery 仅允许由 services/loom_mastery.py 写入（实例化或 insert/update/delete）。"""
    allowed_writers = {
        "services/loom_mastery.py",
        "models/knowledge_graph.py",
    }
    write_call_names = {"insert", "update", "delete", "sa_delete", "sa_update", "sa_insert"}
    violations: list[str] = []

    for rel, path in _iter_api_source_files():
        if rel in allowed_writers:
            continue
        tree = _parse_ast(path, rel)
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            # 1) 直接实例化 ConceptMastery(...)
            if isinstance(node.func, ast.Name) and node.func.id == "ConceptMastery":
                violations.append(f"{rel}:{node.lineno} 直接实例化 ConceptMastery(...)")
            elif isinstance(node.func, ast.Attribute) and node.func.attr == "ConceptMastery":
                violations.append(f"{rel}:{node.lineno} 直接实例化 ConceptMastery(...)")
            # 2) insert/update/delete(ConceptMastery)
            func_name = (
                node.func.id
                if isinstance(node.func, ast.Name)
                else (node.func.attr if isinstance(node.func, ast.Attribute) else None)
            )
            if func_name in write_call_names and node.args:
                first = node.args[0]
                is_cm = (isinstance(first, ast.Name) and first.id == "ConceptMastery") or (
                    isinstance(first, ast.Attribute) and first.attr == "ConceptMastery"
                )
                if is_cm:
                    violations.append(f"{rel}:{node.lineno} 直接执行 {func_name}(ConceptMastery)")

    assert not violations, (
        "检测到 ConceptMastery 越界写操作，请统一收口至 services/loom_mastery.py：\n"
        + "\n".join(violations)
    )
