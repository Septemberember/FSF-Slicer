import warnings

from .models import AnalysisConfig, FunctionalScenario, FSFSpec

warnings.filterwarnings(
    "ignore", message="pkg_resources is deprecated as an API.*", category=UserWarning
)

__all__ = ["AnalysisConfig", "FunctionalScenario", "FSFSpec"]
TOOL_NAME = "FSF-Slicer"
