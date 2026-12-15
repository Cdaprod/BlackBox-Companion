"""Isolated Chromium smoke; intercept every browser request, never touch a live API."""
import json
import sys
from pathlib import Path
from urllib.parse import urlparse, parse_qs
from playwright.sync_api import sync_playwright

html = Path(sys.argv[1] if len(sys.argv)>1 else Path(__file__).resolve().parents[1]/"blackbox-portable-dashboard.html").read_text()
suggestions = [dict(asset_id=f"asset{i}", clip_id=f"clip{i}", revision="r1", filename=f"fixture{i}.mov",
    start=2,end=10,duration=16,stale=False,review_topic="tools" if i<3 else "nature",
    context=dict(description="Synthetic scene",concept_candidates=["tools"]),recommendation_basis=["Synthetic evidence"]) for i in range(6)]
payloads = {
    "/auth/operator/check": {}, "/auth/status": dict(state="disconnected",enabled=False,message="Synthetic"),
    "/api/media/interval-suggestions": dict(suggestions=suggestions), "/api/media/relationships": dict(relationships=[]),
    "/api/media/narratives": dict(narratives=[]), "/api/media/production-opportunities": dict(opportunities=[]),
    "/api/media/compositions": dict(compositions=[]), "/api/media/index/status": dict(analyzed_assets=6,discovered_assets=20,progressive=dict(policy=dict(enabled=True))),
    "/api/assets": dict(sources=[],assets=[]),
    "/api/media/discoveries": dict(discoveries=[dict(opportunity_id="fixture-plan",name="Tools narrative",evidence_basis="Synthetic interval support",sequence_basis="Unverified chronology",assets=[])]),
    "/api/media/discoveries/reconcile": dict(discoveries=[dict(opportunity_id="fixture-plan",name="Tools narrative",evidence_basis="Synthetic interval support",sequence_basis="Unverified chronology",assets=[])]),
    "/api/media/discoveries/fixture-plan/draft": dict(revision_id="fixture-composition"),
}
with sync_playwright() as pw:
    executable = sys.argv[2] if len(sys.argv)>2 else None
    browser = pw.chromium.launch(executable_path=executable,args=["--no-sandbox"])
    for width in [320,390,768,1440]:
        page = browser.new_page(viewport=dict(width=width,height=900))
        errors, requests = [], []
        page.on("pageerror",lambda e: errors.append(str(e)))
        def route(r):
            parsed = urlparse(r.request.url); path = parsed.path
            requests.append(path)
            if path=="/": return r.fulfill(status=200,content_type="text/html",body=html)
            if path.endswith(".js"): return r.fulfill(status=200,content_type="application/javascript",body="")
            if path=="/api/media/discoveries":
                params=parse_qs(parsed.query)
                assert params.get("limit")==["12"]
                if params.get("before")==["42"]:
                    older=dict(opportunity_id="fixture-older",name="Older narrative",evidence_basis="Synthetic support",sequence_basis="Review order",assets=[])
                    return r.fulfill(json=dict(discoveries=[older],next_before=None))
                assert "before" not in params
                return r.fulfill(json=dict(**payloads[path],next_before=42))
            return r.fulfill(status=200,content_type="application/json",body=json.dumps(payloads.get(path,dict(state="pending",frames=[]))))
        page.route("**/*",route)
        page.goto("https://companion.test/")
        page.locator("#open-media-library").click(timeout=8000)
        page.wait_for_function("document.querySelector('#discovery-moments').textContent==='6'")
        page.wait_for_function("document.querySelector('#discovery-refresh').disabled===false")
        assert page.locator("#asset-discoveries").is_visible()
        assert not page.locator("#asset-library").is_visible()
        assert "/api/assets" not in requests
        assert page.locator("#discovery-plans").get_by_text("Tools narrative").count()==1
        page.locator("#discovery-plans").get_by_role("button",name="Load older saved discoveries").click()
        page.wait_for_function("document.querySelector('#discovery-plans').textContent.includes('Older narrative')")
        assert page.locator("#discovery-plans [data-discovery-key]").count()==2
        assert page.locator("#discovery-plans [data-discovery-key=fixture-plan]").count()==1
        assert page.locator("#discovery-plans [data-discovery-next]").count()==0
        page.locator("#discovery-save-plans").click()
        page.wait_for_function("document.querySelector('#discovery-save-plans').disabled===false")
        assert "/api/media/discoveries/reconcile" in requests
        page.locator("#discovery-plans").get_by_role("button",name="Create reviewable composition").click()
        page.wait_for_function("document.querySelector('#discovery-plans').textContent.includes('Composition draft saved')")
        assert "/api/media/discoveries/fixture-plan/draft" in requests
        assert page.locator("#assets-suggestions article:visible").count()==4
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        page.locator("[data-discovery-more=assets-suggestions]").click()
        assert page.locator("#assets-suggestions article:visible").count()==6
        page.locator("#discovery-topics button").first.click()
        assert page.locator("#assets-suggestions article:visible").count()==3
        page.locator("#discovery-interval-filter").click()
        assert page.locator("#assets-suggestions article:visible").count()==6
        page.locator('.asset-nav a[href="#asset-library"]').click()
        page.wait_for_function("document.querySelector('#assets-status').textContent.includes('No matching')")
        assert page.locator("#asset-library").is_visible() and "/api/assets" in requests
        assert page.evaluate("document.documentElement.scrollWidth<=innerWidth+1")
        assert not errors,errors
        print(f"{width}px: discovery first, six fixture intervals, expand, filter/reset, explicit catalog, no page exceptions or overflow")
        page.close()
    browser.close()
