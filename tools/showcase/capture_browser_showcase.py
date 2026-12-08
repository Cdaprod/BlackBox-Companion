"""Render only invalidated web screenshots from owner-prepared authenticated tabs.

This local-only tool does not log in, navigate, click, export credentials, or
publish. The owner prepares the views and approves a private capture recipe.
"""
import argparse
import datetime as dt
import json
import os
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from capture_owner_showcase import (
    ROOT, load_manifest, private_dir, record_revision, receipt_path, inspect_png, gallery,
)
from source_fingerprint import snapshot, refresh_plan


def local_cdp(url):
    u = urlsplit(url)
    if (u.scheme != "http" or u.hostname not in ("127.0.0.1", "localhost", "::1")
            or not u.port or u.username or u.password or u.query or u.fragment or u.path not in ("", "/")):
        raise ValueError("CDP endpoint must be a loopback HTTP origin with an explicit port")
    return url


def origin(url):
    u = urlsplit(url)
    if u.scheme != "https" or not u.hostname or u.username or u.password:
        raise ValueError("Companion must use an HTTPS origin")
    return (u.scheme, u.hostname, u.port or 443)


def recipe_entry(recipe, slot):
    item = recipe.get("slots", {}).get(slot["id"])
    if not isinstance(item, dict):
        raise ValueError("No prepared browser view configured")
    for k in ("tab_url", "selector", "ready_selector"):
        if not isinstance(item.get(k), str) or not item[k].strip():
            raise ValueError("Recipe requires " + k)
    if origin(item["tab_url"]) != origin(recipe["origin"]):
        raise ValueError("Tab must be on the configured Companion origin")
    if not isinstance(item.get("min_images"), int) or isinstance(item["min_images"], bool):
        raise ValueError("Recipe must explicitly specify minimum loaded images")
    minimum = item["min_images"]
    if minimum < 0 or minimum > 100 or (minimum == 0 and slot["id"] != "02-library-desktop"):
        raise ValueError("Only the canvas library grid may omit image elements")
    return item


def render_slot(browser, recipe, slot, stage, source):
    item = recipe_entry(recipe, slot)
    pages = [page for context in browser.contexts for page in context.pages if page.url == item["tab_url"]]
    if len(pages) != 1:
        raise ValueError("Expected exactly one owner-prepared matching tab")
    page = pages[0]
    if origin(page.url) != origin(recipe["origin"]):
        raise ValueError("Unexpected browser origin")
    auth = page.request.get(recipe["origin"].rstrip("/") + "/auth/operator/check", timeout=8000)
    if not auth.ok or auth.json().get("authenticated") is not True:
        raise ValueError("Owner session is not authenticated")
    target = page.locator(item["selector"])
    if target.count() != 1:
        raise ValueError("Capture selector must identify exactly one element")
    target.wait_for(state="visible", timeout=12000)
    ready = target.locator(item["ready_selector"])
    ready.first.wait_for(state="visible", timeout=12000)
    before = record_revision(source, slot)
    if not before["scope_clean"]:
        raise ValueError("Relevant source is uncommitted; do not capture as current")
    # Do not scroll/reload to obtain missing source images. Capture only ready UI.
    state = target.evaluate("""el => {
      const visible = n => {
        const b = n.getBoundingClientRect();
        const s = getComputedStyle(n);
        return b.width > 0 && b.height > 0 && s.visibility !== 'hidden' && s.display !== 'none' && !n.hidden;
      };
      const images = [...el.querySelectorAll('img')].filter(visible);
      return {loaded: images.filter(n => n.complete && n.naturalWidth > 0).length,
              incomplete: images.filter(n => !n.complete || n.naturalWidth === 0).length,
              pending: [...el.querySelectorAll('[data-frame-state="pending"], [data-frame-state="error"], [data-frame-state="stale"]')].filter(visible).length};
    }""")
    if state["loaded"] < item["min_images"] or state["incomplete"] or state["pending"]:
        raise ValueError("Selected surface is not fully populated")
    destination = stage / (slot["id"] + ".png")
    receipt = receipt_path(stage, slot)
    if destination.exists() or receipt.exists():
        raise ValueError("Capture already staged; use a fresh private staging directory")
    # No browser chrome, no full-page screenshots, no credentials returned.
    try:
        target.screenshot(path=str(destination), animations="disabled", timeout=12000)
        os.chmod(destination, 0o600)
        after = record_revision(source, slot)
        if before != after or page.url != item["tab_url"]:
            raise ValueError("Source or browser location changed during capture")
        info = inspect_png(destination)
        payload = {"id": slot["id"], "captured": dt.date.today().isoformat(),
                   "source": slot["source_kind"], **after, **info,
                   "stable_during_capture": True, "operator_attestation_required": True,
                   "capture_method": "owner-prepared-browser-element"}
        receipt.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
        os.chmod(receipt, 0o600)
    except Exception:
        destination.unlink(missing_ok=True)
        receipt.unlink(missing_ok=True)
        raise


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--source", required=True, type=Path)
    p.add_argument("--stage", required=True, type=Path)
    p.add_argument("--recipe", required=True, type=Path)
    p.add_argument("--cdp", default="http://127.0.0.1:9222")
    p.add_argument("--force", action="store_true")
    p.add_argument("--approve-local-capture", action="store_true")
    args = p.parse_args()
    if not args.approve_local_capture:
        p.error("Explicit approval for local personal-media capture is required")
    try:
        recipe_path = args.recipe.expanduser().resolve()
        if recipe_path.is_relative_to(ROOT) or recipe_path.stat().st_mode & 0o077:
            raise ValueError("Recipe must be private, mode 600, outside the publication checkout")
        recipe = json.loads(recipe_path.read_text(encoding="utf-8"))
        origin(recipe["origin"])
        if urlsplit(recipe["origin"]).path not in ("", "/") or urlsplit(recipe["origin"]).query or urlsplit(recipe["origin"]).fragment:
            raise ValueError("Recipe origin must not contain a path, query or fragment")
        source = args.source.expanduser().resolve()
        stage = private_dir(args.stage)
        if stage.is_relative_to(source) or recipe_path.is_relative_to(source):
            raise ValueError("Keep private inputs and outputs outside the live checkout")
        endpoint = local_cdp(args.cdp)
        manifest = load_manifest()
        plan = refresh_plan(manifest, snapshot(source))
        requested = {r["id"] for r in plan if r["action"] == "capture" or args.force}
        if not requested:
            print("All screenshots unchanged; nothing rendered.")
            return 0
        slots = [s for s in manifest["slots"] if s["id"] in requested and s["scope"] == "web"]
        if not slots:
            print("Only native capture is pending; use the interactive Mac capture helper.")
            return 0
        from playwright.sync_api import sync_playwright
        captured, blocked = [], []
        with sync_playwright() as p:
            browser = p.chromium.connect_over_cdp(endpoint, timeout=8000)
            for slot in slots:
                try:
                    render_slot(browser, recipe, slot, stage, source)
                    captured.append(slot["id"])
                    print("Captured:", slot["id"])
                except Exception as exc:
                    # Do not log browser exception text: it may contain private URLs or media.
                    blocked.append(slot["id"])
                    print("Blocked:", slot["id"], type(exc).__name__)
            # Leaving the Playwright connection does not close the owner's existing tabs.
        gallery(stage, manifest)
        print(f"Captured {len(captured)}; blocked {len(blocked)}; unchanged {len(plan)-len(requested)}.")
        print("Native slots require local Mac window capture. No files were published.")
        return 1 if blocked else 0
    except (ValueError, OSError, KeyError, ImportError) as exc:
        print("Capture unavailable:", type(exc).__name__, file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
