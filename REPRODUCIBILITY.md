# Reproducibility

Use the Python and OpenJDK versions in [run_config.json](Experimental-results/run_config.json). This file also records the input and output bounds policy, solver settings, analysis limits and hardware. The CLI does not load it automatically.

From `Tool/`, install the dependencies using the versions in the configuration, then run all 740 scenarios.

```sh
python - <<'PYTHON'
import json
import subprocess
import sys
from pathlib import Path

cfg = json.loads(Path("../Experimental-results/run_config.json").read_text())
subprocess.check_call([
    sys.executable, "-m", "pip", "install", "PyYAML",
    "javalang==" + cfg["environment"]["javalang"],
    "z3-solver==" + cfg["solver"]["z3-solver"],
])
PYTHON
python -m fsf_tool corpus --dataset ../FSF-Slicer-Dataset --output ../run
```

