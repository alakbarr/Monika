import os
import subprocess
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
TARGET_DIR = REPO_ROOT / "docs" / "ux-audit" / "evidence"
TARGET_DIR.mkdir(parents=True, exist_ok=True)

# 1. G1: Tokens & Forbidden Effects
cmds_g1 = [
    (
        "Raw Hex in TSX",
        'git grep -n -E "#[0-9a-fA-F]{3,8}\\b" -- "frontend/src/*.tsx" "frontend/src/components"',
    ),
    (
        "Forbidden Effects (blur, rounded-full)",
        'git grep -n -E "backdrop-filter|filter:\\s*blur|blur\\(|from-purple|to-indigo" -- "frontend/src"',
    ),
    (
        "1.5px Non-integer Borders",
        'git grep -n -E "border.*:\\s*\'?1\\.5px" -- "frontend/src"',
    ),
]

out_g1 = []
for title, cmd in cmds_g1:
    out_g1.append("=" * 80)
    out_g1.append(f"=== {title} ===")
    out_g1.append("=" * 80)
    res = subprocess.run(cmd, shell=True, capture_output=True, text=True, cwd=str(REPO_ROOT))
    out_g1.append(res.stdout.strip() if res.stdout.strip() else "(None found)")
    out_g1.append("")

(TARGET_DIR / "g1-tokens-and-forbidden-effects.txt").write_text("\n".join(out_g1), encoding="utf-8")

# 2. G3: Type Floor (<11px)
cmd_g3 = 'git grep -n -E "fontSize:\\s*\'?(10|9|8|7)px\'?|font-size:\\s*(10|9|8|7)px" -- "frontend/src"'
res_g3 = subprocess.run(cmd_g3, shell=True, capture_output=True, text=True, cwd=str(REPO_ROOT))
(TARGET_DIR / "g3-type-floor-scan.txt").write_text(
    "Total Tiny Type Violations (<11px):\n\n" + (res_g3.stdout.strip() or "(None found)"),
    encoding="utf-8",
)

# 3. G4: Target Size & Dead Controls
cmd_g4 = 'git grep -n -C 2 -E "win-control-btn|aria-label=\\"(Minimize|Maximize|Close)\\"" -- "frontend/src"'
res_g4 = subprocess.run(cmd_g4, shell=True, capture_output=True, text=True, cwd=str(REPO_ROOT))
(TARGET_DIR / "g4-target-and-controls-scan.txt").write_text(
    "Target Size and Window Control Elements:\n\n" + (res_g4.stdout.strip() or "(None found)"),
    encoding="utf-8",
)

# 4. G11: TUI Scan
cmd_g11 = (
    'git grep -n -E "Binding\\(|build_tui_css|DataTable|RichLog" -- "src/monika/interfaces/cli/tui_app/dashboard.py"'
)
res_g11 = subprocess.run(cmd_g11, shell=True, capture_output=True, text=True, cwd=str(REPO_ROOT))
(TARGET_DIR / "g11-tui-audit.txt").write_text(
    "TUI Architecture & Bindings Audit:\n\n" + (res_g11.stdout.strip() or "(None found)"),
    encoding="utf-8",
)

print("All evidence files collected successfully.")
