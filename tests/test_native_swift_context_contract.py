"""Exercise the actual Swift LibraryContext model without Photos access."""
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

ROOT = Path(__file__).resolve().parents[1]


@pytest.mark.skipif(sys.platform != "darwin", reason="Swift Foundation test requires macOS")
def test_native_context_retains_revision_bound_evidence(tmp_path):
    swift = shutil.which("swift")
    if not swift:
        pytest.skip("Swift compiler not installed")
    source = (ROOT / "agents/apple/Sources/AppleMediaAgent/ProbeApp.swift").read_text()
    model = source.split("struct LibraryContext {", 1)[1].split("struct LibraryThumbnail: View {", 1)[0]
    assertions = """
let verified = LibraryContext(["asset_id":"asset-one","revision":"rev-a","description":"Existing semantic evidence","keywords":["travel"]])
let missing = LibraryContext(["revision":"rev-a"]).preservingEvidence(from:verified)
precondition(!missing.discovered && missing.cachedEvidence && missing.description == verified.description)
precondition(missing.evidenceAssetID == "asset-one" && missing.assetID == nil)
let repeated = LibraryContext(["revision":"rev-a"]).preservingEvidence(from:missing)
precondition(repeated.cachedEvidence && repeated.description == verified.description)
let changedRevision = LibraryContext(["revision":"rev-b"]).preservingEvidence(from:verified)
precondition(!changedRevision.cachedEvidence && changedRevision.description == nil)
let changedID = LibraryContext(["revision":"rev-a","asset_id":"asset-two"]).preservingEvidence(from:verified)
precondition(!changedID.cachedEvidence && changedID.description == nil)
let restored = LibraryContext(["revision":"rev-a","asset_id":"asset-one"]).preservingEvidence(from:repeated)
precondition(restored.discovered && restored.description == verified.description)
let newDescription = LibraryContext(["revision":"rev-a","asset_id":"asset-one","description":"New verified context","keywords":["new"]]).preservingEvidence(from:verified)
precondition(!newDescription.cachedEvidence && newDescription.description == "New verified context")
print("7 native Swift context retention cases passed")
"""
    path = tmp_path / "LibraryContextContract.swift"
    path.write_text("import Foundation\nstruct LibraryContext {" + model + assertions)
    result = subprocess.run([swift, str(path)], capture_output=True, text=True, timeout=90)
    assert result.returncode == 0, result.stdout + "\n" + result.stderr
    assert "7 native Swift context retention cases passed" in result.stdout
