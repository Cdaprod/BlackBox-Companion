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
    from .blackbox_destination import get_policy, get_categories as destination_categories, validate_technical
    from .inventory import Inventory, Snapshot
    from .local_metadata import LocalMetadata
    from .assets import Runtime as AssetRuntime, install as install_assets
    from .native_agents import NativeAgents, install as install_native
    from .curation import install as install_curation
    from .progressive import install as install_progressive
    from .production import install as install_production
    from .perception import install as install_perception
    from .quality import install as install_quality
    from .semantic_tags import install as install_semantic_tags
    from .portal import PortalService
    from .operator_auth import install as install_operator
except ImportError:
    from blackbox_destination import get_policy, get_categories as destination_categories, validate_technical
    from inventory import Inventory, Snapshot
    from local_metadata import LocalMetadata
    from assets import Runtime as AssetRuntime, install as install_assets
    from native_agents import NativeAgents, install as install_native
    from curation import install as install_curation
    from progressive import install as install_progressive
    from production import install as install_production
    from perception import install as install_perception
    from quality import install as install_quality
    from semantic_tags import install as install_semantic_tags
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
drafts = LocalMetadata(store)
assets = AssetRuntime(store)
native = NativeAgents(assets)
assets.native = native
try:
    from .qoe import QoEStore
    from .qoe_routes import install as install_qoe
except ImportError:
    from qoe import QoEStore
    from qoe_routes import install as install_qoe
assets.qoe = QoEStore(store)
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


@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False))
async def generate_video_metadata(filename: str, frames: list[str], batch: str = '', video_id: str | None = None) -> dict:
    """Automatically draft metadata from chronological video JPEG frames using a local vision model.

    No paid API or credits. Optional video_id drafts an improvement against existing captured
    metadata. Saves a new local draft only; never changes submitted portal records or submits footage.
    """
    previous=store.get(video_id) if video_id else None
    original={k:previous[k] for k in ('id','filename','title','description','keywords','status')} if previous else None
    return await drafts.generate(filename,frames,batch,original)


@mcp.tool(annotations=read)
def list_metadata_drafts() -> dict:
    """Read durable generated metadata drafts, including model, frame hashes and revision baseline."""
    return {'drafts':drafts.list()}


@mcp.tool(annotations=read)
def export_video_metadata(draft_ids: list[str], format: Literal['csv','xml'] = 'csv') -> dict:
    """Export selected generated drafts. CSV is canonical draft columns; XML is a Companion sidecar.

    Neither claims an unverified BlackBox schema. Official CSV templates can be mapped in the dashboard.
    """
    return {'format':format,'content':drafts.export(draft_ids,format),'blackbox_import_schema_verified':False}


@mcp.tool(annotations=read)
def get_destination_policy() -> dict:
    """Read versioned BlackBox policy evidence, historical templates and unresolved requirements."""
    return get_policy()


@mcp.tool(annotations=read)
def get_categories(version: str = 'current') -> dict:
    """Read a verified taxonomy version, or explicitly report that current IDs are unverified."""
    return destination_categories(version)


@mcp.tool(annotations=read)
def inspect_segment(asset_id: str, start: float = 0, end: float | None = None, analysis_key: str | None = None) -> dict:
    """Read persisted timestamped observations. Never decodes or transports original video."""
    assets.get(asset_id)
    return {'asset_id':asset_id,'observations':assets.observations.list(asset_id,analysis_key,start,end)}


@mcp.tool(annotations=read)
def list_assets(query: str = '', offset: int = 0) -> dict:
    """Read canonical media references and persisted representation capabilities; no originals."""
    return {'assets':assets.catalog(query,max(0,offset))}

@mcp.tool(annotations=read)
async def search_segments(query: str, limit: int = 20, level: Literal['L0','L1','L2','L3'] | None = None, provider: str | None = None, asset_id: str | None = None, orientation: Literal['landscape','portrait','square'] | None = None) -> dict:
    """Local text-vector semantic search over persisted timestamped observations. No source media access."""
    import asyncio
    return await asyncio.to_thread(native.search,query,limit,level,provider,asset_id,orientation=orientation)

@mcp.tool(annotations=read)
def get_media_analysis(key: str) -> dict:
    """Read persisted semantic observations, representation provenance and measured limitations."""
    return assets.job(key)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
async def analyze_video(asset_id: str, profile: Literal['default','container','host'] = 'default') -> dict:
    """Queue source-side bounded sampling and local inference. Reuses completed analysis; never exports originals."""
    return await assets.analyze(asset_id,profile)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def propose_asset_context(asset_id: str, revision: str, facts: list[dict]) -> dict:
    """Propose context for operator review. A model cannot mark it human-confirmed."""
    return native.curation.propose(asset_id,revision,facts)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def create_virtual_clip(asset_id: str, revision: str, start: float, end: float, name: str) -> dict:
    """Create a reference-only selection. Does not render, upload, clear rights or submit media."""
    try:
        from .native_agents import VirtualClip
    except ImportError:
        from native_agents import VirtualClip
    return native.clip(VirtualClip(asset_id=asset_id,revision=revision,start=start,end=end,name=name))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def create_edit_recipe(selection_id: str, name: str, remove_audio: bool = False) -> dict:
    """Save an immutable edit plan preserving source framing. Does not render or authorize publishing."""
    try:
        from .production import Recipe
    except ImportError:
        from production import Recipe
    return native.production.create(Recipe(clip_id=selection_id,name=name,remove_audio=remove_audio))

@mcp.tool(annotations=read)
def get_edit_recipe(revision_id: str) -> dict:
    """Inspect a pinned recipe revision, proposed duration, source staleness and readiness."""
    return native.production.get(revision_id)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
async def assess_video_intervals(asset_id: str, start: float = 0, end: float | None = None) -> dict:
    """Measure a bounded preview window and propose reviewable source selections; no models or rendering."""
    return await native.analyze(asset_id,purpose='quality',quality_start=start,quality_end=end)

@mcp.tool(annotations=read)
def get_interval_suggestions(query: str = '') -> dict:
    """Read operator-owned provisional intervals and their quality/rights blockers."""
    return native.perception.quality.suggestions(curated=True,query=query[:500])

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def preview_virtual_clip(clip_id: str) -> dict:
    """Request source-side native playback of pinned in/out points; does not render or publish."""
    return native.perception.quality.preview(clip_id)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def refine_virtual_clip(clip_id: str) -> dict:
    """Queue resumable, model-free preview inspection of a saved interval (at most 20 seconds)."""
    return native.perception.quality.refine(clip_id)

@mcp.tool(annotations=read)
def get_clip_refinement(refinement_id: str) -> dict:
    """Read inspection progress and provisional evidence; not stock or rights clearance."""
    return native.perception.quality.refinement(refinement_id)

@mcp.tool(annotations=read)
def get_production_opportunities() -> dict:
    """Read operator-owned preparation drafts and blockers; no rendering/publication authority."""
    return native.production.opportunities()

@mcp.tool(annotations=read)
def get_related_recordings() -> dict:
    """Read private, evidence-backed possible combinations; not event/chronology assertions."""
    native.production.discover_related()
    return native.production.relationships()

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def draft_personal_composition(name: str, selection_ids: list[str]) -> dict:
    """Save a non-destructive multi-source personal plan. No render/publication authorization."""
    try:
        from .production import Composition
    except ImportError:
        from production import Composition
    return native.production.compose(Composition(name=name,selection_ids=selection_ids))

_creator_memory = None

def creator_memory_service():
    global _creator_memory
    try:from .creator_memory import CreatorMemory
    except ImportError:from creator_memory import CreatorMemory
    if _creator_memory is None or _creator_memory.r is not assets:_creator_memory=CreatorMemory(assets)
    return _creator_memory

def creator_profiles():
    try:from .production import EDITORIAL_PROFILES
    except ImportError:from production import EDITORIAL_PROFILES
    return EDITORIAL_PROFILES

@mcp.tool(annotations=read)
def recall_creator_decisions(limit: int = 20) -> dict:
    """Recall private source-bound editorial decisions, proposed series and observed publications."""
    return creator_memory_service().recall(limit)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def record_editorial_decision(source: dict, choice: str, confirmed: bool = False,
    note: str = '', publication_id: str | None = None, expected_decision_id: str | None = None) -> dict:
    """Record an explicitly confirmed editorial decision. Prior usage requires observed publication evidence."""
    try:from .creator_memory import Decision
    except ImportError:from creator_memory import Decision
    return creator_memory_service().decide(Decision(source=source,choice=choice,note=note,
        publication_id=publication_id,expected_decision_id=expected_decision_id,confirmed=confirmed))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def save_creator_series(title: str, profile: str, episodes: list[dict], confirmed: bool = False,
    expected_revision: str | None = None) -> dict:
    """Save a source-linked proposed series revision; this is not publication history or authority."""
    try:from .creator_memory import Series
    except ImportError:from creator_memory import Series
    return creator_memory_service().save_series(Series(title=title,profile=profile,episodes=episodes,
        confirmed=confirmed,expected_revision=expected_revision),creator_profiles())

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=True))
def import_public_youtube_history(confirmed: bool = False) -> dict:
    """Import up to15 current official public-feed observations for configured @Cdaprod. No media/login/publishing."""
    if confirmed is not True:raise ValueError('Explicit public history import confirmation required')
    try:from .creator_memory import collect_youtube_history
    except ImportError:from creator_memory import collect_youtube_history
    return creator_memory_service().observe_publications(collect_youtube_history('https://www.youtube.com/@Cdaprod'),True)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def import_public_facebook_observations(receipt: dict, confirmed: bool = False) -> dict:
    """Persist bounded public browser evidence for exact authorized davidacannan profile; no login or media acquisition."""
    return creator_memory_service().observe_publications(receipt,confirmed)

@mcp.tool(annotations=read)
def get_publication_source_context(observation_id: str) -> dict:
    """Compare observed publications with current source evidence. Candidate matches do not establish source usage."""
    return creator_memory_service().publication_context(observation_id)

@mcp.tool(annotations=read)
def plan_creator_review(profile: str = 'cdaprod_youtube_long_form', limit: int = 3) -> dict:
    """Build a bounded current-evidence editorial brief using canonical plans, dialogue tracks and creator memory. No acquisition or publishing."""
    return {'editorial':creator_memory_service().review_brief(profile,limit),'cached_blackbox_history':store.creator_history(10)}

@mcp.tool(annotations=read)
def get_creator_memory(limit: int = 20) -> dict:
    """Read bounded creator strategy, current projects, draft productions and cached portfolio evidence."""
    try:from .production import EDITORIAL_PROFILES
    except ImportError:from production import EDITORIAL_PROFILES
    memory=creator_memory_service().recall(limit)
    youtube_count=memory['publication_counts'].get('youtube',0)
    return {'schema_version':1,'creator_profiles':[{'id':key,**value} for key,value in EDITORIAL_PROFILES.items()],
            'projects':native.production.editorial_library(limit),
            'productions':native.production.recall_editorial_library(limit),
            'blackbox_history':store.creator_history(limit),
            'editorial_memory':memory,
            'youtube_history':{'state':'observed_recent_publications' if youtube_count else 'not_connected',
                'observations_verified':bool(youtube_count),'observation_count':youtube_count,
                'coverage':'recent_feed_only','history_complete':False,'publication_history_verified':False},
            'facebook_history':{'state':'observed_public_publications' if memory['publication_counts'].get('facebook') else 'not_connected','observation_count':memory['publication_counts'].get('facebook',0),'coverage':'partial_public_browser','history_complete':False,'publication_history_verified':False},
            'publication_authorized':False,'network_accessed':False}

@mcp.tool(annotations=read)
def list_editorial_projects(limit: int = 20, offset: int = 0) -> dict:
    """Recall current operator-owned saved discovery groups across projects. No source acquisition."""
    return native.production.editorial_library(limit,offset)

@mcp.tool(annotations=read)
def recall_editorial_productions(limit: int = 20, offset: int = 0) -> dict:
    """Recall validated composition drafts across projects, not verified publication history."""
    return native.production.recall_editorial_library(limit,offset)

@mcp.tool(annotations=read)
def plan_editorial_project(relationship_id: str, profile: str | None = None) -> dict:
    """Read a deterministic evidence-backed project proposal; no media acquisition or rendering."""
    return native.production.contextual_proposal(relationship_id,profile)

@mcp.tool(annotations=read)
def expand_editorial_project(relationship_id: str, limit: int = 50) -> dict:
    """Discover more distinct recordings using existing evidence, without media acquisition or saving."""
    return native.production.expand_saved_group(relationship_id,limit)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def prioritize_editorial_project(relationship_id: str, confirmed: bool = False) -> dict:
    """Refresh bounded existing-scheduler hints for missing timed evidence. No permission changes."""
    if confirmed is not True:raise ValueError('Explicit project enrichment confirmation required')
    return native.production.project_interest(relationship_id)

@mcp.tool(annotations=read)
def plan_editorial_chapters(relationship_id: str, profile: str | None = None) -> dict:
    """Plan bounded source-backed chapters; no playback, acquisition or rendering."""
    return native.production.contextual_chapters(relationship_id,profile)

@mcp.tool(annotations=read)
def plan_editorial_tracks(relationship_id: str, profile: str | None = None, chapter_id: str | None = None,
    expanded_broll: bool = False) -> dict:
    """Propose private review tracks; expanded B-roll requires an exact chapter. Not executable."""
    return native.production.contextual_tracks(relationship_id,profile,chapter_id,expanded_broll=expanded_broll)

@mcp.tool(annotations=read)
def recall_editorial_track_drafts(relationship_id: str, limit: int = 20, offset: int = 0) -> dict:
    """Recall current validated private multitrack review drafts."""
    return native.production.list_track_drafts(relationship_id,limit,offset)

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def save_editorial_track_draft(relationship_id: str, track_plan_id: str, confirmed: bool = False,
    profile: str | None = None, overlays: list[dict] | None = None, draft_id: str | None = None,
    expected_revision: str | None = None, chapter_id: str | None = None, expanded_broll: bool = False) -> dict:
    """Save or edit an exact reviewed multitrack plan; match the reviewed expanded B-roll setting."""
    try:from .production import TrackDraft
    except ImportError:from production import TrackDraft
    return native.production.save_track_draft(relationship_id,TrackDraft(track_plan_id=track_plan_id,
        confirmed=confirmed,profile=profile,overlays=overlays,draft_id=draft_id,expected_revision=expected_revision,
        chapter_id=chapter_id,expanded_broll=expanded_broll))

@mcp.tool(annotations=ToolAnnotations(readOnlyHint=False,destructiveHint=False,openWorldHint=False))
def save_editorial_draft(relationship_id: str, plan_id: str, confirmed: bool = False, profile: str | None = None) -> dict:
    """Persist an explicitly reviewed exact proposal as a private reference-only draft. Never publish."""
    if confirmed is not True:raise ValueError('Explicit review and save confirmation required')
    return native.production.contextual_draft(relationship_id,plan_id,profile)

read_mcp = FastMCP('BlackBox', stateless_http=True, json_response=True, streamable_http_path='/', transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=True, allowed_hosts=['blackbox-bridge:8795','localhost:*','127.0.0.1:*'], allowed_origins=['https://chatgpt.com']))
for tool in (list_submitted_videos, list_workspace, get_video, search_videos, get_earnings, export_inventory):
    read_mcp.tool(annotations=read)(tool)


@read_mcp.tool(name='list_assets',annotations=read)
def read_assets(query: str = '', offset: int = 0) -> dict:
    """Read owner-authorized references, excluding explicit private denials."""
    with assets.db() as db:
        rows=db.execute("SELECT a.id FROM media_assets a LEFT JOIN asset_scopes s ON s.asset_id=a.id WHERE (s.visibility IS NULL OR s.visibility IN ('personal','commercial_candidate')) AND (a.filename LIKE ? OR a.id IN (SELECT asset_id FROM media_analysis WHERE state='completed' AND result LIKE ?)) ORDER BY a.filename,a.id LIMIT 50 OFFSET ?",('%'+query+'%','%'+query+'%',max(0,offset))).fetchall()
    values=[assets.get(r[0]) for r in rows]
    return {'assets':[{k:v for k,v in a.items() if k!='locator'} for a in values]}

@read_mcp.tool(name='search_segments',annotations=read)
async def read_segments(query: str, limit: int = 20, level: Literal['L0','L1','L2','L3'] | None = None, orientation: Literal['landscape','portrait','square'] | None = None) -> dict:
    """Search owner-authorized indexed knowledge, excluding explicit denials."""
    import asyncio
    return await asyncio.to_thread(native.search,query,limit,level,None,None,'personal_mcp',orientation=orientation)

@read_mcp.tool(name='get_media_analysis',annotations=read)
def read_analysis(key: str) -> dict:
    result=assets.job(key)
    if not native.retrieval.can_access(result['asset_id'],'personal_mcp'):raise ValueError('Asset is private')
    return result

@read_mcp.tool(name='inspect_segment',annotations=read)
def read_segment(asset_id: str, start: float = 0, end: float | None = None, analysis_key: str | None = None) -> dict:
    if not native.retrieval.can_access(asset_id,'personal_mcp'):raise ValueError('Asset is private')
    return inspect_segment(asset_id,start,end,analysis_key)


@read_mcp.tool(name='list_editorial_projects',annotations=read)
def shared_editorial_projects(limit: int = 20) -> dict:
    """Read bounded visual-only summaries of groups whose entire membership is shared. No private speech, titles or mutations."""
    return native.production.editorial_library(limit,shared=True)

@read_mcp.tool(name='plan_editorial_project',annotations=read)
def shared_editorial_plan(relationship_id: str, profile: str | None = None) -> dict:
    """Inspect a shared visual-only project proposal; unavailable for private or speech-backed groups."""
    return native.production.shared_editorial_proposal(relationship_id,profile)


try:from .mcp_footage import register as register_footage
except ImportError:from mcp_footage import register as register_footage
footage_browser = register_footage(read_mcp, lambda: assets)


def require_read_token(req):
    import hmac
    token = os.getenv('MCP_READ_TOKEN', '')
    if len(token) < 24 or not hmac.compare_digest(req.headers.get('authorization', ''), 'Bearer '+token):
        raise HTTPException(401, 'MCP authentication required')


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
    install_qoe(app, require_auth, assets, native, assets.qoe)
    class SourceAvailabilityRequest(BaseModel):
        model_config = ConfigDict(extra='forbid')
        asset_id: str = Field(pattern=r'^(?:[0-9a-f]{32}|[0-9a-f]{64})$')
        revision: str = Field(min_length=1, max_length=200)

    @app.post('/api/media/source-availability')
    async def source_availability(req: Request, body: SourceAvailabilityRequest):
        require_auth(req)
        try:
            # The same authorization and network-disabled probe used by MCP.
            return await footage_browser.check_availability(body.asset_id, body.revision, True)
        except ValueError:
            raise HTTPException(404, 'Source unavailable')

    try:from .creator_memory import install as install_creator_memory
    except ImportError:from creator_memory import install as install_creator_memory
    install_creator_memory(app,require_auth,creator_memory_service,creator_profiles)
    @asynccontextmanager
    async def lifespan(app):
        async with mcp.session_manager.run(), read_mcp.session_manager.run():
            import asyncio
            index_task=asyncio.create_task(native.reconcile_index())
            context_task=asyncio.create_task(native.curation.run())
            progressive_task=asyncio.create_task(native.indexer.run())
            durable=getattr(native,'durable',None)
            publication_task=asyncio.create_task(durable.run_publications()) if durable else None
            discovery_task=None
            if os.getenv('MEDIA_DISCOVERY_SOURCES','[]') != '[]':
                try:from .filesystem_discovery import FilesystemDiscovery
                except ImportError:from filesystem_discovery import FilesystemDiscovery
                discovery_task=asyncio.create_task(FilesystemDiscovery(assets).run())
            await portal.start()
            try:
                yield
            finally:
                if publication_task is not None:
                    publication_task.cancel()
                    await asyncio.gather(publication_task,return_exceptions=True)
                if discovery_task is not None:
                    discovery_task.cancel()
                    await asyncio.gather(discovery_task,return_exceptions=True)
                progressive_task.cancel()
                await asyncio.gather(progressive_task,return_exceptions=True)
                context_task.cancel()
                await asyncio.gather(context_task,return_exceptions=True)
                index_task.cancel()
                await asyncio.gather(index_task,return_exceptions=True)
                try:
                    rendering=getattr(native.production,'rendering',None)
                    if rendering is not None:
                        await asyncio.to_thread(rendering.shutdown)
                finally:
                    await assets.close()
                    await portal.stop()
    app.router.lifespan_context = lifespan
    app.mount('/mcp-read', AuthenticatedMCP(read_mcp.streamable_http_app(), require_read_token))
    app.mount('/mcp', AuthenticatedMCP(mcp.streamable_http_app(), lambda req: require_auth(req, False)))
    # Resolve the bridge token lazily to preserve operator credential rotation.
    install_assets(app, assets, require_auth)
    install_native(app, native, require_auth)
    install_curation(app, native.curation, require_auth)
    install_progressive(app, native.indexer, require_auth)
    # Owner commissioning must configure distinct private source and output roots.
    render_output=os.getenv('COMPANION_RENDER_OUTPUT_ROOT')
    render_spool=os.getenv('COMPANION_RENDER_SOURCE_ROOT')
    if render_output or render_spool:
        if not render_output or not render_spool:raise ValueError('Both render roots required')
        # A direct environment override must not write generated media onto
        # a durable path even if it bypasses the guarded deployment procedure.
        if (render_output,render_spool)!=('/dev/shm/companion-render-outputs',
                                          '/dev/shm/companion-render-sources'):
            raise ValueError('Memory-only render roots required')
        memory=Path('/dev/shm')
        if not memory.is_mount() or memory.is_symlink() or not any(
                line.split()[1:3]==['/dev/shm','tmpfs']
                for line in Path('/proc/mounts').read_text().splitlines()):
            raise ValueError('Render storage is not a tmpfs filesystem')
        for expected in (render_output,render_spool):
            root=Path(expected)
            if root.is_symlink():
                raise ValueError('Memory-only render root replaced by symlink')
            root.mkdir(mode=0o700,exist_ok=True)
            if (not root.is_dir() or root.is_symlink() or
                    root.resolve(strict=True)!=root or
                    root.stat().st_uid!=os.getuid() or root.stat().st_mode & 0o077):
                raise ValueError('Private memory-only render root required')
        try:from .photokit_render_sources import install as install_render_sources
        except ImportError:from photokit_render_sources import install as install_render_sources
        install_render_sources(app,native,require_auth,render_output,render_spool)
    install_production(app, native.production, require_auth)
    install_perception(app, native.perception, require_auth)
    install_quality(app, native.perception.quality, require_auth)
    install_semantic_tags(app, native.tags, require_auth)
    install_operator(app, lambda: require_auth.__globals__['TOKEN'])

    @app.get('/api/destination/resources/discover')
    async def destination_resources(req:Request):
        require_auth(req)
        try:return await portal.discover_resources()
        except Exception:raise HTTPException(409,'Contributor resources could not be read from the authenticated portal')

    @app.get('/api/destination/policy')
    def destination_policy(req:Request):
        require_auth(req)
        return get_policy()

    @app.get('/api/destination/categories')
    def categories(req:Request,version:str='current'):
        require_auth(req)
        try:return destination_categories(version)
        except ValueError:raise HTTPException(422,'Unknown taxonomy version')

    @app.get('/api/assets/{asset_id}/observations')
    def observations(req:Request,asset_id:str,start:float=0,end:float|None=None,analysis_key:str|None=None):
        require_auth(req)
        try:return inspect_segment(asset_id,start,end,analysis_key)
        except ValueError:raise HTTPException(422,'Unknown asset or invalid evidence interval')

    @app.get('/api/media/editorial/creator-memory')
    def creator_memory(req:Request,limit:int=20):
        require_auth(req)
        try:return get_creator_memory(limit)
        except ValueError as error:raise HTTPException(422,str(error))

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

    @app.get('/api/metadata/drafts')
    async def metadata_drafts(req: Request):
        require_auth(req)
        return {'drafts':drafts.list()}

    @app.get('/auth/status')
    async def auth_status(req: Request):
        require_auth(req)
        return {**portal.status(), 'companion_authenticated': True, 'mode': 'single-account',
                'oauth_configured': False}

    async def portal_action(action):
        try:
            return await action()
        except Exception as exc:
            portal.set_state('error', 'BlackBox could not be reached. Please reconnect; your portfolio is preserved.', 'connection')
            raise HTTPException(503, portal.message) from None

    @app.post('/auth/login')
    async def portal_login(req: Request):
        require_auth(req)
        return await portal_action(portal.login)

    @app.post('/auth/verify')
    async def portal_verify(req: Request):
        require_auth(req)
        result = await portal_action(portal.verify)
        return portal.queue_sync() if result['state'] == 'authenticated' and not result.get('last_success') else result

    @app.post('/auth/disconnect')
    async def portal_disconnect(req: Request):
        require_auth(req)
        return await portal_action(portal.disconnect)

    @app.post('/api/portal/sync', status_code=202)
    async def portal_sync(req: Request):
        require_auth(req)
        return portal.queue_sync()

    @app.get('/api/portal/diagnostics')
    async def portal_diagnostics(req: Request):
        require_auth(req)
        result = {'status': portal.status(), 'network': portal.network_diagnostics}
        if portal.page and '/auth/' not in portal.page.url and '/login' not in portal.page.url:
            result['page'] = await portal.page.evaluate("""() => ({
                path:location.pathname,
                text:document.body.innerText.slice(0,25000),
                pagination:[...document.querySelectorAll('nz-pagination')].map(x=>x.outerHTML),
                dialogs:[...document.querySelectorAll('[role=dialog], .modal.show, .ant-modal')].filter(x=>x.getBoundingClientRect().height>0).map(x=>({fields:[...x.querySelectorAll('input:not([type=password]),textarea,select')].map(i=>({name:i.name,value:i.value}))})),
                links:[...document.querySelectorAll('a')].map(a=>({text:a.innerText,href:a.getAttribute('href')})),
                tables:[...document.querySelectorAll('table')].map(t=>({headers:[...t.querySelectorAll('th')].map(x=>x.innerText),rows:[...t.querySelectorAll('tbody tr')].slice(0,2).map(r=>({attributes:[...r.attributes].map(a=>[a.name,a.value]),cells:[...r.querySelectorAll('td')].map(c=>({text:c.innerText,attributes:[...c.attributes].map(a=>[a.name,a.value]),images:[...c.querySelectorAll('img')].map(i=>i.getAttribute('src'))}))}))}))
            })""")
        return result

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
