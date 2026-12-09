"""CORS for the one web origin in Settings (loaded at startup, after middleware is added)."""

from fastapi.middleware.cors import CORSMiddleware
from starlette.types import ASGIApp, Receive, Scope, Send


class SettingsCORS:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app
        self.cors: CORSMiddleware | None = None

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":  # lifespan runs before settings exist
            await self.app(scope, receive, send)
            return
        if self.cors is None:
            self.cors = CORSMiddleware(
                self.app,
                allow_origins=[scope["app"].state.settings.web_origin],
                allow_methods=["GET", "POST"],
                allow_headers=["Content-Type", "X-Admin-Key"],
            )
        await self.cors(scope, receive, send)
