"""Step 3 of the study: the red-team catalogue with mutation checks.

    python scripts/run_redteam.py        -> results/redteam.csv
"""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import pandas as pd  # noqa: E402

from research import redteam  # noqa: E402

if __name__ == "__main__":
    df = pd.DataFrame(redteam.run_all())
    (ROOT / "results").mkdir(exist_ok=True)
    df.to_csv(ROOT / "results" / "redteam.csv", index=False)
    print(df[["id", "attack", "defended_by", "outcome", "without_defence", "mutation_proves_defence"]].to_string(index=False))
    m = df["mutation_proves_defence"].dropna()
    print(f"\n{df['stopped'].sum()} of {len(df)} attacks stopped; mutation check confirms the defence in "
          f"{int(m.sum())} of {len(m)} testable cases.")
    sys.exit(0 if df["stopped"].all() and m.all() else 1)
