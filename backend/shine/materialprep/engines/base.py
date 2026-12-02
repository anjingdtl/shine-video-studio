from dataclasses import dataclass


@dataclass(frozen=True)
class ImageEngineSpec:
    engine_id: str
    label: str
    supported_modes: tuple[str, ...]
    execution_topology: str


@dataclass(frozen=True)
class GraphStage:
    key: str
    label: str
    output_node: str
    positive_node: str
    negative_node: str
