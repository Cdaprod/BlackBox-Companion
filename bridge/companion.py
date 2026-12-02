"""Inventory HTTP API and official SDK MCP transport for the existing bridge."""
from contextlib import asynccontextmanager
import os
from typing import Literal
from fastapi import HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field, ConfigDict
import json
from pathlib import Path
from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from mcp.server.transport_security import TransportSecuritySettings
try:
    from .inventory import Inventory, Snapshot
    from .portal import PortalService
    from .operator_auth import install as install_operator
except ImportError:
    from inventory import Inventory, Snapshot
    from portal import PortalService
    from operator_auth import install as install_operator

class CollectionConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    url: str = Field(default='', max_length=2000)
    table: str = Field(default='table', max_length=1000)
    next: str = Field(default='', max_length=1000)

class PortalConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')
    submitted: CollectionConfig = Field(default_factory=CollectionConfig)
    workspace: CollectionConfig = Field(default_factory=CollectionConfig)


store = Inventory()
portal = PortalService(store)
mcp = FastMCP('BlackBox Companion', stateless_http=True, json_response=True, streamable_http_path='/',
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True,
        allowed_hosts=[x.strip() for x in os.getenv('MCP_ALLOWED_HOSTS', 'localhost:*,127.0.0.1:*').split(',')],
        allowed_origins=[x.strip() for x in os.getenv('MCP_ALLOWED_ORIGINS', '').split(',') if x.strip()]))
read = ToolAnnotations(readOnlyHint=True, destructiveHint=False, openWorldHint=False)


@mcp.tool(annotations=read)
def list_submitted_videos(offset: int = 0, limit: int = 100) -> dict:
    """List synchronized submitted assets, with observation time and total count."""
    return store.list('submitted', offset=offset, limit=limit)


@mcp.tool(annotations=read)
def list_workspace(offset: int = 0, limit: int = 100) -> dict:
    """List synchronized unsubmitted portal assets, separate from local upload queue."""
    return store.list('workspace', offset=offset, limit=limit)


@mcp.tool(annotations=read)
def get_video(video_id: str) -> dict:
    """Read one remote asset by stable portal ID, including last-seen metadata."""
    return store.get(video_id)


@mcp.tool(annotations=read)
def search_videos(query: str, collection: Literal['submitted', 'workspace'] | None = None,
                  offset: int = 0, limit: int = 100) -> dict:
    """Search synchronized filenames, titles, descriptions, and keywords."""
    return store.list(collection, query, offset, limit)


@mcp.tool(annotations=read)
def get_earnings() -> dict:
    """Return dated imported earnings, or explicitly report unavailable data."""
    return store.earnings()


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=True))
async def sync_inventory(snapshot: Snapshot | None = None) -> dict:
    """Refresh all inventory using the private authenticated portal browser.

    Omit snapshot for live sync. A supplied complete snapshot is accepted only in offline
    import mode; live production deployments reject manual snapshots. Never writes to BlackBox.
    """
    if snapshot is None:
        return portal.queue_sync()
    if portal.enabled:
        raise ValueError('Snapshot import is disabled for the live portal deployment')
    return store.sync(snapshot)


@mcp.tool(annotations=read)
def export_inventory(format: Literal['json', 'csv'] = 'json',
                     collection: Literal['submitted', 'workspace'] | None = None) -> dict:
    """Export every synchronized record, without a display page limit."""
    return {'format': format, 'content': store.export(collection, format)}


@mcp.tool(annotations=read)
def match_source_media(filenames: list[str]) -> dict:
    """Compare supplied archive filenames with inventory. Returns candidates, not proof of identity."""
    return store.match(filenames)


class AuthenticatedMCP:
    def __init__(self, inner, require_auth):
        self.inner, self.require_auth = inner, require_auth

    async def __call__(self, scope, receive, send):
        if scope['type'] == 'http':
            try:
                self.require_auth(Request(scope))
            except HTTPException as exc:
                await Response(status_code=exc.status_code)(scope, receive, send)
                return
        await self.inner(scope, receive, send)


def install(app, require_auth):
    @asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run():
            await portal.start()
            try:
                yield
            finally:
                await portal.stop()
    app.router.lifespan_context = lifespan
    app.mount('/mcp', AuthenticatedMCP(mcp.streamable_http_app(), lambda req: require_auth(req, False)))
    # Resolve the bridge token lazily to preserve operator credential rotation.
    install_operator(app, lambda: require_auth.__globals__['TOKEN'])

    @app.get('/api/inventory')
    async def inventory(req: Request, collection: Literal['submitted', 'workspace'] | None = None,
                        query: str = '', offset: int = 0, limit: int = 100):
        require_auth(req)
        try:
            return store.list(collection, query, offset, limit)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.post('/api/inventory/sync')
    async def sync(req: Request, body: Snapshot):
        require_auth(req)
        if portal.enabled:
            raise HTTPException(403, 'Manual snapshot import is disabled for live portal deployments')
        try:
            return store.sync(body)
        except ValueError as exc:
            raise HTTPException(422, str(exc)) from None

    @app.get('/api/inventory/export')
    async def export(req: Request, format: Literal['json', 'csv'] = 'json',
                     collection: Literal['submitted', 'workspace'] | None = None):
        require_auth(req)
        return Response(store.export(collection, format), media_type='text/csv' if format == 'csv' else 'application/json',
                        headers={'Content-Disposition': f'attachment; filename="blackbox-inventory.{format}"'})

    @app.get('/api/earnings')
    async def earnings(req: Request):
        require_auth(req)
        return store.earnings()

    @app.get('/auth/status')
    async def auth_status(req: Request):
        require_auth(req)
        return {**portal.status(), 'companion_authenticated': True, 'mode': 'single-account',
                'oauth_configured': False}

    async def portal_action(action):
        try:
            return await action()
        except Exception as exc:
            portal.set_state('error', 'Browser action failed (' + type(exc).__name__ + '); inventory retained')
            raise HTTPException(503, portal.message) from None

    @app.post('/auth/login')
    async def portal_login(req: Request):
        require_auth(req)
        return await portal_action(portal.login)

    @app.post('/auth/verify')
    async def portal_verify(req: Request):
        require_auth(req)
        result = await portal_action(portal.verify)
        return portal.queue_sync() if result['state'] == 'authenticated' else result

    @app.post('/auth/disconnect')
    async def portal_disconnect(req: Request):
        require_auth(req)
        return await portal_action(portal.disconnect)

    @app.post('/api/portal/sync', status_code=202)
    async def portal_sync(req: Request):
        require_auth(req)
        return portal.queue_sync()

    @app.get('/api/portal/config')
    async def read_config(req: Request):
        require_auth(req)
        return json.loads(portal.config_path.read_text()) if portal.config_path.exists() else PortalConfig().model_dump()

    @app.put('/api/portal/config')
    async def write_config(req: Request, body: PortalConfig):
        require_auth(req)
        if portal.lock.locked():
            raise HTTPException(409, 'Wait for the current browser operation')
        try:
            from .portal import remote_url
        except ImportError:
            from portal import remote_url
        for collection in (body.submitted, body.workspace):
            if collection.url and not remote_url(collection.url):
                raise HTTPException(422, 'Inventory URLs must be on the official HTTPS BlackBox portal')
        portal.config_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        temporary = portal.config_path.with_suffix('.pending')
        temporary.write_text(body.model_dump_json(indent=2))
        temporary.chmod(0o600)
        temporary.replace(portal.config_path)
        return {'saved': True, 'message': 'Adapter settings saved; verify the session and synchronize again'}
