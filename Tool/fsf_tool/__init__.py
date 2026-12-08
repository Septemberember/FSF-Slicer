"""FSF-guided Java slicing and testing-based formal verification."""

import warnings

warnings.filterwarnings("ignore", message="pkg_resources is deprecated as an API.*", category=UserWarning)

from .models import AnalysisConfig, FunctionalScenario, FSFSpec

__all__ = ["AnalysisConfig", "FunctionalScenario", "FSFSpec"]
__version__ = "2.0.1"
