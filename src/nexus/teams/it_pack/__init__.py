"""Nexus Core IT Pack: Collaborative squad of 7 autonomous IT specialists."""

from nexus.teams.it_pack.ba import BusinessAnalystAgent, ProductProposal
from nexus.teams.it_pack.data_architect import DataArchitectAgent, DataArchitecture
from nexus.teams.it_pack.designer import UiDesignerAgent, UiSpecification
from nexus.teams.it_pack.devops import DevopsEngineerAgent, DevopsSpecification
from nexus.teams.it_pack.evolver import AppEvolver, EvolutionPlan, EvolutionResult
from nexus.teams.it_pack.fullstack import FullStackEngineerAgent, FullStackSpecification
from nexus.teams.it_pack.qa import QaEngineerAgent, QaSpecification
from nexus.teams.it_pack.solution_architect import (
    SolutionArchitectAgent,
    SolutionBlueprint,
)
from nexus.teams.it_pack.team import VALID_ROLE_NAMES, DeliveredProject, NexusITTeam

__all__ = [
    "AppEvolver",
    "BusinessAnalystAgent",
    "DataArchitectAgent",
    "DataArchitecture",
    "DeliveredProject",
    "DevopsEngineerAgent",
    "DevopsSpecification",
    "EvolutionPlan",
    "EvolutionResult",
    "FullStackEngineerAgent",
    "FullStackSpecification",
    "NexusITTeam",
    "ProductProposal",
    "QaEngineerAgent",
    "QaSpecification",
    "SolutionArchitectAgent",
    "SolutionBlueprint",
    "UiDesignerAgent",
    "UiSpecification",
    "VALID_ROLE_NAMES",
]
