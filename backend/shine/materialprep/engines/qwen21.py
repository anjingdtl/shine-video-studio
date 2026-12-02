from shine.materialprep import qwen_workflow
from shine.materialprep.engines.base import ImageEngineSpec

SPEC = ImageEngineSpec(
    "qwen_image_2_1", "Qwen-Image 2.1 标准",
    ("T2I", "I2I", "INPAINT", "MULTIREF", "WARDROBE", "RGBA"), "qwen_native",
)

BASE_GRAPH_SHA256 = qwen_workflow.BASE_GRAPH_SHA256
base_graph = qwen_workflow.base_graph
runtime_fingerprint = qwen_workflow.runtime_fingerprint
declared_output_slot = qwen_workflow.declared_output_slot
