"""One runtime owner and executor per application lifespan; no import-time I/O."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, asynccontextmanager

from app.modules.questions.repository import QuestionRepository
from app.storage.analysis_runtime import AnalysisRuntimeRepository
from app.storage.news_runtime import RuntimeUnavailable, runtime_lease


@asynccontextmanager
async def analysis_lifespan(app):
    app.state.analysis_ready = False
    app.state.analysis_executor = None
    app.state.runtime_owned = False
    with ExitStack() as stack:
        try:
            stack.enter_context(runtime_lease(app.state.settings.runtime_db_path))
            app.state.runtime_owned = True
            AnalysisRuntimeRepository(app.state.settings.runtime_db_path).recover()
            QuestionRepository(app.state.settings.runtime_db_path).recover()
            app.state.analysis_ready = True
            if app.state.settings.analysis_execution_mode in ("mock", "live"):
                app.state.analysis_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="analysis")
        except RuntimeUnavailable:
            pass  # Liveness remains available; no creation, migration or false readiness.
        try:
            yield
        finally:
            executor = app.state.analysis_executor
            if executor is not None:
                executor.shutdown(wait=True)
            app.state.analysis_executor = None
            app.state.analysis_ready = False
            app.state.runtime_owned = False
