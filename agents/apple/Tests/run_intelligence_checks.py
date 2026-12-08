"""Run the isolated native intelligence contract suites; does not launch the app."""
from pathlib import Path
import subprocess
import tempfile
import shutil

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Sources/AppleMediaAgent/Intelligence"
SUITES = {
    "IntelligenceEvidence": ["AgentIntelligenceEvidence.swift"],
    "EmbeddingEvidence": ["EmbeddingEvidence.swift"],
    "VisualizationEvidence": ["EmbeddingEvidence.swift","VisualizationEvidence.swift"],
    "ModelRuntimeEvidence": ["AgentIntelligenceEvidence.swift","EmbeddingEvidence.swift","VisualizationEvidence.swift","ModelRuntimeEvidence.swift"],
    "IntelligenceCoverage": ["IntelligenceSnapshot.swift"],
    "SelectedIntelligenceWire": ["AgentIntelligenceEvidence.swift","EmbeddingEvidence.swift","VisualizationEvidence.swift","ModelRuntimeEvidence.swift","SelectedEvidenceEnvelope.swift","IntelligenceSnapshot.swift","IntelligenceOverview.swift"],
}
def main():
    swift=shutil.which("swift")
    if not swift:raise SystemExit("Swift is required")
    with tempfile.TemporaryDirectory(prefix="companion-intelligence-contract-") as directory:
        for name,files in SUITES.items():
            script=Path(directory)/f"{name}.swift"
            script.write_text("\n".join((SOURCE/f).read_text() for f in files)+"\n"+(ROOT/"Tests"/name/"main.swift").read_text())
            print(name,flush=True)
            subprocess.run([swift,str(script)],check=True,timeout=60)
if __name__=="__main__":
    main()
