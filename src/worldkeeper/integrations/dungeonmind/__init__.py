"""Native DungeonMind adapters; historical reads opt into ``.compat``."""

from .purge import DungeonMindPurgeAuthority
from .runtime import DungeonMindWorldKeeperRuntime
from .vnext_commit import DungeonMindVNextCommitAuthority
from .vnext_prepare import (
    DungeonMindPreparedProspectivePlan,
    DungeonMindVNextPreparationAuthority,
    NativeKnowledgeReader,
    compile_prepared_change_to_dungeonmind,
    compiled_plan_digest,
    compute_prepared_plan_digest,
)

__all__ = [
    "DungeonMindPreparedProspectivePlan",
    "DungeonMindPurgeAuthority",
    "DungeonMindVNextCommitAuthority",
    "DungeonMindVNextPreparationAuthority",
    "DungeonMindWorldKeeperRuntime",
    "NativeKnowledgeReader",
    "compile_prepared_change_to_dungeonmind",
    "compiled_plan_digest",
    "compute_prepared_plan_digest",
]
