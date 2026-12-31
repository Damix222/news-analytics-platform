"""Run an isolated portfolio demo. No catalog, credentials or live model."""
import argparse
from pathlib import Path

import uvicorn
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app.config import Settings
from app.demo.seed_news import seed_news
from app.storage.news_runtime import initialize_runtime


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--container", action="store_true", help="Run API behind nginx in Compose")
    parser.add_argument("--port", type=int)
    args = parser.parse_args()
    root = Path(__file__).resolve().parents[3]
    dist = root / "frontend" / "dist"
    if not args.container and not (dist / "index.html").is_file():
        parser.error("Build frontend first: npm ci && npm run build")
    runtime = Path("/data/runtime") if args.container else root / ".demo"
    runtime.mkdir(exist_ok=True)
    settings = Settings(
        app_name="News Analytics Demo", demo_mode=True, synthetic_demo_mode=True,
        runtime_db_path=runtime / "portfolio.sqlite", analysis_execution_mode="mock",
    )
    initialize_runtime(settings.runtime_db_path)
    seed_news(settings)
    from app.main import create_app
    api = create_app(settings)
    if not args.container:
        api.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @api.get("/", include_in_schema=False)
        @api.get("/companies/{rest:path}", include_in_schema=False)
        @api.get("/domino", include_in_schema=False)
        def index():
            return FileResponse(dist / "index.html")

    uvicorn.run(api, host="0.0.0.0" if args.container else "127.0.0.1",
                port=args.port or (8000 if args.container else 8080))


if __name__ == "__main__":
    main()
