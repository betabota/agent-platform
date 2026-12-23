from .analysis import AnalysisAgent
from .content import ContentCreatorAgent
from .execution import ExecutionAgent
from .manager import ManagerAgent
from .research import ResearchAgent
from .security_defense import SecurityDefenseAgent
from .validation import ValidationAgent
from .writing import WritingAgent

AGENTS = {
    "M1": ManagerAgent,
    "A2": ResearchAgent,
    "A3": AnalysisAgent,
    "A4": WritingAgent,
    "A5": ValidationAgent,
    "A6": ContentCreatorAgent,
    "A7": ExecutionAgent,
    "A8": SecurityDefenseAgent,
}
