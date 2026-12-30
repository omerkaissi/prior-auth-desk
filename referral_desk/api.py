"""Local FastAPI server: one origin for the page and its API.

The browser sends the office token in the `X-Office-Token` header. This
server forwards it to the backend, which is the only place the office is
resolved. This server holds any AWS credentials; the browser never sees them.
"""

import json
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from referral_desk.backends import BackendError

WEB_DIR = Path(__file__).resolve().parent / "web"
MAX_BODY_BYTES = 32_000
SAMPLES = (
    ("001", "Order 001 · report requested, not yet received", "mri_order"),
    ("002", "Order 002 · report attached, facility not yet known", "mri_order_no_facility"),
)
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cache-Control": "no-store",
}


def _error(status, code, message):
    return JSONResponse({"error": {"code": code, "message": message}}, status_code=status)


def create_app(backend, samples_dir):
    app = FastAPI(title="Prior Auth Desk", docs_url=None, redoc_url=None, openapi_url=None)
    samples_dir = Path(samples_dir)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if request.url.path.startswith("/api/"):
            # Identity and tokens never travel in a URL.
            allowed = {"version"} if request.method == "GET" else set()
            if set(request.query_params) - allowed:
                response = _error(400, "bad_request", "Query parameters are not accepted here.")
            elif int(request.headers.get("content-length") or 0) > MAX_BODY_BYTES:
                response = _error(413, "input_too_large", "The request is too large.")
            else:
                response = await call_next(request)
        else:
            response = await call_next(request)
        for name, value in SECURITY_HEADERS.items():
            response.headers[name] = value
        return response

    def call(request: Request, operation, payload=None):
        token = request.headers.get("x-office-token")
        try:
            result = backend.invoke({"operation": operation, "token": token, "payload": payload or {}})
        except BackendError as error:
            return None, _error(502, error.code, error.message)
        if not result["ok"]:
            return None, JSONResponse({"error": result["error"]}, status_code=result["status"])
        return result["data"], None

    async def body_of(request: Request):
        try:
            body = json.loads(await request.body() or b"{}")
        except ValueError:
            return None
        return body if isinstance(body, dict) else None

    def answer(data, failure):
        return failure if failure is not None else JSONResponse(data)

    @app.get("/api/mode")
    def mode():
        return backend.description

    @app.get("/api/session")
    def session(request: Request):
        return answer(*call(request, "whoami"))

    @app.get("/api/samples")
    def samples(request: Request):
        _, failure = call(request, "whoami")
        if failure is not None:
            return failure
        cases = []
        for sample_id, title, stem in SAMPLES:
            order_text = (samples_dir / f"{stem}.json").read_text(encoding="utf-8")
            cases.append(
                {
                    "id": sample_id,
                    "title": title,
                    "json": order_text,
                    "note": (samples_dir / "notes" / f"{stem}.txt").read_text(encoding="utf-8"),
                    "attachments": json.loads(order_text)["attachments"],
                }
            )
        return cases

    @app.post("/api/drafts")
    async def create_draft(request: Request):
        body = await body_of(request)
        if body is None:
            return _error(400, "bad_request", "Send a JSON object.")
        return answer(*call(request, "create_draft", body))

    @app.get("/api/drafts/{draft_id}")
    def get_draft(request: Request, draft_id: str, version: int | None = None):
        payload = {"draft_id": draft_id}
        if version is not None:
            payload["version"] = version
        return answer(*call(request, "get_draft", payload))

    @app.put("/api/drafts/{draft_id}")
    async def edit_draft(request: Request, draft_id: str):
        body = await body_of(request)
        if body is None:
            return _error(400, "bad_request", "Send a JSON object.")
        return answer(*call(request, "edit_draft", {**body, "draft_id": draft_id}))

    @app.post("/api/drafts/{draft_id}/review")
    async def review_draft(request: Request, draft_id: str):
        body = await body_of(request)
        if body is None:
            return _error(400, "bad_request", "Send a JSON object.")
        return answer(*call(request, "review_draft", {**body, "draft_id": draft_id}))

    @app.post("/api/drafts/{draft_id}/export")
    async def export_draft(request: Request, draft_id: str):
        body = await body_of(request)
        if body is None:
            return _error(400, "bad_request", "Send a JSON object.")
        return answer(*call(request, "export_draft", {**body, "draft_id": draft_id}))

    @app.get("/")
    def index():
        return FileResponse(WEB_DIR / "index.html")

    app.mount("/static", StaticFiles(directory=WEB_DIR), name="static")
    return app
